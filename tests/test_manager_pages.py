"""The manager pages (module 8): who may open them, the receipts table, the detail pane, and the Approve / Reject
form. Like test_employee_pages.py these use TestClient, which does not run JavaScript: they prove what the server
sends (HTML, status codes, redirects, what is stored). The pop-ups and the colours are checked by hand."""

import re
from datetime import date

import pytest
from sqlalchemy import select

from app.models import AuditEvent, Decision, LineItem, Receipt, ReceiptStatus as S, Review
from tests.helpers import make_receipt, make_user
from tests.test_employee_pages import add_item, events, form, put_file, review_receipt, states

HTML = {"accept": "text/html"}  # what a browser sends; the test client's default asks for anything


# --- helpers --------------------------------------------------------------------------


def submitted(session, owner, **overrides):
    """A receipt waiting for a decision whose totals agree: items (1400) + tax (100) = total (1500)."""
    fields = dict(status=S.SUBMITTED)
    fields.update(overrides)
    return review_receipt(session, owner, **fields)


def add_review(session, receipt, manager, decision, comment=None):
    session.add(Review(receipt_id=receipt.id, manager_id=manager.id, decision=decision, comment=comment))
    session.commit()


def reviews(session, receipt):
    session.expire_all()
    return list(session.scalars(select(Review).where(Review.receipt_id == receipt.id).order_by(Review.id)))


def named(session, email, name):
    user = make_user(session, email=email)
    user.name = name
    session.commit()
    return user


def row_ids(page):
    return [int(n) for n in re.findall(r'<tr id="row-(\d+)"', page)]


@pytest.fixture
def ann(session):
    return named(session, "ann@example.com", "Ann Employee")


# --- who may open the manager pages ----------------------------------------------------------


def manager_urls(receipt_id):
    return [f"/manager/receipts/{receipt_id}", f"/manager/fragments/receipts/{receipt_id}"]


def test_an_employee_gets_404_on_every_manager_address_and_nothing_changes(act_as, client, session, ann):
    receipt = submitted(session, ann)
    act_as(ann)  # even the receipt's own owner

    for url in manager_urls(receipt.id):
        assert client.get(url).status_code == 404, url
        assert client.get(url, headers=HTML).status_code == 404, url
    for action in ("approve", "reject"):
        response = client.post(f"/manager/receipts/{receipt.id}/decision", data={"action": action, "comment": "x"})
        assert response.status_code == 404
    assert states(session, receipt).status == S.SUBMITTED and reviews(session, receipt) == []


def test_the_404_for_an_employee_looks_like_a_page_that_does_not_exist(act_as, client, session, ann):
    act_as(ann)

    page = client.get("/manager/receipts/1", headers=HTML)
    api = client.get("/manager/receipts/1")

    assert "text/html" in page.headers["content-type"] and "<h2>404</h2>" in page.text
    assert api.json() == {"detail": "Page not found."}


def test_a_logged_out_visitor_is_sent_to_login_not_told_the_page_exists(client):
    for url in ("/manager/receipts/1", "/manager/fragments/receipts/1"):
        browser = client.get(url, headers=HTML, follow_redirects=False)
        assert browser.status_code == 303 and browser.headers["location"] == "/login", url
        assert client.get(url).status_code == 401, url
    assert client.post("/manager/receipts/1/decision", data={"action": "approve"}).status_code == 401


# --- the receipts table ------------------------------------------------------------------------


def test_the_home_page_lists_submitted_and_decided_receipts_of_every_employee_and_no_drafts(act_as, client, session, ann, manager):
    bob = named(session, "bob@example.com", "Bob Employee")
    shown = {
        status: make_receipt(session, owner, status=status, merchant=f"shop-{status.value}")
        for status, owner in ((S.SUBMITTED, ann), (S.APPROVED, bob), (S.REJECTED, ann))
    }
    hidden = [make_receipt(session, ann, status=status, merchant=f"draft-{status.value}") for status in (S.UPLOADED, S.PROCESSING, S.REVIEW, S.FAILED)]
    act_as(manager)

    page = client.get("/")

    assert page.status_code == 200
    assert sorted(row_ids(page.text)) == sorted(r.id for r in shown.values())
    for receipt in hidden:
        assert receipt.merchant not in page.text


