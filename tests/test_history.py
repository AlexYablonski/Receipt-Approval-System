"""The History section (module 10): what it says, and what each role may read in it."""

from app.models import ReceiptStatus as S
from app.services.history import receipt_history
from app.services.workflow import approve, register_upload, reject, reopen, submit, transition
from tests.test_employee_pages import add_item


def lived(session, employee, manager):
    """Upload, extraction, rejection, reopening, resubmission and approval."""
    employee.name, manager.name = "Ann Employee", "Max Manager"
    receipt = register_upload(session, employee, original_filename="<b>x</b>.png", generated_filename="x.png", file_hash="e" * 64)
    transition(session, receipt, S.PROCESSING, None, {"extractor": "mock"})
    receipt.merchant, receipt.currency, receipt.total_cents = "Cafe", "USD", 1500
    receipt.purchase_date = receipt.created_at.date() if receipt.created_at else None
    transition(session, receipt, S.REVIEW, None, {"extractor": "mock", "line_item_count": 1})
    session.commit()
    add_item(session, receipt, 1000, "Meals")
    submit(session, receipt, employee)
    reject(session, receipt, manager, "Total looks wrong")
    reopen(session, receipt, employee)
    submit(session, receipt, employee)
    approve(session, receipt, manager)
    session.commit()
    return receipt


def lines(entries):
    return [f"{e.who} {e.what}" for e in entries]


def test_the_history_tells_the_story_in_order(session, employee, manager):
    receipt = lived(session, employee, manager)
    assert lines(receipt_history(session, receipt, employee)) == [
        "You uploaded <b>x</b>.png",
        "System started reading the receipt with Mock",
        "System finished reading the receipt",
        "You submitted it for approval",
        "Your manager rejected it",
        "You reopened it for editing",
        "You submitted it for approval",
        "Your manager approved it",
    ]
    entries = receipt_history(session, receipt, manager)
    assert lines(entries)[3:5] == ["Ann Employee submitted it for approval", "You rejected it"]
    assert entries[3].notes == ["Totals did not match (difference 5.00)."]
    assert entries[4].notes == ["Comment: Total looks wrong"]


def test_both_pages_show_it_escaped_and_without_the_file_hash(act_as, client, session, employee, manager):
    receipt = lived(session, employee, manager)
    for user, url in ((employee, f"/receipts/{receipt.id}"), (manager, f"/manager/receipts/{receipt.id}")):
        act_as(user)
        page = client.get(url).text
        assert "History of &lt;b&gt;x&lt;/b&gt;.png (8)" in page
        # under the table, not in the detail pane
        assert page.index('id="history-region"') < page.index('id="detail-pane"')
        assert "&lt;b&gt;x&lt;/b&gt;.png" in page and "<b>x</b>" not in page
        assert "e" * 64 not in page
    act_as(employee)
    assert "Max Manager" not in client.get(f"/receipts/{receipt.id}").text


def test_opening_a_receipt_without_a_page_reload_brings_its_history_along(act_as, client, session, employee, manager):
    receipt = lived(session, employee, manager)
    for user, url in ((employee, f"/fragments/receipts/{receipt.id}"), (manager, f"/manager/fragments/receipts/{receipt.id}")):
        act_as(user)
        assert '<div id="history-region" hx-swap-oob="true">' in client.get(url).text
    for user in (employee, manager):
        act_as(user)
        page = client.get("/").text  # nothing selected: the place is there, and empty
        assert 'id="history-region"' in page and 'class="history"' not in page
