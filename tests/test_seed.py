"""Demo users created at startup (app/services/seed.py)."""

import logging

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import sessionmaker

import app.main
from app.config import settings
from app.db import create_db_engine
from app.models import Role, User
from app.services.passwords import verify_password
from app.services.seed import seed_demo_users
from tests.helpers import make_user


@pytest.fixture
def factory(engine):
    return sessionmaker(bind=engine)


def all_users(session):
    session.expire_all()
    return list(session.scalars(select(User).order_by(User.id)))


def test_it_creates_one_employee_and_one_manager(factory, session):
    seed_demo_users(factory)
    employee, manager = all_users(session)
    assert (employee.name, employee.email, employee.role) == ("demo-employee", "demo-employee@example.com", Role.EMPLOYEE)
    assert (manager.name, manager.email, manager.role) == ("demo-manager", "demo-manager@example.com", Role.MANAGER)


def test_the_stored_passwords_are_hashes_that_verify(factory, session):
    seed_demo_users(factory)
    employee, manager = all_users(session)
    assert employee.password_hash != settings.demo_employee_password
    assert verify_password(employee.password_hash, settings.demo_employee_password)
    assert verify_password(manager.password_hash, settings.demo_manager_password)


def test_running_it_twice_changes_nothing(factory, session):
    seed_demo_users(factory)
    first = [(u.id, u.password_hash) for u in all_users(session)]
    seed_demo_users(factory)
    assert [(u.id, u.password_hash) for u in all_users(session)] == first


def test_an_existing_user_is_never_changed(factory, session):
    existing = make_user(session, email="demo-employee@example.com", role=Role.MANAGER)
    before = (existing.name, existing.role, existing.password_hash)
    seed_demo_users(factory)
    users = all_users(session)
    assert len(users) == 2  # the manager was still created
    assert (users[0].name, users[0].role, users[0].password_hash) == before


def test_a_changed_password_setting_does_not_rotate_an_existing_password(factory, session, monkeypatch):
    seed_demo_users(factory)
    monkeypatch.setattr(settings, "demo_employee_password", "a different password")
    seed_demo_users(factory)
    employee = all_users(session)[0]
    assert verify_password(employee.password_hash, "demo-employee-password")


def test_emails_are_trimmed_and_lower_cased(factory, session, monkeypatch):
    monkeypatch.setattr(settings, "demo_employee_email", "  Demo-Employee@Example.COM ")
    seed_demo_users(factory)
    seed_demo_users(factory)  # the second run must find the same user, not add a duplicate
    assert [u.email for u in all_users(session)] == ["demo-employee@example.com", "demo-manager@example.com"]


def test_it_warns_when_the_built_in_demo_passwords_are_in_use(factory, caplog):
    with caplog.at_level(logging.WARNING):
        seed_demo_users(factory)
    assert "built-in demo passwords" in caplog.text


def test_it_warns_if_only_one_password_was_replaced(factory, caplog, monkeypatch):
    monkeypatch.setattr(settings, "demo_manager_password", "my own password")
    with caplog.at_level(logging.WARNING):
        seed_demo_users(factory)
    assert "built-in demo passwords" in caplog.text


def test_it_does_not_warn_when_both_passwords_were_replaced(factory, caplog, monkeypatch):
    monkeypatch.setattr(settings, "demo_employee_password", "my own password")
    monkeypatch.setattr(settings, "demo_manager_password", "my other password")
    with caplog.at_level(logging.WARNING):
        seed_demo_users(factory)
    assert "built-in demo passwords" not in caplog.text


def test_a_database_without_tables_gives_a_clear_error(tmp_path):
    empty = create_db_engine(f"sqlite:///{tmp_path / 'empty.db'}")  # never migrated
    with pytest.raises(RuntimeError, match="alembic upgrade head"):
        seed_demo_users(sessionmaker(bind=empty))
    empty.dispose()


def test_both_seeded_users_can_log_in_with_the_demo_passwords(client, factory, session):
    seed_demo_users(factory)
    for email, password, role in [
        (settings.demo_employee_email, settings.demo_employee_password, "employee"),
        (settings.demo_manager_email, settings.demo_manager_password, "manager"),
    ]:
        client.cookies.clear()
        response = client.post("/login", data={"email": email, "password": password}, follow_redirects=False)
        assert response.status_code == 303
        assert role in client.get("/").text


def test_app_startup_runs_the_seeding(monkeypatch):
    calls = []
    monkeypatch.setattr(app.main, "seed_demo_users", lambda: calls.append("seeded"))
    with TestClient(app.main.app):  # entering the block runs the app's startup
        pass
    assert calls == ["seeded"]
