"""Duplicate detection (module 10): what matches what, who is warned, what is refused, and what is recorded."""

from datetime import date

import pytest
from sqlalchemy import select

from app.models import AuditEvent, ReceiptStatus as S
from app.services.duplicates import find_duplicates
from app.services.workflow import ValidationFailed, approve, reject, reopen, submit
from tests.test_employee_pages import form, review_receipt, states

SAME = "d" * 64
HTML = {"accept": "text/html"}


def hand_in(session, receipt, owner):
    submit(session, receipt, owner)
    session.commit()
    return receipt


def submit_detail(session, receipt):
    return session.scalars(
        select(AuditEvent.detail)
        .where(AuditEvent.receipt_id == receipt.id, AuditEvent.event_type == "RECEIPT_SUBMITTED")
        .order_by(AuditEvent.id.desc())
    ).first()


def ids(receipts):
    return [r.id for r in receipts]


# --- exact duplicates -----------------------------------------------------------------


@pytest.mark.parametrize("same_owner", [True, False])
def test_the_same_file_cannot_be_submitted_a_second_time(session, employee, other_employee, same_owner):
    second_owner = employee if same_owner else other_employee
    first = hand_in(session, review_receipt(session, employee, file_hash=SAME), employee)
    # Different details on purpose: the file alone decides.
    second = review_receipt(session, second_owner, file_hash=SAME, merchant="Elsewhere")

    with pytest.raises(ValidationFailed) as refused:
        submit(session, second, second_owner)

    assert "exact file" in refused.value.problems[0]
    assert ("your receipt" in refused.value.problems[0]) is same_owner
    assert states(session, second).status == S.REVIEW
    assert submit_detail(session, second) is None
    assert find_duplicates(session, states(session, first)).exact == []  # the first one is never the one warned


def test_an_approved_receipt_still_blocks_its_file(session, employee, manager):
    first = hand_in(session, review_receipt(session, employee, file_hash=SAME), employee)
    approve(session, first, manager)
    session.commit()
    with pytest.raises(ValidationFailed):
        submit(session, review_receipt(session, employee, file_hash=SAME), employee)


@pytest.mark.parametrize("status", [S.UPLOADED, S.PROCESSING, S.FAILED, S.REVIEW, S.REJECTED])
def test_a_receipt_that_is_not_handed_in_blocks_nothing(session, employee, status):
    review_receipt(session, employee, file_hash=SAME, status=status)
    second = review_receipt(session, employee, file_hash=SAME)
    hand_in(session, second, employee)
    assert second.status == S.SUBMITTED


def test_a_rejected_receipt_cannot_come_back_once_its_file_was_submitted_again(session, employee, manager):
    first = hand_in(session, review_receipt(session, employee, file_hash=SAME), employee)
    reject(session, first, manager, "Wrong total")
    session.commit()
    hand_in(session, review_receipt(session, employee, file_hash=SAME), employee)
    reopen(session, first, employee)
    session.commit()
    with pytest.raises(ValidationFailed):
        submit(session, first, employee)


# --- near duplicates --------------------------------------------------------------------


def test_a_near_duplicate_ignores_capitals_and_warns_only_the_later_one(session, employee, manager):
    first = hand_in(session, review_receipt(session, employee, merchant="Café Ünion"), employee)
    second = review_receipt(session, employee, merchant="CAFÉ ÜNION")
    assert ids(find_duplicates(session, second).near) == [first.id]

    hand_in(session, second, employee)  # it only warns
    approve(session, second, manager)
    session.commit()

    assert second.status == S.APPROVED
    assert ids(find_duplicates(session, second).near) == [first.id]
    assert find_duplicates(session, first).near == []
    assert submit_detail(session, second)["near_duplicate_ids"] == [first.id]
    assert "near_duplicate_ids" not in submit_detail(session, first)


@pytest.mark.parametrize(
    "change",
    [{"merchant": "Other"}, {"purchase_date": date(2026, 5, 2)}, {"total_cents": 1501}, {"currency": "EUR"},
     {"merchant": None}, {"purchase_date": None}, {"total_cents": None}, {"currency": None}],
)
def test_every_one_of_the_four_fields_must_be_there_and_agree(session, employee, change):
    hand_in(session, review_receipt(session, employee), employee)
    assert find_duplicates(session, review_receipt(session, employee, **change)).near == []


