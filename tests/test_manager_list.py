"""Tests for the manager's table query in services/receipt_list.py (module 8): which receipts a manager sees,
the employee column, and sorting by it. Run directly against a temporary database (no web app)."""

from datetime import date

import pytest
from starlette.datastructures import QueryParams

from app.models import Decision, ReceiptStatus as S, Review, Role, User
from app.services.receipt_list import (
    COLUMNS,
    MANAGER_COLUMNS,
    MANAGER_SORT_COLUMNS,
    MANAGER_VISIBLE,
    parse_filters,
    query_manager_receipts,
    query_receipts,
)
from tests.helpers import make_receipt, make_user


@pytest.fixture
def ann(session):
    user = make_user(session, email="ann@example.com")
    user.name = "Ann"
    session.commit()
    return user


@pytest.fixture
def bob(session):
    user = make_user(session, email="bob@example.com")
    user.name = "Bob"
    session.commit()
    return user


def manager_params(text: str = ""):
    return parse_filters(QueryParams(text), MANAGER_SORT_COLUMNS)


def merchants(db, text=""):
    return [r.merchant for r in query_manager_receipts(db, manager_params(text)).rows]


def test_a_manager_sees_every_employees_submitted_and_decided_receipts_and_no_drafts(session, ann, bob):
    for status in S:
        make_receipt(session, ann, status=status, merchant=f"ann-{status.value}")
    make_receipt(session, bob, status=S.SUBMITTED, merchant="bob-SUBMITTED")

    shown = set(merchants(session))

    assert shown == {"ann-SUBMITTED", "ann-APPROVED", "ann-REJECTED", "bob-SUBMITTED"}
    assert set(MANAGER_VISIBLE) == {S.SUBMITTED, S.APPROVED, S.REJECTED}


def test_a_status_in_the_url_can_narrow_the_list_but_never_reach_drafts(session, ann):
    make_receipt(session, ann, status=S.SUBMITTED, merchant="waiting")
    make_receipt(session, ann, status=S.APPROVED, merchant="done")
    make_receipt(session, ann, status=S.REVIEW, merchant="draft")

    assert merchants(session, "status=SUBMITTED") == ["waiting"]
    assert merchants(session, "status=REVIEW") == []
    assert sorted(merchants(session, "status=REVIEW&status=APPROVED")) == ["done"]


def test_the_other_filters_still_apply_and_the_total_counts_every_page(session, ann, bob):
    make_receipt(session, ann, status=S.SUBMITTED, merchant="Blue Bottle", total_cents=1500, purchase_date=date(2026, 5, 1))
    make_receipt(session, bob, status=S.SUBMITTED, merchant="Blue Moon", total_cents=9000, purchase_date=date(2026, 6, 1))
    make_receipt(session, bob, status=S.SUBMITTED, merchant="Other", total_cents=1500)

    page = query_manager_receipts(session, manager_params("merchant=blue&total_max=20"))

    assert [r.merchant for r in page.rows] == ["Blue Bottle"]
    assert page.total == 1


def test_sorting_by_employee_orders_by_the_employees_name_in_either_direction(session, ann, bob):
    make_receipt(session, bob, status=S.SUBMITTED, merchant="b1")
    make_receipt(session, ann, status=S.SUBMITTED, merchant="a1")
    make_receipt(session, bob, status=S.APPROVED, merchant="b2")

    ascending = [r.owner.name for r in query_manager_receipts(session, manager_params("sort=employee&dir=asc")).rows]
    descending = [r.owner.name for r in query_manager_receipts(session, manager_params("sort=employee&dir=desc")).rows]

    assert ascending == ["Ann", "Bob", "Bob"]
    assert descending == ["Bob", "Bob", "Ann"]


def test_the_manager_table_has_an_employee_column_in_place_of_description():
    assert [key for key, _ in MANAGER_COLUMNS] == [key if key != "description" else "employee" for key, _ in COLUMNS]
    assert ("employee", "Employee") in MANAGER_COLUMNS and all(key != "description" for key, _ in MANAGER_COLUMNS)


def test_the_manager_cannot_sort_by_description_and_the_employee_list_still_can():
    assert manager_params("sort=description").sort == "uploaded"  # not one of the manager's columns: the default
    assert parse_filters(QueryParams("sort=description")).sort == "description"
    assert parse_filters(QueryParams("sort=employee")).sort == "uploaded"  # and the employee's table has no such column


def test_an_unknown_sort_falls_back_to_the_default(session, ann):
    assert manager_params("sort=id; DROP TABLE receipts").sort == "uploaded"
    make_receipt(session, ann, status=S.SUBMITTED, merchant="x")
    assert merchants(session, "sort=banana") == ["x"]


def test_a_manager_user_does_not_hide_other_managers_decided_receipts(session, ann):
    other_manager = User(email="m2@example.com", name="Mia", role=Role.MANAGER, password_hash="x")
    session.add(other_manager)
    session.commit()
    receipt = make_receipt(session, ann, status=S.APPROVED, merchant="decided by someone else")
    session.add(Review(receipt_id=receipt.id, manager_id=other_manager.id, decision=Decision.APPROVED))
    session.commit()

    assert merchants(session) == ["decided by someone else"]


# --- the employee filter -------------------------------------------------------------------


def test_the_employee_filter_matches_part_of_the_name_ignoring_case(session, ann, bob):
    make_receipt(session, ann, status=S.SUBMITTED, merchant="a1")
    make_receipt(session, bob, status=S.SUBMITTED, merchant="b1")
    make_receipt(session, bob, status=S.APPROVED, merchant="b2")

    assert merchants(session, "employee=ann") == ["a1"]
    assert merchants(session, "employee=OB") == ["b2", "b1"]
    assert merchants(session, "employee=nobody") == []
    assert merchants(session, "employee=%20bob%20") == ["b2", "b1"]  # trimmed


def test_the_employee_filter_looks_at_the_name_only_and_treats_percent_as_an_ordinary_character(session, ann):
    make_receipt(session, ann, status=S.SUBMITTED, merchant="a1")

    assert merchants(session, "employee=example.com") == []  # the email is not the name
    assert merchants(session, "employee=%25") == []  # a literal percent sign, not "anything"
    assert merchants(session, "employee=A_n") == []  # and an underscore is not "any one character"


def test_the_employee_filter_combines_with_the_others_and_never_reaches_drafts(session, ann, bob):
    make_receipt(session, ann, status=S.SUBMITTED, merchant="Blue", total_cents=500)
    make_receipt(session, ann, status=S.APPROVED, merchant="Red", total_cents=500)
    make_receipt(session, ann, status=S.REVIEW, merchant="Draft", total_cents=500)
    make_receipt(session, bob, status=S.SUBMITTED, merchant="Blue", total_cents=500)

    assert merchants(session, "employee=ann&status=SUBMITTED") == ["Blue"]
    assert merchants(session, "employee=ann&merchant=red") == ["Red"]
    assert sorted(merchants(session, "employee=ann")) == ["Blue", "Red"]  # the draft stays hidden


def test_the_employee_choice_is_kept_in_the_url_and_ignored_by_an_employees_own_list(session, ann, bob):
    assert manager_params("employee=ann&sort=total").query() == "employee=ann&sort=total"
    assert manager_params("employee=").query() == ""
    make_receipt(session, ann, status=S.SUBMITTED, merchant="mine")
    make_receipt(session, bob, status=S.SUBMITTED, merchant="not mine")

    own = query_receipts(session, ann.id, parse_filters(QueryParams("employee=bob")))

    assert [r.merchant for r in own.rows] == ["mine"]  # an employee only ever sees their own receipts
