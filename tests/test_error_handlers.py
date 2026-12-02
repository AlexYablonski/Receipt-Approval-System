"""The handlers in error_handlers.py for errors that no page route catches itself. They are tried on a tiny
app of their own, with routes that raise each error."""

import pytest
from fastapi import FastAPI, Request
from fastapi.staticfiles import StaticFiles
from fastapi.testclient import TestClient
from starlette.middleware.sessions import SessionMiddleware

from app import error_handlers
from app.services.workflow import InvalidTransition, PermissionDenied, ValidationFailed

HTML = {"accept": "text/html"}


@pytest.fixture
def tiny_client():
    app = FastAPI()
    app.add_middleware(SessionMiddleware, secret_key="test")
    app.mount("/static", StaticFiles(directory="app/static"), name="static")  # the error page links the stylesheet
    app.add_exception_handler(InvalidTransition, error_handlers.handle_invalid_transition)
    app.add_exception_handler(PermissionDenied, error_handlers.handle_permission_denied)
    app.add_exception_handler(ValidationFailed, error_handlers.handle_validation_failed)

    @app.get("/receipts/{receipt_id}/conflict")
    def conflict(receipt_id: int):
        raise InvalidTransition("Receipt is SUBMITTED, expected REVIEW.")

    @app.get("/conflict-without-a-receipt")
    def conflict_without_receipt():
        raise InvalidTransition("internal detail")

    @app.get("/denied")
    def denied():
        raise PermissionDenied("Only the owner may edit receipt 7.")

    @app.get("/invalid")
    def invalid():
        raise ValidationFailed(["Merchant is required.", "Total is required."])

    @app.get("/flash-now")
    def flash_now(request: Request):
        return dict(request.session)

    return TestClient(app)


def test_a_conflict_sends_a_browser_back_to_the_receipt_and_a_script_gets_409(tiny_client):
    browser = tiny_client.get("/receipts/7/conflict", headers=HTML, follow_redirects=False)
    script = tiny_client.get("/receipts/7/conflict")

    assert browser.status_code == 303 and browser.headers["location"] == "/receipts/7"
    assert script.status_code == 409 and script.json() == {"detail": "Receipt is SUBMITTED, expected REVIEW."}


def test_a_conflict_with_no_receipt_in_the_address_goes_to_my_receipts(tiny_client):
    response = tiny_client.get("/conflict-without-a-receipt", headers=HTML, follow_redirects=False)

    assert response.headers["location"] == "/"


def test_the_message_for_a_conflict_is_kept_for_the_next_page_and_hides_internal_detail(tiny_client):
    tiny_client.get("/receipts/7/conflict", headers=HTML, follow_redirects=False)

    kept = tiny_client.get("/flash-now").json()["flashes"]

    assert len(kept) == 1 and kept[0]["category"] == "error"
    assert "internal" not in kept[0]["message"] and "SUBMITTED" not in kept[0]["message"]


def test_permission_denied_is_a_403_page_for_a_browser_with_no_internal_detail_and_json_for_a_script(tiny_client):
    browser = tiny_client.get("/denied", headers=HTML)
    script = tiny_client.get("/denied")

    assert browser.status_code == 403 and "You are not allowed to do that." in browser.text
    assert "receipt 7" not in browser.text
    assert script.status_code == 403 and script.json() == {"detail": "Only the owner may edit receipt 7."}


def test_a_validation_failure_that_nothing_caught_lists_every_problem(tiny_client):
    browser = tiny_client.get("/invalid", headers=HTML)
    script = tiny_client.get("/invalid")

    assert browser.status_code == 422 and "Merchant is required. Total is required." in browser.text
    assert script.status_code == 422 and script.json() == {"detail": ["Merchant is required.", "Total is required."]}
