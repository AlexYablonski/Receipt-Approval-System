"""Fixtures shared by the test files. Each test gets a fresh temporary SQLite file built by running
the real Alembic migrations."""

import pytest
from alembic import command
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session, sessionmaker

from app.auth import get_current_user
from app.config import settings
from app.db import create_db_engine, get_db, get_session_factory
from app.main import app
from app.models import Role
from tests.helpers import alembic_config, make_user


@pytest.fixture
def db_url(tmp_path):
    return f"sqlite:///{tmp_path / 'test.db'}"


@pytest.fixture
def engine(db_url):
    command.upgrade(alembic_config(db_url), "head")
    engine = create_db_engine(db_url)
    yield engine
    engine.dispose()


@pytest.fixture
def session(engine):
    with Session(engine) as session:
        yield session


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
    data/app.db, where the new receipt does not exist.
    The base URL is https because the login cookie is marked Secure, and the test client (like a
    browser) only sends a Secure cookie back over https."""
    monkeypatch.setattr(settings, "mock_delay_seconds", 0)
    app.dependency_overrides[get_db] = lambda: session
    app.dependency_overrides[get_session_factory] = lambda: sessionmaker(bind=engine)
    yield TestClient(app, base_url="https://testserver")
    app.dependency_overrides.clear()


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
def act_as(client):
    """Choose who is "logged in" by replacing get_current_user. For tests about something other than logging
    in (the real login is tested in test_auth.py)."""

    def choose(user):
        app.dependency_overrides[get_current_user] = lambda: user

    return choose