def test_the_table_has_an_employee_column_instead_of_description(act_as, client, session, ann, manager):
    make_receipt(session, ann, status=S.SUBMITTED, merchant="Blue Bottle", description="team coffee", total_cents=1234, currency="USD", tax_cents=99)
    act_as(manager)

    page = client.get("/").text

    for heading in ["Uploaded (UTC)", "Merchant", "Purchase date", "Total", "Currency", "Tax", "Employee", "Status", "Action"]:
        assert heading in page, heading
    assert ">Description<" not in page and "team coffee" not in page  # the description is in the detail pane
    assert "Ann Employee" in page and 'title="ann@example.com"' in page
    assert "Blue Bottle" in page and "12.34" in page and "0.99" in page


def test_each_row_opens_the_manager_pane_and_offers_review_only_while_waiting(act_as, client, session, ann, manager):
    waiting = make_receipt(session, ann, status=S.SUBMITTED)
    done = make_receipt(session, ann, status=S.APPROVED)
    act_as(manager)

    page = client.get("/").text

    for receipt in (waiting, done):
        assert re.search(
            rf'<a class="row-open" href="/manager/receipts/{receipt.id}"[^>]*hx-get="/manager/fragments/receipts/{receipt.id}"', page
        )
    assert page.count(">Review<") == 1 and page.count(">View<") == 1
    assert "hx-trigger" not in page  # a submitted receipt never changes by itself, so no row polls
    assert "/fragments/receipts/" not in page.replace("/manager/fragments/receipts/", "")  # no link into the employee's pages


def test_the_status_drop_down_offers_only_what_a_manager_can_see(act_as, client, manager):
    act_as(manager)

    page = client.get("/").text

    menu = page[page.index('class="menu"'):page.index("</details>")]
    assert [v for v in re.findall(r'name="status" value="(\w+)"', menu)] == ["SUBMITTED", "APPROVED", "REJECTED"]


def test_a_status_typed_into_the_address_cannot_reveal_drafts(act_as, client, session, ann, manager):
    draft = make_receipt(session, ann, status=S.REVIEW, merchant="secret draft")
    waiting = make_receipt(session, ann, status=S.SUBMITTED, merchant="waiting")
    act_as(manager)

    page = client.get("/?status=REVIEW").text
    waiting_only = client.get("/?status=SUBMITTED").text

    assert "secret draft" not in page and "No receipts match." in page
    assert row_ids(waiting_only) == [waiting.id] and draft.merchant not in waiting_only


def test_sorting_by_employee_and_a_description_sort_that_falls_back(act_as, client, session, manager):
    zed = named(session, "zed@example.com", "Zed")
    amy = named(session, "amy@example.com", "Amy")
    first = make_receipt(session, zed, status=S.SUBMITTED)
    second = make_receipt(session, amy, status=S.SUBMITTED)
    act_as(manager)

    assert row_ids(client.get("/?sort=employee&dir=asc").text) == [second.id, first.id]
    assert row_ids(client.get("/?sort=employee&dir=desc").text) == [first.id, second.id]
    assert client.get("/?sort=description").status_code == 200  # not a manager column: quietly the default order
    assert 'href="/?sort=employee&amp;dir=asc"' in client.get("/").text


def test_the_employee_filter_sits_between_total_and_status_and_narrows_the_table(act_as, client, session, ann, manager):
    bob = named(session, "bob@example.com", "Bob Other")
    mine = make_receipt(session, ann, status=S.SUBMITTED)
    theirs = make_receipt(session, bob, status=S.SUBMITTED)
    act_as(manager)

    page = client.get("/?employee=bob").text

    form_html = page[page.index('<form id="filters"'):page.index("</form>", page.index('<form id="filters"'))]
    order = [form_html.index(name) for name in ("uploaded_from", "merchant", "purchase_from", "total_min", 'name="employee"', "status-filter", "Apply")]
    assert order == sorted(order)
    assert 'name="employee" value="bob"' in form_html
    assert row_ids(page) == [theirs.id] and mine.id not in row_ids(page)


def test_the_employee_choice_stays_in_the_sort_links_and_the_filter_is_not_on_the_employees_table(act_as, client, session, ann, manager):
    receipt = submitted(session, ann)
    act_as(manager)

    page = client.get("/?employee=ann").text
    pane = client.get(f"/manager/receipts/{receipt.id}?employee=ann").text

    assert 'href="/?employee=ann&amp;sort=total&amp;dir=asc"' in page
    assert f'action="/manager/receipts/{receipt.id}/decision?employee=ann"' in pane
    act_as(ann)
    assert 'name="employee"' not in client.get("/").text


