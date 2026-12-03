"""The Jinja2 template engine, shared by main.py and the routers, plus the one function every page uses to
render a template (render) and one-time messages (flash)."""

from datetime import datetime
from pathlib import Path
from typing import Any

from fastapi import Request
from fastapi.templating import Jinja2Templates
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config import settings
from app.models import Receipt, ReceiptStatus, Role, User
from app.services.extractors import available_extractors, extractor_label
from app.services.money import format_cents

BASE_DIR = Path(__file__).resolve().parent

templates = Jinja2Templates(directory=BASE_DIR / "templates")

# Registered once here, so a template can write {{ receipt.total_cents|money }}.
templates.env.filters["money"] = format_cents
templates.env.filters["utc"] = lambda value: value.strftime("%Y-%m-%d %H:%M") if isinstance(value, datetime) else ""
# Templates read settings through this (the sidebar shows which extractor is active).
templates.env.globals["app_settings"] = settings
# The upload page's extractor choice: (name, label) pairs, read on every render because the gemini one is
# offered only while a Gemini key is set.
templates.env.globals["extractor_choices"] = lambda: [
    (name, extractor_label(name)) for name in available_extractors()
]

# The receipts an employee has to do something about: shown as the "Needs attention" count in the sidebar.
NEEDS_ATTENTION = (ReceiptStatus.FAILED, ReceiptStatus.REVIEW, ReceiptStatus.REJECTED)


def wants_html(request: Request) -> bool:
    """True for a browser page request. Scripts and the test client send another Accept header and keep
    getting JSON (the same test the 401 handler in auth.py uses)."""
    return "text/html" in request.headers.get("accept", "")


def flash(request: Request, message: str, category: str = "error") -> None:
    """Keep a one-time message for the next page that is shown. It lives in the login cookie's session, and
    render() removes it as soon as a page has displayed it."""
    # Assign a new list instead of appending to the one in the session: the session only sends its cookie again
    # when a key is SET, so an in-place append to an existing list was lost when a second message queued up.
    request.session["flashes"] = [*request.session.get("flashes", []), {"message": message, "category": category}]


def render(
    request: Request,
    user: User | None,
    template: str,
    *,
    db: Session | None = None,
    status_code: int = 200,
    fragment: bool = False,
    headers: dict[str, str] | None = None,
    **context: Any,
):
    """Render a template with what every page needs: the logged-in user, one-time messages, and the
    sidebar's "Needs attention" count (only when `db` is given; for a manager it counts the receipts waiting for a decision). A fragment (a piece of a page that HTMX
    fetches in the background) does not take the one-time messages, because it has nowhere to show them
    and would throw them away."""
    context["user"] = user
    context["flashes"] = [] if fragment else request.session.pop("flashes", [])
    context["needs_attention_count"] = 0
    if db is not None and user is not None and not fragment:
        if user.role == Role.EMPLOYEE:
            context["needs_attention_count"] = db.scalar(
                select(func.count())
                .select_from(Receipt)
                .where(Receipt.owner_id == user.id, Receipt.status.in_(NEEDS_ATTENTION))
            )
        else:
            # For a manager: every employee's receipt that is waiting for a decision.
            context["needs_attention_count"] = db.scalar(
                select(func.count()).select_from(Receipt).where(Receipt.status == ReceiptStatus.SUBMITTED)
            )
    return templates.TemplateResponse(request, template, context, status_code=status_code, headers=headers)
