"""Who is making a request: checking a login, and the get_current_user dependency.

Routers get the current user through Depends(get_current_user). The login is a signed session cookie
(set up in main.py) that holds only the user's id. The user is loaded from the database on every
request, so a changed role, or a deleted user, takes effect immediately. Tests that do not care about
logging in replace this dependency with app.dependency_overrides.
"""

from fastapi import Depends, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db import get_db
from app.models import Role, User
from app.services.passwords import hash_password, verify_password

SESSION_USER_KEY = "user_id"

# Checked in place of a real hash when the email is unknown, so an unknown email takes as long to
# answer as a wrong password and response time does not reveal which emails exist.
_DUMMY_HASH = hash_password("a password that no user has")


def normalize_email(email: str) -> str:
    """Emails are stored and looked up trimmed and lower-case (SQLite's UNIQUE is case-sensitive)."""
    return email.strip().lower()


def authenticate(db: Session, email: str, password: str) -> User | None:
    """The user if the email and password are right, otherwise None (the caller must not say which was wrong)."""
    user = db.scalar(select(User).where(User.email == normalize_email(email)))
    password_ok = verify_password(user.password_hash if user else _DUMMY_HASH, password)
    return user if user is not None and password_ok else None


def get_current_user(request: Request, db: Session = Depends(get_db)) -> User:
    user_id = request.session.get(SESSION_USER_KEY)
    user = db.get(User, user_id) if isinstance(user_id, int) else None
    if user is None:
        raise HTTPException(status_code=401, detail="Not logged in.")
    return user


def require_manager(user: User = Depends(get_current_user)) -> User:
    """Guard for the manager pages: attached once to the whole manager router, so no manager route can forget it.
    Anyone else gets 404, as for someone else's receipt, so a manager URL looks like a page that does not exist.
    This protects what the manager pages SHOW (every employee's receipts); who may approve or reject is still
    decided in services/workflow.py as well, so a mistake here would not let an employee make a decision."""
    if user.role != Role.MANAGER:
        raise HTTPException(status_code=404, detail="Page not found.")
    return user


def handle_not_logged_in(request: Request, exc: HTTPException):
    """What a 401 looks like to the caller: a login page redirect for a browser, a header that makes
    HTMX redirect the whole page (a normal redirect would put the login page inside a page fragment),
    and plain JSON for everything else."""
    if request.headers.get("hx-request") == "true":
        return JSONResponse({"detail": exc.detail}, status_code=401, headers={"HX-Redirect": "/login"})
    if "text/html" in request.headers.get("accept", ""):
        return RedirectResponse("/login", status_code=303)
    return JSONResponse({"detail": exc.detail}, status_code=401)
