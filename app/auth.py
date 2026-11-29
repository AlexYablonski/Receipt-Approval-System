"""Who is making a request. Module 6 (auth) fills this in.

Routers get the current user through Depends(get_current_user). Until module 6 exists nobody can log
in, so this refuses every request instead of pretending someone is logged in: there is no
login-less bypass to forget to remove later. Tests replace it with app.dependency_overrides.
"""

from fastapi import HTTPException

from app.models import User


def get_current_user() -> User:
    raise HTTPException(status_code=401, detail="Not logged in.")
