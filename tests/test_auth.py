"""Login, logout and get_current_user, using the REAL login (no dependency override of get_current_user).
The database is a fresh temporary one (conftest.py). The client talks https because the cookie is Secure."""

import importlib.util
import json
import re
from base64 import b64decode, b64encode

import pytest
from itsdangerous import TimestampSigner
from pydantic import ValidationError
from starlette.middleware.sessions import SessionMiddleware

import app.auth
import app.main
from app.config import Settings, settings
from app.main import app as fastapi_app
from app.models import Receipt, Role, User
from app.services.passwords import hash_password

PNG = b"\x89PNG\r\n\x1a\n" + b"fake image bytes"
PASSWORD = "correct horse"


# --- helpers ------------------------------------------------------------------


def make_login_user(session, email="employee@example.com", password=PASSWORD, role=Role.EMPLOYEE):
    user = User(email=email, name="Test User", role=role, password_hash=hash_password(password))
    session.add(user)
    session.commit()
    return user


def log_in(client, email="employee@example.com", password=PASSWORD):
    return client.post("/login", data={"email": email, "password": password}, follow_redirects=False)


def real_secret_key():
    """The signing key of the running app (it is random, so tests read it from the middleware settings)."""
    return next(m.kwargs["secret_key"] for m in fastapi_app.user_middleware if m.cls is SessionMiddleware)


def sign_session(data, secret_key=None):
    """A session cookie value for `data`, signed like the real one, with the real key unless told otherwise."""
    return TimestampSigner(secret_key or real_secret_key()).sign(b64encode(json.dumps(data).encode())).decode()


def set_session_cookie(client, value):
    # The domain must match the one the app's own Set-Cookie gets, or the client would hold two "session" cookies.
    client.cookies.set("session", value, domain="testserver.local")


def read_session(client):
    """What the client's session cookie holds (after checking its signature)."""
    data = TimestampSigner(real_secret_key()).unsign(client.cookies["session"].encode())
    return json.loads(b64decode(data))


def error_message(response):
    return re.search(r'role="alert">(.*?)</p>', response.text).group(1)


# --- get_current_user ---------------------------------------------------------


def test_a_request_without_a_cookie_is_refused_with_401_json(client):
    response = client.get("/receipts/1/file")
    assert response.status_code == 401
    assert response.json() == {"detail": "Not logged in."}


