"""Upload tests: the workflow function register_upload, the upload endpoint and the endpoint that serves
a stored file. The database is a fresh temporary one (conftest.py) and files go to pytest's temporary
folder. These tests are about uploads, not logging in, so they choose the user by replacing
get_current_user (the real login is tested in test_auth.py)."""

import hashlib
import re

import pytest
from sqlalchemy import func, select

from app.config import settings
from app.models import AuditEvent, Receipt, ReceiptStatus as S
from app.services.workflow import PermissionDenied, register_upload
from tests.helpers import make_pdf, make_receipt

PNG = b"\x89PNG\r\n\x1a\n" + b"fake image bytes"
PDF = make_pdf()
PNG_HEADER = b"\x89PNG\r\n\x1a\n"
JPEG = b"\xff\xd8\xff\xe0" + b"fake jpeg bytes"


# --- fixtures and helpers -----------------------------------------------------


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
    assert response.headers["location"] == "/"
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
        (PDF, "a.pdf", "application/pdf", ".png"),  # a PDF is stored as the PNG it was converted to
        (JPEG, "a.jpeg", "image/jpeg", ".jpg"),
        (PDF, "photo.png", "image/png", ".png"),  # the file's content decides, not the name or header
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
    [(PNG, "a.png", "image/png"), (JPEG, "a.jpg", "image/jpeg")],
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


# --- PDFs (module 7): converted to a PNG at upload ------------------------------------


def test_an_uploaded_pdf_is_stored_and_served_as_an_image(act_as, upload, client, session, employee, upload_dir):
    act_as(employee)

    response = upload(PDF, "lunch.pdf", "application/pdf")

    assert response.status_code == 303
    receipt = session.scalars(select(Receipt)).one()
    assert receipt.generated_filename.endswith(".png")
    assert receipt.original_filename == "lunch.pdf"  # what the person uploaded is still what they see
    assert receipt.file_hash == hashlib.sha256(PDF).hexdigest()
    assert receipt.status == S.REVIEW  # the extractor was given the image
    assert [path.suffix for path in stored_files(upload_dir)] == [".png"]
    served = client.get(f"/receipts/{receipt.id}/file")
    assert served.headers["content-type"] == "image/png"
    assert served.content.startswith(PNG_HEADER)


@pytest.mark.parametrize("content, text", [(make_pdf(pages=2), "2 pages"), (b"%PDF-1.4 not really", "could not be read")])
def test_a_multi_page_or_damaged_pdf_is_refused_with_422(act_as, upload, session, employee, upload_dir, content, text):
    act_as(employee)

    response = upload(content, "x.pdf", "application/pdf")

    assert response.status_code == 422
    assert text in response.json()["detail"]
    assert stored_files(upload_dir) == []
    assert count(session, Receipt) == 0


def test_a_browser_gets_the_upload_page_back_with_the_problem(act_as, client, session, employee, upload_dir):
    act_as(employee)

    response = client.post(
        "/receipts",
        files={"file": ("notes.txt", b"just text", "text/plain")},
        headers={"accept": "text/html"},
        follow_redirects=False,
    )

    assert response.status_code == 415
    assert "text/html" in response.headers["content-type"]
    assert "Only JPEG, PNG and PDF files are accepted." in response.text
    assert 'enctype="multipart/form-data"' in response.text
    assert count(session, Receipt) == 0


def test_a_script_still_gets_json_for_the_same_problem(act_as, client, employee):
    act_as(employee)

    response = client.post("/receipts", files={"file": ("notes.txt", b"just text", "text/plain")})

    assert response.status_code == 415
    assert response.json() == {"detail": "Only JPEG, PNG and PDF files are accepted."}


# --- choosing the extractor per upload (module 9, M9-3) --------------------------------------------


def post_with_extractor(client, session, value, accept=None):
    headers = {"accept": accept} if accept else {}
    response = client.post(
        "/receipts",
        files={"file": ("lunch.png", PNG, "image/png")},
        data={} if value is None else {"extractor": value},
        headers=headers,
        follow_redirects=False,
    )
    session.expire_all()
    return response


def started_detail(session):
    receipt = session.scalar(select(Receipt))
    return session.scalar(
        select(AuditEvent.detail).where(AuditEvent.receipt_id == receipt.id, AuditEvent.event_type == "EXTRACTION_STARTED")
    )


def test_no_choice_uses_the_default_extractor(act_as, client, session, employee, monkeypatch):
    monkeypatch.setattr(settings, "extractor", "mock")
    act_as(employee)

    assert post_with_extractor(client, session, None).status_code == 303

    assert started_detail(session) == {"extractor": "mock"}


@pytest.mark.parametrize("blank", ["", "   "])
def test_a_blank_choice_uses_the_default_extractor(act_as, client, session, employee, blank):
    act_as(employee)
    assert post_with_extractor(client, session, blank).status_code == 303
    assert started_detail(session) == {"extractor": settings.extractor}


def test_mock_can_be_chosen_explicitly(act_as, client, session, employee):
    act_as(employee)
    assert post_with_extractor(client, session, "mock").status_code == 303
    assert started_detail(session) == {"extractor": "mock"}
    assert session.scalar(select(Receipt)).status is S.REVIEW


def test_live_cannot_be_chosen_without_a_key_and_nothing_is_stored(act_as, client, session, employee, upload_dir, monkeypatch):
    monkeypatch.setattr(settings, "gemini_api_key", "")
    act_as(employee)

    response = post_with_extractor(client, session, "gemini")

    assert response.status_code == 400
    assert response.json() == {"detail": "That extractor is not available."}
    assert count(session, Receipt) == 0
    assert stored_files(upload_dir) == []


