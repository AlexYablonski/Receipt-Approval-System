"""Upload tests: the workflow function register_upload, the upload endpoint and the endpoint that serves
a stored file. The database is a fresh temporary one (conftest.py) and files go to pytest's temporary
folder. Nobody can log in yet (module 6), so tests choose the user by replacing get_current_user."""

import hashlib
import re

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import sessionmaker

from app.auth import get_current_user
from app.config import settings
from app.db import get_db, get_session_factory
from app.main import app
from app.models import AuditEvent, Receipt, ReceiptStatus as S, Role
from app.services.workflow import PermissionDenied, register_upload
from tests.helpers import make_user

PNG = b"\x89PNG\r\n\x1a\n" + b"fake image bytes"
PDF = b"%PDF-1.7\nfake pdf bytes"
JPEG = b"\xff\xd8\xff\xe0" + b"fake jpeg bytes"


# --- fixtures and helpers -----------------------------------------------------


@pytest.fixture
def employee(session):
    return make_user(session, email="employee@example.com")


@pytest.fixture
def other_employee(session):
    return make_user(session, email="other@example.com")


@pytest.fixture
def manager(session):
    return make_user(session, email="manager@example.com", role=Role.MANAGER)


@pytest.fixture
def upload_dir(tmp_path, monkeypatch):
    folder = tmp_path / "uploads"
    monkeypatch.setattr(settings, "upload_dir", folder)
    return folder


@pytest.fixture
def client(engine, session, upload_dir, monkeypatch):
    """The app wired to the temporary database. Two overrides are needed:
    get_db: the request uses the test session.
    get_session_factory: the background task opens its OWN session, and without this it would use
    data/app.db, where the new receipt does not exist."""
    monkeypatch.setattr(settings, "mock_delay_seconds", 0)
    app.dependency_overrides[get_db] = lambda: session
    app.dependency_overrides[get_session_factory] = lambda: sessionmaker(bind=engine)
    yield TestClient(app)
    app.dependency_overrides.clear()


@pytest.fixture
def act_as(client):
    def choose(user):
        app.dependency_overrides[get_current_user] = lambda: user

    return choose


@pytest.fixture
def upload(client, session):
    def post(content=PNG, filename="lunch.png", content_type="image/png"):
        response = client.post(
            "/receipts", files={"file": (filename, content, content_type)}, follow_redirects=False
        )
        session.expire_all()  # the background task changed the receipt through another session
        return response

    return post


def stored_files(folder):
    return sorted(folder.iterdir()) if folder.exists() else []


def count(session, model):
    return session.scalar(select(func.count()).select_from(model))


def event_types(session, receipt_id):
    return list(
        session.scalars(select(AuditEvent.event_type).where(AuditEvent.receipt_id == receipt_id).order_by(AuditEvent.id))
    )


# --- register_upload (workflow) -------------------------------------------------


def test_register_upload_creates_an_uploaded_receipt_and_its_event(session, employee):
    receipt = register_upload(
        session, employee, original_filename="lunch.pdf", generated_filename="abc.pdf", file_hash="f" * 64
    )
    session.commit()

    assert receipt.status == S.UPLOADED
    assert receipt.owner_id == employee.id
    assert (receipt.original_filename, receipt.generated_filename, receipt.file_hash) == ("lunch.pdf", "abc.pdf", "f" * 64)
    event = session.scalars(select(AuditEvent)).one()
    assert event.receipt_id == receipt.id
    assert event.actor_id == employee.id
    assert event.event_type == "RECEIPT_UPLOADED"
    assert (event.from_status, event.to_status) == (None, "UPLOADED")
    assert event.detail == {"original_filename": "lunch.pdf", "file_hash": "f" * 64}


def test_register_upload_does_not_commit(session, employee):
    register_upload(session, employee, original_filename="a.pdf", generated_filename="a.pdf", file_hash="f" * 64)
    session.rollback()

    assert count(session, Receipt) == 0
    assert count(session, AuditEvent) == 0


@pytest.mark.parametrize("who", ["manager", "nobody"])
def test_only_employees_may_register_an_upload(session, manager, who):
    actor = manager if who == "manager" else None
    with pytest.raises(PermissionDenied):
        register_upload(session, actor, original_filename="a.pdf", generated_filename="a.pdf", file_hash="f" * 64)
    session.commit()

    assert count(session, Receipt) == 0
    assert count(session, AuditEvent) == 0


# --- the upload endpoint ------------------------------------------------------


def test_an_upload_is_stored_saved_in_the_database_and_extracted(act_as, upload, session, employee, upload_dir):
    act_as(employee)

    response = upload()

    assert response.status_code == 303
    receipt = session.scalars(select(Receipt)).one()
    assert response.headers["location"] == f"/receipts/{receipt.id}"
    assert re.fullmatch(r"[0-9a-f]{32}\.png", receipt.generated_filename)
    assert stored_files(upload_dir) == [upload_dir / receipt.generated_filename]
    assert (upload_dir / receipt.generated_filename).read_bytes() == PNG
    assert receipt.owner_id == employee.id
    assert receipt.original_filename == "lunch.png"
    assert receipt.file_hash == hashlib.sha256(PNG).hexdigest()
    # The background task ran against the TEST database: if it had used data/app.db it would not find
    # the receipt, and the status would still be UPLOADED.
    assert receipt.status == S.REVIEW
    assert event_types(session, receipt.id) == ["RECEIPT_UPLOADED", "EXTRACTION_STARTED", "EXTRACTION_SUCCEEDED"]