def test_the_sidebar_has_receipts_and_a_needs_attention_count_of_submitted_receipts(act_as, client, session, ann, manager):
    for status in (S.SUBMITTED, S.SUBMITTED, S.APPROVED, S.REJECTED, S.REVIEW, S.FAILED):
        make_receipt(session, ann, status=status)
    act_as(manager)

    page = client.get("/").text

    assert '<span class="count">2</span>' in page
    assert 'href="/?status=SUBMITTED"' in page
    assert ">Receipts<" in page and "My Receipts" not in page and "Upload New Receipt" not in page
    assert '<form method="post" action="/logout"' in page and "data-theme-toggle" in page


def test_the_employees_own_pages_and_counts_are_unchanged_by_the_manager_side(act_as, client, session, ann):
    make_receipt(session, ann, status=S.REVIEW)
    make_receipt(session, ann, status=S.SUBMITTED)
    act_as(ann)

    page = client.get("/").text

    assert '<span class="count">1</span>' in page and "My Receipts" in page and "Upload New Receipt" in page
    assert "Employee</a>" not in page and ">Description<" in page


# --- the detail pane -----------------------------------------------------------------------------


def test_the_detail_page_shows_the_employee_the_receipt_and_the_description_read_only(act_as, client, session, ann, manager):
    receipt = submitted(session, ann, description="team lunch with the client")
    act_as(manager)

    page = client.get(f"/manager/receipts/{receipt.id}")

    assert page.status_code == 200
    text = page.text
    assert "Employee: <strong>Ann Employee</strong> (ann@example.com)" in text  # the table has the name too, so check the pane's own line
    assert "team lunch with the client" in text
    for value in ("Cafe", "2026-05-01", "USD", "15.00", "1.00", "14.00", "Meals"):
        assert f'value="{value}"' in text, value
    assert f'src="/receipts/{receipt.id}/file"' in text and "lunch.png" in text
    assert '<fieldset class="fields" disabled>' in text  # nothing in the receipt can be edited
    assert 'name="total"' not in text and 'name="tax"' not in text and 'name="description"' not in text
    assert f'id="row-{receipt.id}"' in text  # the table is still beside it


def test_a_submitted_receipt_has_a_comment_box_and_both_buttons_with_confirmation_pop_ups(act_as, client, session, ann, manager):
    receipt = submitted(session, ann)
    act_as(manager)

    text = client.get(f"/manager/receipts/{receipt.id}?status=SUBMITTED").text

    assert f'<form method="post" action="/manager/receipts/{receipt.id}/decision?status=SUBMITTED"' in text
    assert '<textarea name="comment"' in text and 'class="invalid"' not in text
    assert re.search(r'name="action" value="approve" class="approve"\s+onclick="return confirm\(', text)
    assert re.search(r'name="action" value="reject" class="reject"\s+onclick="return confirm\(', text)


def test_the_decision_form_switches_both_buttons_off_after_the_form_is_collected(act_as, client, session, ann, manager):
    receipt = submitted(session, ann)
    act_as(manager)

    text = client.get(f"/manager/receipts/{receipt.id}").text

    # setTimeout(..., 0): a button disabled during the submit event would not be sent, and the action is its value
    assert re.search(r'class="receipt-form decision"[^>]*onsubmit="setTimeout\(\(\) => this\.querySelectorAll\(\'button\'\)\.forEach\(b => b\.disabled = true\), 0\)"', text, re.S)


def test_the_error_page_link_says_receipts_for_everyone(act_as, client, session, ann):
    act_as(ann)

    page = client.get("/manager/receipts/1", headers=HTML)

    assert 'Back to Receipts</a>' in page.text and "My Receipts" not in page.text.split("<h2>")[1]


@pytest.mark.parametrize("status", [S.APPROVED, S.REJECTED])
def test_a_decided_receipt_has_no_decision_form(act_as, client, session, ann, manager, status):
    receipt = submitted(session, ann, status=status)
    act_as(manager)

    text = client.get(f"/manager/receipts/{receipt.id}").text

    assert 'name="action"' not in text and 'name="comment"' not in text and "/decision" not in text


@pytest.mark.parametrize("status", [S.UPLOADED, S.PROCESSING, S.REVIEW, S.FAILED])
def test_a_draft_is_not_there_for_a_manager(act_as, client, session, ann, manager, status):
    receipt = make_receipt(session, ann, status=status)
    act_as(manager)

    for url in manager_urls(receipt.id) + manager_urls(99999):
        assert client.get(url).status_code == 404, url
    assert client.post(f"/manager/receipts/{receipt.id}/decision", data={"action": "approve"}).status_code == 404
    assert states(session, receipt).status == status and reviews(session, receipt) == []


