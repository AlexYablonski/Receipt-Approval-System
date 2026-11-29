"""Login and logout pages. After login the user always lands on / (there is deliberately no "go back to
the page I wanted" parameter, which would need protection against open redirects)."""

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import RedirectResponse
from sqlalchemy.orm import Session

from app.auth import SESSION_USER_KEY, authenticate
from app.db import get_db
from app.templating import templates

router = APIRouter()


@router.get("/login")
def login_page(request: Request):
    return templates.TemplateResponse(request, "login.html", {"error": None, "email": ""})


@router.post("/login")
def log_in(
    request: Request,
    email: str = Form(""),
    password: str = Form(""),
    db: Session = Depends(get_db),
):
    user = authenticate(db, email, password)
    if user is None:
        # One message for an unknown email and a wrong password, so the page does not reveal which emails exist.
        return templates.TemplateResponse(
            request,
            "login.html",
            {"error": "Invalid email or password.", "email": email.strip()},
            status_code=401,
        )
    # Start from an empty session, so nothing from an earlier login or visit carries over.
    request.session.clear()
    request.session[SESSION_USER_KEY] = user.id
    # 303 See Other: the browser follows with a GET, so refreshing does not log in again.
    return RedirectResponse("/", status_code=303)


@router.post("/logout")
def log_out(request: Request):
    # POST only: a GET link or image on another site must not be able to log someone out.
    request.session.clear()
    return RedirectResponse("/login", status_code=303)
