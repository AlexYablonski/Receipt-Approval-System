"""The demo users, created when the app starts (see lifespan in main.py).

One employee and one manager, from the DEMO_* settings. A user is created only if their email is not
in the database yet. An existing user is never changed, so a password changed later in the database
survives restarts, and changing a DEMO_*_PASSWORD value afterwards does not rotate an existing password.
"""

import logging
from collections.abc import Callable

from sqlalchemy import select
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from app.auth import normalize_email
from app.config import Settings, settings
from app.db import SessionLocal
from app.models import Role, User
from app.services.passwords import hash_password

logger = logging.getLogger(__name__)


def seed_demo_users(session_factory: Callable[[], Session] = SessionLocal) -> None:
    demo_users = [
        ("demo-employee", settings.demo_employee_email, settings.demo_employee_password, Role.EMPLOYEE),
        ("demo-manager", settings.demo_manager_email, settings.demo_manager_password, Role.MANAGER),
    ]
    try:
        with session_factory() as session:
            for name, email, password, role in demo_users:
                email = normalize_email(email)
                if session.scalar(select(User).where(User.email == email)) is None:
                    session.add(User(email=email, name=name, role=role, password_hash=hash_password(password)))
            session.commit()
    except OperationalError as error:
        # Most likely the tables do not exist yet (uvicorn started before "alembic upgrade head").
        raise RuntimeError(
            f"Could not create the demo users. Has the database been migrated? Run `alembic upgrade head` first. ({error.orig})"
        ) from error

    if any(
        getattr(settings, field) == Settings.model_fields[field].default
        for field in ("demo_employee_password", "demo_manager_password")
    ):
        logger.warning(
            "The demo users use the built-in demo passwords, which are public (see the README). "
            "That is fine for evaluation only: set DEMO_EMPLOYEE_PASSWORD and DEMO_MANAGER_PASSWORD "
            "before any real use."
        )