def test_a_resubmitted_receipt_counts_as_the_later_one(session, employee, manager):
    first = hand_in(session, review_receipt(session, employee), employee)
    reject(session, first, manager, "Fix it")
    session.commit()
    second = hand_in(session, review_receipt(session, employee), employee)
    reopen(session, first, employee)
    session.commit()
    hand_in(session, first, employee)
    assert ids(find_duplicates(session, first).near) == [second.id]
    assert find_duplicates(session, second).near == []


@pytest.mark.parametrize("status", [S.UPLOADED, S.PROCESSING, S.FAILED, S.REJECTED])
def test_other_statuses_show_no_matches(session, employee, status):
    hand_in(session, review_receipt(session, employee, file_hash=SAME), employee)
    found = find_duplicates(session, review_receipt(session, employee, file_hash=SAME, status=status))
    assert (found.exact, found.near) == ([], [])


# --- the pages --------------------------------------------------------------------------


def test_my_own_near_duplicate_asks_for_submit_anyway(act_as, client, session, employee):
    first = hand_in(session, review_receipt(session, employee), employee)
    second = review_receipt(session, employee)
    act_as(employee)

    page = client.get(f"/receipts/{second.id}").text
    assert "Possible duplicate." in page and f'href="/receipts/{first.id}"' in page
    assert 'value="submit_anyway"' in page and "looks like a receipt you already submitted" in page

    held = client.post(f"/receipts/{second.id}", data=form(action="submit"), headers=HTML)
    assert "press Submit anyway" in held.text
    assert states(session, second).status == S.REVIEW

    client.post(f"/receipts/{second.id}", data=form(action="submit_anyway"))
    assert states(session, second).status == S.SUBMITTED


def test_another_employees_near_duplicate_is_shown_to_the_manager_only(
    act_as, client, session, employee, other_employee, manager
):
    first = hand_in(session, review_receipt(session, other_employee), other_employee)
    second = review_receipt(session, employee)
    act_as(employee)
    page = client.get(f"/receipts/{second.id}").text
    assert "Possible duplicate" not in page and 'value="submit_anyway"' not in page
    client.post(f"/receipts/{second.id}", data=form(action="submit"))  # no extra step
    assert states(session, second).status == S.SUBMITTED
    page = client.get(f"/receipts/{second.id}").text
    assert "Possible duplicate" not in page and f"/receipts/{first.id}" not in page  # history included

    act_as(manager)
    page = client.get(f"/manager/receipts/{second.id}").text
    assert "Possible duplicate from another employee." in page
    assert f'href="/manager/receipts/{first.id}"' in page
    assert "Possible duplicate at submission" in page
    assert "Possible duplicate" not in client.get(f"/manager/receipts/{first.id}").text


def test_an_exact_duplicate_of_someone_elses_file_is_refused_without_naming_them(
    act_as, client, session, employee, other_employee
):
    other_employee.name = "Secret Colleague"
    session.commit()
    first = hand_in(session, review_receipt(session, other_employee, file_hash=SAME, merchant="Hidden"), other_employee)
    second = review_receipt(session, employee, file_hash=SAME)
    act_as(employee)

    response = client.post(f"/receipts/{second.id}", data=form(action="submit_anyway"))

    assert response.status_code == 422
    assert "has already been submitted" in response.text
    assert "Secret Colleague" not in response.text and f"/receipts/{first.id}\"" not in response.text
    assert states(session, second).status == S.REVIEW


def test_my_own_exact_duplicate_links_to_the_first(act_as, client, session, employee):
    first = hand_in(session, review_receipt(session, employee, file_hash=SAME), employee)
    second = review_receipt(session, employee, file_hash=SAME)
    act_as(employee)
    page = client.get(f"/receipts/{second.id}").text
    assert "Duplicate file." in page and f'href="/receipts/{first.id}"' in page
    assert "This one cannot be submitted." in page


def test_if_two_copies_are_already_in_only_the_later_one_is_flagged(session, employee):
    # Possible in data saved before this check existed.
    first = review_receipt(session, employee, file_hash=SAME, status=S.SUBMITTED)
    second = review_receipt(session, employee, file_hash=SAME, status=S.SUBMITTED)
    assert ids(find_duplicates(session, second).exact) == [first.id]
    assert find_duplicates(session, first).exact == []