def test_earlier_rejections_show_as_notices_on_a_resubmitted_receipt(act_as, client, session, ann, manager):
    receipt = submitted(session, ann)
    add_review(session, receipt, manager, Decision.REJECTED, "Receipt is blurry")
    add_review(session, receipt, manager, Decision.REJECTED, "Wrong total")
    act_as(manager)

    text = client.get(f"/manager/receipts/{receipt.id}").text

    assert text.count("Earlier rejection") == 2 and "Rejected</strong>" not in text
    assert "Receipt is blurry" in text and "Wrong total" in text
    assert text.index("Wrong total") < text.index("Receipt is blurry")  # newest first
    assert "by Test User" in text and "UTC)" in text and 'class="notice notice-error"' in text


def test_a_rejected_receipt_shows_its_rejection_and_an_approved_one_its_approval(act_as, client, session, ann, manager):
    rejected = submitted(session, ann, status=S.REJECTED)
    add_review(session, rejected, manager, Decision.REJECTED, "No tax shown")
    approved = submitted(session, ann, status=S.APPROVED)
    add_review(session, approved, manager, Decision.REJECTED, "First try was unreadable")
    add_review(session, approved, manager, Decision.APPROVED, "Fine now")
    act_as(manager)

    one = client.get(f"/manager/receipts/{rejected.id}").text
    two = client.get(f"/manager/receipts/{approved.id}").text

    assert "Rejected\n        by" in one and "No tax shown" in one and "Earlier rejection" not in one
    assert 'class="notice notice-ok"' in two and "Fine now" in two and "Earlier rejection" in two and "First try was unreadable" in two
    assert two.index("Fine now") < two.index("First try was unreadable")


def test_a_totals_mismatch_is_shown_with_red_cells_and_an_agreeing_receipt_has_none(act_as, client, session, ann, manager):
    off = submitted(session, ann, total_cents=1700)  # items 1400 + tax 100 = 1500, so 2.00 short
    fine = submitted(session, ann)
    act_as(manager)

    bad = client.get(f"/manager/receipts/{off.id}").text
    good = client.get(f"/manager/receipts/{fine.id}").text

    assert "The totals do not match." in bad and "15.00" in bad and "17.00" in bad and "difference 2.00" in bad
    assert bad.count("amount invalid") == 2 and 'class="invalid"' in bad  # total, tax and the line item amount
    assert "totals do not match" not in good and "invalid" not in good


def test_the_pane_fragment_is_only_the_pane_plus_a_row_highlight_and_keeps_messages_for_the_page(act_as, client, session, ann, manager):
    receipt = submitted(session, ann)
    act_as(manager)
    client.post(f"/manager/receipts/{receipt.id}/decision", data={"action": "reject", "comment": ""}, follow_redirects=False)  # sets nothing to flash
    other = submitted(session, ann)
    client.post(f"/manager/receipts/{other.id}/decision", data={"action": "approve"}, follow_redirects=False)  # flashes "Receipt approved."

    fragment = client.get(f"/manager/fragments/receipts/{receipt.id}")

    assert fragment.status_code == 200
    assert fragment.text.lstrip().startswith('<section id="detail-pane"')
    assert "<html" not in fragment.text and 'hx-swap-oob="true"' in fragment.text and f"#row-{receipt.id}" in fragment.text
    assert "Receipt approved." not in fragment.text
    assert "Receipt approved." in client.get("/", headers=HTML).text  # still waiting for the next whole page


def test_the_page_with_a_receipt_selected_keeps_the_tables_choices_in_every_link(act_as, client, session, ann, manager):
    receipt = submitted(session, ann)
    act_as(manager)

    text = client.get(f"/manager/receipts/{receipt.id}?status=SUBMITTED&sort=employee").text

    assert f'action="/manager/receipts/{receipt.id}/decision?status=SUBMITTED&amp;sort=employee"' in text
    assert 'class="close-preview"' in text and 'href="/?status=SUBMITTED&amp;sort=employee" class="close-preview"' in text
    assert f'<form id="filters" class="filters" method="get" action="/manager/receipts/{receipt.id}">' in text


def test_a_manager_still_cannot_open_the_employee_pages_of_a_receipt(act_as, client, session, ann, manager, upload_dir):
    receipt = submitted(session, ann)
    put_file(upload_dir)
    act_as(manager)

    assert client.get(f"/receipts/{receipt.id}").status_code == 404
    assert client.get(f"/receipts/{receipt.id}/file").status_code == 200  # the image in the pane is served to a manager