@pytest.mark.parametrize("name", ["ollama", "LIVE", "live", "banana", "mock,gemini", "../mock"])
def test_an_unknown_extractor_name_is_refused(act_as, client, session, employee, upload_dir, monkeypatch, name):
    monkeypatch.setattr(settings, "gemini_api_key", "k")
    act_as(employee)

    assert post_with_extractor(client, session, name).status_code == 400
    assert count(session, Receipt) == 0
    assert stored_files(upload_dir) == []


def test_a_browser_that_sends_a_bad_choice_gets_the_upload_page_with_the_problem(act_as, client, session, employee, monkeypatch):
    monkeypatch.setattr(settings, "gemini_api_key", "")
    act_as(employee)

    response = post_with_extractor(client, session, "gemini", accept="text/html")

    assert response.status_code == 400
    assert "That extractor is not available." in response.text
    assert 'name="extractor"' in response.text
    assert count(session, Receipt) == 0


def test_live_is_built_and_recorded_when_chosen(act_as, client, session, employee, monkeypatch):
    from app.services import workflow
    from app.services.extractors.mock import MockExtractor

    asked = []

    def fake_get_extractor(name=None):
        asked.append(name)
        return MockExtractor(delay_seconds=0, fail=False)  # stands in for the live one: no network in tests

    monkeypatch.setattr(settings, "gemini_api_key", "k")
    monkeypatch.setattr(workflow, "get_extractor", fake_get_extractor)
    act_as(employee)

    assert post_with_extractor(client, session, "gemini").status_code == 303

    assert asked == ["gemini"]
    assert started_detail(session) == {"extractor": "gemini"}
    assert session.scalar(select(Receipt)).status is S.REVIEW


def test_a_live_failure_stores_its_code_and_message_and_the_retry_uses_live_again(act_as, client, session, employee, monkeypatch):
    from app.services import workflow
    from app.services.extractors.base import ExtractionError
    from app.services.extractors.mock import MockExtractor

    asked = []
    calls = {"n": 0}

    def fake_get_extractor(name=None):
        asked.append(name)
        calls["n"] += 1
        if calls["n"] == 1:
            class Busy:
                def extract(self, file_path, categories):
                    raise ExtractionError("The selected live reader service is busy.", code="rate_limited")

            return Busy()
        return MockExtractor(delay_seconds=0, fail=False)

    monkeypatch.setattr(settings, "gemini_api_key", "k")
    monkeypatch.setattr(settings, "extractor", "mock")
    monkeypatch.setattr(workflow, "get_extractor", fake_get_extractor)
    act_as(employee)
    post_with_extractor(client, session, "gemini")
    receipt = session.scalar(select(Receipt))
    assert receipt.status is S.FAILED
    assert receipt.failure_reason == "The selected live reader service is busy."
    failed = session.scalars(select(AuditEvent).where(AuditEvent.event_type == "EXTRACTION_FAILED")).one()
    assert failed.detail["code"] == "rate_limited"

    client.post(f"/receipts/{receipt.id}/retry", follow_redirects=False)
    session.expire_all()

    assert asked == ["gemini", "gemini"]  # the retry went to the extractor chosen at upload, not the default
    assert receipt.status is S.REVIEW


# --- the same file twice (module 10) ------------------------------------------


def test_the_same_file_cannot_be_uploaded_twice(act_as, upload, session, employee, upload_dir):
    act_as(employee)
    upload()
    first = session.scalars(select(Receipt)).one()

    response = upload(filename="renamed.png")  # the bytes decide, not the name

    assert response.status_code == 409
    assert "your receipt uploaded" in response.json()["detail"] and "status REVIEW" in response.json()["detail"]
    assert count(session, Receipt) == 1
    assert stored_files(upload_dir) == [upload_dir / first.generated_filename]
    assert event_types(session, first.id).count("RECEIPT_UPLOADED") == 1


@pytest.mark.parametrize("status", list(S))
def test_a_copy_in_any_status_blocks_the_upload(act_as, upload, session, employee, status):
    make_receipt(session, employee, status=status, file_hash=hashlib.sha256(PNG).hexdigest())
    act_as(employee)

    assert upload().status_code == 409
    assert count(session, Receipt) == 1


def test_a_browser_is_given_a_link_to_its_own_earlier_copy(act_as, client, session, employee):
    act_as(employee)
    files = {"file": ("lunch.png", PNG, "image/png")}
    client.post("/receipts", files=files, headers={"accept": "text/html"}, follow_redirects=False)
    first = session.scalars(select(Receipt)).one()

    response = client.post("/receipts", files=files, headers={"accept": "text/html"}, follow_redirects=False)

    assert response.status_code == 409
    assert "already uploaded" in response.text
    assert f'<a href="/receipts/{first.id}">Open that receipt</a>' in response.text


def test_someone_elses_copy_is_refused_without_naming_it(act_as, client, session, employee, other_employee, upload_dir):
    other_employee.name = "Secret Colleague"
    session.commit()
    make_receipt(
        session, other_employee, file_hash=hashlib.sha256(PNG).hexdigest(), original_filename="private.png"
    )
    act_as(employee)

    response = client.post(
        "/receipts", files={"file": ("lunch.png", PNG, "image/png")}, headers={"accept": "text/html"}
    )

    assert response.status_code == 409
    assert "has already been uploaded" in response.text
    for secret in ("Secret Colleague", "private.png", "Open that receipt", "status "):
        assert secret not in response.text
    assert count(session, Receipt) == 1
    assert stored_files(upload_dir) == []


def test_a_manager_is_still_refused_as_a_manager(act_as, upload, session, employee, manager):
    make_receipt(session, employee, file_hash=hashlib.sha256(PNG).hexdigest())
    act_as(manager)

    assert upload().status_code == 403  # not 409, which would confirm that the file exists