def test_a_browser_without_a_cookie_is_sent_to_the_login_page(client):
    response = client.get("/", headers={"accept": "text/html"}, follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == "/login"


def test_an_htmx_request_without_a_cookie_gets_an_hx_redirect_header(client):
    response = client.get("/", headers={"HX-Request": "true"}, follow_redirects=False)
    assert response.status_code == 401
    assert response.headers["hx-redirect"] == "/login"
    assert "location" not in response.headers


def test_a_garbage_cookie_is_refused(client):
    set_session_cookie(client, "garbage")
    assert client.get("/receipts/1/file").status_code == 401


def test_a_cookie_signed_with_another_key_is_refused(client, session):
    user = make_login_user(session)
    set_session_cookie(client, sign_session({"user_id": user.id}, secret_key="not the real key"))
    assert client.get("/receipts/1/file").status_code == 401


def test_a_properly_signed_cookie_for_a_user_that_does_not_exist_is_refused(client):
    set_session_cookie(client, sign_session({"user_id": 999}))
    assert client.get("/receipts/1/file").status_code == 401


@pytest.mark.parametrize("bad_id", ["1", None, [1]])
def test_a_properly_signed_cookie_with_a_non_integer_user_id_is_refused(client, session, bad_id):
    make_login_user(session)
    set_session_cookie(client, sign_session({"user_id": bad_id}))
    assert client.get("/receipts/1/file").status_code == 401


def test_a_deleted_user_is_logged_out(client, session):
    user = make_login_user(session)
    log_in(client)
    assert client.get("/").status_code == 200
    session.delete(user)
    session.commit()
    assert client.get("/").status_code == 401


def test_the_role_is_read_from_the_database_on_every_request(client, session):
    user = make_login_user(session)
    log_in(client)
    assert client.post("/receipts", files={"file": ("a.png", PNG)}, follow_redirects=False).status_code == 303

    user.role = Role.MANAGER  # a manager may not upload; the cookie still holds only the id
    session.commit()
    assert client.post("/receipts", files={"file": ("a.png", PNG)}, follow_redirects=False).status_code == 403


# --- login --------------------------------------------------------------------


def test_logging_in_goes_to_the_landing_page_which_shows_who_is_logged_in(client, session):
    make_login_user(session)
    response = log_in(client)
    assert response.status_code == 303
    assert response.headers["location"] == "/"

    landing = client.get("/")
    assert landing.status_code == 200
    assert "Test User" in landing.text
    assert "employee@example.com" in landing.text
    assert 'action="/logout"' in landing.text


def test_a_real_login_can_upload_a_receipt(client, session):
    user = make_login_user(session)
    log_in(client)
    response = client.post("/receipts", files={"file": ("lunch.png", PNG)}, follow_redirects=False)
    assert response.status_code == 303
    receipt = session.get(Receipt, 1)
    assert response.headers["location"] == "/receipts/1"
    assert receipt.owner_id == user.id


def test_an_unknown_email_and_a_wrong_password_get_the_same_answer(client, session):
    make_login_user(session)
    unknown_email = log_in(client, email="nobody@example.com")
    wrong_password = log_in(client, password="wrong horse")
    assert unknown_email.status_code == wrong_password.status_code == 401
    assert error_message(unknown_email) == error_message(wrong_password) == "Invalid email or password."


def test_a_failed_login_sets_no_cookie(client, session):
    make_login_user(session)
    response = log_in(client, password="wrong horse")
    assert "set-cookie" not in response.headers
    assert client.get("/").status_code == 401


def test_an_unknown_email_still_gets_a_password_check(client, session, monkeypatch):
    # Without it, an unknown email would answer faster than a wrong password and reveal which emails exist.
    user = make_login_user(session)
    checked_hashes = []
    real_verify = app.auth.verify_password

    def spy(stored_hash, password):
        checked_hashes.append(stored_hash)
        return real_verify(stored_hash, password)

    monkeypatch.setattr(app.auth, "verify_password", spy)

    log_in(client, email="nobody@example.com")
    assert checked_hashes == [app.auth._DUMMY_HASH]

    checked_hashes.clear()
    log_in(client)
    assert checked_hashes == [user.password_hash]


def test_email_case_and_surrounding_spaces_do_not_matter_at_login(client, session):
    make_login_user(session, email="employee@example.com")
    assert log_in(client, email="  Employee@Example.COM ").status_code == 303


def test_the_password_is_not_trimmed_at_login(client, session):
    make_login_user(session, password="secret ")
    assert log_in(client, password="secret").status_code == 401
    assert log_in(client, password="secret ").status_code == 303


def test_a_login_with_no_form_fields_gets_the_same_generic_answer(client, session):
    make_login_user(session)
    response = client.post("/login", follow_redirects=False)
    assert response.status_code == 401
    assert error_message(response) == "Invalid email or password."


def test_logging_in_clears_what_the_session_held_before(client, session):
    other = make_login_user(session, email="other@example.com")
    user = make_login_user(session)
    set_session_cookie(client, sign_session({"user_id": other.id, "leftover": "x"}))
    log_in(client)
    assert read_session(client) == {"user_id": user.id}


def test_the_login_cookie_is_http_only_same_site_lax_secure_and_expires(client, session):
    make_login_user(session)
    cookie = log_in(client).headers["set-cookie"].lower()
    assert "httponly" in cookie
    assert "samesite=lax" in cookie
    assert "secure" in cookie
    assert f"max-age={settings.session_max_age_seconds}" in cookie


def test_the_signing_key_is_random_and_different_on_every_start():
    # Loading app/main.py a second time is what a restart does: it builds the app, and its key, again.
    spec = importlib.util.spec_from_file_location("main_loaded_again", app.main.__file__)
    second_start = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(second_start)
    second_key = next(m.kwargs["secret_key"] for m in second_start.app.user_middleware if m.cls is SessionMiddleware)

    assert real_secret_key() != second_key
    assert len(real_secret_key()) >= 32


def test_the_login_page_is_public(client):
    response = client.get("/login")
    assert response.status_code == 200
    assert 'action="/login"' in response.text


# --- logout -------------------------------------------------------------------


def test_logging_out_ends_the_login(client, session):
    make_login_user(session)
    log_in(client)
    response = client.post("/logout", follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == "/login"
    assert client.get("/").status_code == 401


def test_a_get_request_cannot_log_anyone_out(client, session):
    make_login_user(session)
    log_in(client)
    assert client.get("/logout").status_code == 405
    assert client.get("/").status_code == 200


# --- settings -----------------------------------------------------------------

LOGIN_ENV_VARS = [
    "SESSION_MAX_AGE_SECONDS",
    "DEMO_EMPLOYEE_EMAIL",
    "DEMO_EMPLOYEE_PASSWORD",
    "DEMO_MANAGER_EMAIL",
    "DEMO_MANAGER_PASSWORD",
]


def test_login_settings_have_the_documented_defaults(monkeypatch):
    for name in LOGIN_ENV_VARS:
        monkeypatch.delenv(name, raising=False)
    s = Settings(_env_file=None)
    assert s.session_max_age_seconds == 8 * 60 * 60
    assert s.demo_employee_email == "demo-employee@example.com"
    assert s.demo_employee_password == "demo-employee-password"
    assert s.demo_manager_email == "demo-manager@example.com"
    assert s.demo_manager_password == "demo-manager-password"


@pytest.mark.parametrize("name", LOGIN_ENV_VARS[1:])
def test_a_blank_demo_value_fails_at_startup(monkeypatch, name):
    monkeypatch.setenv(name, "")
    with pytest.raises(ValidationError):
        Settings(_env_file=None)


@pytest.mark.parametrize("value", ["0", "-5"])
def test_a_session_length_that_is_not_positive_fails_at_startup(monkeypatch, value):
    monkeypatch.setenv("SESSION_MAX_AGE_SECONDS", value)
    with pytest.raises(ValidationError):
        Settings(_env_file=None)