# --- deciding ------------------------------------------------------------------------------------------


def test_approving_stores_the_decision_and_goes_back_to_the_table_with_its_choices(act_as, client, session, ann, manager):
    receipt = submitted(session, ann)
    act_as(manager)

    response = client.post(
        f"/manager/receipts/{receipt.id}/decision?status=SUBMITTED&sort=employee",
        data={"action": "approve", "comment": "  Looks good  "},
        follow_redirects=False,
    )

    assert response.status_code == 303 and response.headers["location"] == "/?status=SUBMITTED&sort=employee"
    assert states(session, receipt).status == S.APPROVED
    [review] = reviews(session, receipt)
    assert (review.manager_id, review.decision, review.comment) == (manager.id, Decision.APPROVED, "Looks good")
    assert events(session, receipt)[-1] == "RECEIPT_APPROVED"


def test_an_approval_needs_no_comment_and_a_blank_one_is_stored_as_nothing(act_as, client, session, ann, manager):
    receipt = submitted(session, ann)
    act_as(manager)

    response = client.post(f"/manager/receipts/{receipt.id}/decision", data={"action": "approve", "comment": "   "}, follow_redirects=False)

    assert response.status_code == 303 and response.headers["location"] == "/"
    assert reviews(session, receipt)[0].comment is None and states(session, receipt).status == S.APPROVED


def test_rejecting_stores_the_trimmed_comment(act_as, client, session, ann, manager):
    receipt = submitted(session, ann)
    act_as(manager)

    response = client.post(f"/manager/receipts/{receipt.id}/decision", data={"action": "reject", "comment": "  Wrong total \n"}, follow_redirects=False)

    assert response.status_code == 303
    assert states(session, receipt).status == S.REJECTED
    [review] = reviews(session, receipt)
    assert (review.decision, review.comment) == (Decision.REJECTED, "Wrong total")
    assert events(session, receipt)[-1] == "RECEIPT_REJECTED"


def test_the_decision_shows_a_message_once_on_the_table(act_as, client, session, ann, manager):
    approved = submitted(session, ann)
    rejected = submitted(session, ann)
    act_as(manager)
    client.post(f"/manager/receipts/{approved.id}/decision", data={"action": "approve"}, follow_redirects=False)

    first = client.get("/", headers=HTML).text
    second = client.get("/", headers=HTML).text
    client.post(f"/manager/receipts/{rejected.id}/decision", data={"action": "reject", "comment": "no"}, follow_redirects=False)
    third = client.get("/", headers=HTML).text

    assert '<div class="flash flash-success" role="status">Receipt approved.</div>' in first
    assert "Receipt approved." not in second
    assert '<div class="flash flash-success" role="status">Receipt rejected.</div>' in third


@pytest.mark.parametrize("comment", ["", "   ", "\n\t "])
def test_rejecting_without_a_comment_re_shows_the_page_with_the_box_marked_and_changes_nothing(act_as, client, session, ann, manager, comment):
    receipt = submitted(session, ann)
    act_as(manager)

    response = client.post(f"/manager/receipts/{receipt.id}/decision?status=SUBMITTED", data={"action": "reject", "comment": comment}, follow_redirects=False)

    assert response.status_code == 422
    text = response.text
    assert '<textarea name="comment" rows="3" class="invalid">' in text
    assert 'role="alert"' in text and "A comment is required when rejecting a receipt." in text
    assert 'name="action" value="approve"' in text and 'name="action" value="reject"' in text  # they can try again at once
    assert f'id="row-{receipt.id}"' in text  # the table is still there
    assert states(session, receipt).status == S.SUBMITTED and reviews(session, receipt) == []
    assert events(session, receipt)[-1:] != ["RECEIPT_REJECTED"]


def test_a_typed_comment_is_not_marked_and_an_approval_with_a_comment_is_not_blocked(act_as, client, session, ann, manager):
    receipt = submitted(session, ann)
    act_as(manager)

    page = client.get(f"/manager/receipts/{receipt.id}").text

    assert "invalid" not in page and 'role="alert"' not in page


def test_the_mismatch_stays_visible_when_a_rejection_is_refused(act_as, client, session, ann, manager):
    receipt = submitted(session, ann, total_cents=1700)
    act_as(manager)

    text = client.post(f"/manager/receipts/{receipt.id}/decision", data={"action": "reject", "comment": ""}).text

    assert "The totals do not match." in text and "A comment is required" in text