@pytest.mark.parametrize(
    "content, claimed_name, claimed_type, extension",
    [
        (PNG, "a.png", "image/png", ".png"),
        (PDF, "a.pdf", "application/pdf", ".pdf"),
        (JPEG, "a.jpeg", "image/jpeg", ".jpg"),
        (PDF, "photo.png", "image/png", ".pdf"),  # the file's content decides, not the name or header
        (PNG, "x", "application/octet-stream", ".png"),
    ],
)
def test_the_stored_extension_comes_from_the_content(act_as, upload, session, employee, content, claimed_name, claimed_type, extension):
    act_as(employee)

    upload(content, claimed_name, claimed_type)

    assert session.scalars(select(Receipt)).one().generated_filename.endswith(extension)


def test_the_original_filename_is_cleaned(act_as, upload, session, employee):
    act_as(employee)

    upload(PNG, "../../etc/lunch.png")  # a folder part sent by a client other than a browser

    assert session.scalars(select(Receipt)).one().original_filename == "lunch.png"


def test_a_failed_extraction_still_keeps_the_receipt_and_file(act_as, upload, session, employee, upload_dir, monkeypatch):
    monkeypatch.setattr(settings, "mock_fail", True)
    act_as(employee)

    response = upload()

    assert response.status_code == 303
    receipt = session.scalars(select(Receipt)).one()
    assert receipt.status == S.FAILED
    assert (upload_dir / receipt.generated_filename).is_file()


@pytest.mark.parametrize(
    "content, claimed_type, status",
    [
        (b"just some text", "application/pdf", 415),  # a lying Content-Type does not help
        (b"GIF89a" + b"x" * 20, "image/gif", 415),
        (b"", "image/png", 400),
    ],
)
def test_a_refused_file_leaves_no_file_and_no_row(act_as, upload, session, employee, upload_dir, content, claimed_type, status):
    act_as(employee)

    response = upload(content, "receipt.pdf", claimed_type)

    assert response.status_code == status
    assert stored_files(upload_dir) == []
    assert count(session, Receipt) == 0
    assert count(session, AuditEvent) == 0


def test_a_file_over_the_size_limit_is_refused_with_413(act_as, upload, session, employee, upload_dir, monkeypatch):
    monkeypatch.setattr(settings, "max_upload_bytes", 1000)
    act_as(employee)

    response = upload(PNG + b"x" * 1000)

    assert response.status_code == 413
    assert stored_files(upload_dir) == []
    assert count(session, Receipt) == 0


def test_a_manager_cannot_upload_and_no_file_is_left(act_as, upload, session, manager, upload_dir):
    act_as(manager)

    response = upload()

    assert response.status_code == 403
    assert stored_files(upload_dir) == []
    assert count(session, Receipt) == 0
    assert count(session, AuditEvent) == 0


def test_an_upload_without_logging_in_is_refused(upload, session, upload_dir):
    response = upload()  # get_current_user is not replaced: this is how the app behaves until module 6

    assert response.status_code == 401
    assert stored_files(upload_dir) == []
    assert count(session, Receipt) == 0


def test_a_request_without_a_file_is_refused(client, act_as, employee):
    act_as(employee)

    response = client.post("/receipts", follow_redirects=False)

    assert response.status_code == 422


def test_if_the_commit_fails_the_stored_file_is_deleted(act_as, upload, session, employee, upload_dir, monkeypatch):
    def broken_commit():
        raise RuntimeError("database is down")

    monkeypatch.setattr(session, "commit", broken_commit)
    act_as(employee)

    with pytest.raises(RuntimeError):
        upload()

    assert stored_files(upload_dir) == []
    assert count(session, Receipt) == 0


# --- serving a stored file ------------------------------------------------------


@pytest.mark.parametrize(
    "content, filename, media_type",
    [(PNG, "a.png", "image/png"), (PDF, "a.pdf", "application/pdf"), (JPEG, "a.jpg", "image/jpeg")],
)
def test_the_owner_can_fetch_their_file(act_as, upload, client, session, employee, content, filename, media_type):
    act_as(employee)
    upload(content, filename)
    receipt = session.scalars(select(Receipt)).one()

    response = client.get(f"/receipts/{receipt.id}/file")

    assert response.status_code == 200
    assert response.content == content
    assert response.headers["content-type"] == media_type
    assert response.headers["x-content-type-options"] == "nosniff"
    assert "attachment" not in response.headers.get("content-disposition", "")


def test_a_manager_can_fetch_any_receipts_file(act_as, upload, client, session, employee, manager):
    act_as(employee)
    upload()
    receipt = session.scalars(select(Receipt)).one()

    act_as(manager)
    response = client.get(f"/receipts/{receipt.id}/file")

    assert response.status_code == 200
    assert response.content == PNG


def test_another_employee_cannot_fetch_the_file(act_as, upload, client, session, employee, other_employee):
    act_as(employee)
    upload()
    receipt = session.scalars(select(Receipt)).one()

    act_as(other_employee)
    response = client.get(f"/receipts/{receipt.id}/file")

    assert response.status_code == 404  # the same answer as for a receipt that does not exist


def test_an_unknown_receipt_is_404(act_as, client, employee):
    act_as(employee)

    assert client.get("/receipts/999/file").status_code == 404


def test_a_receipt_whose_file_is_missing_from_disk_is_404(act_as, upload, client, session, employee, upload_dir):
    act_as(employee)
    upload()
    receipt = session.scalars(select(Receipt)).one()
    (upload_dir / receipt.generated_filename).unlink()

    assert client.get(f"/receipts/{receipt.id}/file").status_code == 404


def test_fetching_a_file_without_logging_in_is_refused(client):
    assert client.get("/receipts/1/file").status_code == 401