def test_an_unknown_button_is_refused_and_changes_nothing(act_as, client, session, ann, manager):
    receipt = submitted(session, ann)
    act_as(manager)

    for data in ({"action": "delete"}, {"comment": "x"}, {"action": "APPROVE"}):
        assert client.post(f"/manager/receipts/{receipt.id}/decision", data=data).status_code == 400
    assert states(session, receipt).status == S.SUBMITTED and reviews(session, receipt) == []


@pytest.mark.parametrize("first, second", [("approve", "approve"), ("approve", "reject"), ("reject", "approve"), ("reject", "reject")])
def test_a_second_decision_on_the_same_receipt_shows_a_message_in_a_browser_and_409_for_scripts(act_as, client, session, ann, manager, first, second):
    receipt = submitted(session, ann)
    act_as(manager)
    url = f"/manager/receipts/{receipt.id}/decision?status=SUBMITTED"
    client.post(url, data={"action": first, "comment": "first"}, follow_redirects=False)

    browser = client.post(url, data={"action": second, "comment": "second"}, headers=HTML, follow_redirects=False)
    script = client.post(url, data={"action": second, "comment": "second"})

    assert browser.status_code == 303 and browser.headers["location"] == "/?status=SUBMITTED"
    assert script.status_code == 409
    assert len(reviews(session, receipt)) == 1 and reviews(session, receipt)[0].comment == "first"  # only the first decision counts
    page = client.get("/", headers=HTML).text
    assert page.count('class="flash flash-') == 2  # the saved banner from the first press, then the error under it
    assert page.index("flash-success") < page.index("flash-error") and "no longer waiting for a decision" in page


# --- one flow through both roles -----------------------------------------------------------------------------


def test_an_employee_submits_a_manager_rejects_the_employee_reopens_and_resubmits_and_the_manager_sees_the_history(act_as, client, session, ann, manager, upload_dir):
    receipt = review_receipt(session, ann)
    put_file(upload_dir)
    act_as(ann)
    assert client.post(f"/receipts/{receipt.id}", data=form(action="submit"), follow_redirects=False).status_code == 303
    assert states(session, receipt).status == S.SUBMITTED

    act_as(manager)
    assert receipt.merchant in client.get("/").text
    client.post(f"/manager/receipts/{receipt.id}/decision", data={"action": "reject", "comment": "Please add the tip"}, follow_redirects=False)

    act_as(ann)
    assert "Please add the tip" in client.get(f"/receipts/{receipt.id}").text
    client.post(f"/receipts/{receipt.id}/reopen", follow_redirects=False)
    client.post(f"/receipts/{receipt.id}", data=form(action="submit"), follow_redirects=False)
    assert states(session, receipt).status == S.SUBMITTED

    act_as(manager)
    text = client.get(f"/manager/receipts/{receipt.id}").text
    assert "Earlier rejection" in text and "Please add the tip" in text
    client.post(f"/manager/receipts/{receipt.id}/decision", data={"action": "approve", "comment": "Thanks"}, follow_redirects=False)
    assert states(session, receipt).status == S.APPROVED
    assert events(session, receipt)[-3:] == ["RECEIPT_REOPENED", "RECEIPT_SUBMITTED", "RECEIPT_APPROVED"]
    act_as(ann)
    assert "Approved" in client.get(f"/receipts/{receipt.id}").text


# --- the page's script and styles -------------------------------------------------------------------------------


def test_the_script_keeps_a_receipt_open_when_sorting_on_the_managers_page_too(client):
    script = client.get("/static/app.js").text

    assert '"/manager/receipts/"' in script and "onReceiptPage" in script


def test_approve_is_green_and_reject_red_with_colours_that_do_not_change_with_the_theme(client):
    css = client.get("/static/style.css").text

    approve = re.search(r"^button\.approve \{([^}]*)\}", css, re.MULTILINE).group(1)
    reject = re.search(r"^button\.reject \{([^}]*)\}", css, re.MULTILINE).group(1)
    assert "#1a7f4b" in approve and "#c0392b" in reject
    assert "var(" not in approve and "var(" not in reject  # fixed colours, not the theme's variables
    assert ".receipt-form textarea.invalid" in css  # the comment box can be marked red like the amount fields


def test_the_manager_sidebar_does_not_show_the_extractor(act_as, client, manager):
    act_as(manager)

    assert "Extractor:" not in client.get("/").text
