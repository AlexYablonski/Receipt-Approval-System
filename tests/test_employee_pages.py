"""The employee pages (module 7): the My Receipts table, the detail pane, saving and submitting, the other
moves, the HTMX fragments, and how errors look to a browser.

These use TestClient, which does not run JavaScript: it proves what the server sends (the HTML, the polling
and swap attributes, the status codes). That the browser then does the right thing with them (polling,
swapping, the pop-up) is checked by hand; see the README. The user is chosen by replacing get_current_user
(the real login is tested in test_auth.py)."""

import re
from datetime import date

import pytest
from sqlalchemy import select

from app.config import settings
from app.models import AuditEvent, Category, Decision, LineItem, Receipt, ReceiptStatus as S, Review
from tests.helpers import make_receipt

HTML = {"accept": "text/html"}  # what a browser sends; the test client's default asks for anything
PNG = b"\x89PNG\r\n\x1a\n" + b"fake image bytes"


# --- helpers --------------------------------------------------------------------------


def category_id(session, name):
    return session.scalar(select(Category.id).where(Category.name == name))


def add_item(session, receipt, cents, category=None):
    session.add(LineItem(receipt_id=receipt.id, amount_cents=cents, category_id=category_id(session, category) if category else None))
    session.commit()


def review_receipt(session, owner, **overrides):
    """A receipt in REVIEW that is ready to submit: items (1400) + tax (100) = total (1500)."""
    fields = dict(
        status=S.REVIEW, merchant="Cafe", purchase_date=date(2026, 5, 1), total_cents=1500, currency="USD", tax_cents=100,
        original_filename="lunch.png", generated_filename="lunch.png",
    )
    fields.update(overrides)
    receipt = make_receipt(session, owner, **fields)
    add_item(session, receipt, 1400, "Meals")
    return receipt


def put_file(upload_dir, name="lunch.png"):
    upload_dir.mkdir(parents=True, exist_ok=True)
    (upload_dir / name).write_bytes(PNG)


def form(**overrides):
    data = {
        "merchant": "Cafe", "purchase_date": "2026-05-01", "currency": "usd", "total": "15.00", "tax": "1.00",
        "description": "", "item_amount": ["14.00"], "item_category": ["meals"], "action": "save",
    }
    data.update(overrides)
    return data


def states(session, receipt):
    session.expire_all()
    return session.get(Receipt, receipt.id)


def events(session, receipt):
    return list(session.scalars(select(AuditEvent.event_type).where(AuditEvent.receipt_id == receipt.id).order_by(AuditEvent.id)))


# --- My Receipts: the table ---------------------------------------------------------------


def test_the_table_lists_only_my_receipts_with_every_column(act_as, client, session, employee, other_employee):
    make_receipt(
        session, employee, status=S.SUBMITTED, merchant="Blue Bottle", purchase_date=date(2026, 4, 2), total_cents=1234,
        currency="USD", tax_cents=99, description="team coffee",
    )
    make_receipt(session, other_employee, merchant="Somebody Else's Shop")
    act_as(employee)

    page = client.get("/")

    assert page.status_code == 200
    for expected in ["Blue Bottle", "2026-04-02", "12.34", "USD", "0.99", "team coffee", "SUBMITTED"]:
        assert expected in page.text
    assert "Somebody Else" not in page.text
    for heading in ["Uploaded (UTC)", "Merchant", "Purchase date", "Total", "Currency", "Tax", "Description", "Status", "Action"]:
        assert heading in page.text


def test_an_empty_table_says_so(act_as, client, employee):
    act_as(employee)

    assert "No receipts match." in client.get("/").text


def test_rows_that_are_still_being_extracted_poll_themselves_and_finished_rows_do_not(act_as, client, session, employee):
    uploaded = make_receipt(session, employee, status=S.UPLOADED)
    processing = make_receipt(session, employee, status=S.PROCESSING)
    done = make_receipt(session, employee, status=S.REVIEW)
    act_as(employee)

    page = client.get("/").text

    for receipt in (uploaded, processing):
        assert re.search(rf'<tr id="row-{receipt.id}" hx-get="/fragments/receipts/{receipt.id}/row" hx-trigger="every 2s" hx-swap="outerHTML"', page)
    assert f'<tr id="row-{done.id}">' in page
    assert page.count('class="spinner"') == 2  # one for each row in progress


@pytest.mark.parametrize(
    "status, expected, not_expected",
    [
        (S.UPLOADED, ">View<", "Retry"),
        (S.PROCESSING, ">View<", "Retry"),
        (S.FAILED, ">Retry<", "Review &amp; edit"),
        (S.REVIEW, "Review &amp; edit", ">View<"),
        (S.SUBMITTED, ">View<", "Review &amp; edit"),
        (S.APPROVED, ">View<", "Review &amp; edit"),
        (S.REJECTED, "View comment &amp; reopen", ">Retry<"),
    ],
)
def test_each_status_offers_its_own_row_action(act_as, client, session, employee, status, expected, not_expected):
    make_receipt(session, employee, status=status)
    act_as(employee)

    page = client.get("/").text

    assert expected in page
    assert not_expected not in page


def test_a_failed_row_offers_both_retry_and_manual_entry_as_post_forms(act_as, client, session, employee):
    receipt = make_receipt(session, employee, status=S.FAILED)
    act_as(employee)

    page = client.get("/?sort=merchant").text

    assert f'<form method="post" action="/receipts/{receipt.id}/retry?sort=merchant"' in page
    assert f'<form method="post" action="/receipts/{receipt.id}/manual-entry?sort=merchant"' in page


def test_clicking_a_row_opens_the_pane_without_reloading_and_keeps_the_address_usable(act_as, client, session, employee):
    receipt = make_receipt(session, employee, status=S.REVIEW)
    act_as(employee)

    page = client.get("/?status=REVIEW").text

    assert f'href="/receipts/{receipt.id}?status=REVIEW"' in page  # works without JavaScript
    assert f'hx-get="/fragments/receipts/{receipt.id}?status=REVIEW"' in page
    assert 'hx-target="#detail-pane"' in page
    assert f'hx-push-url="/receipts/{receipt.id}?status=REVIEW"' in page


def test_sort_links_toggle_the_direction_and_mark_the_active_column(act_as, client, employee):
    act_as(employee)

    page = client.get("/?sort=total&dir=asc&status=REVIEW").text

    assert 'href="/?status=REVIEW&amp;sort=total&amp;dir=desc"' in page  # the active column flips
    assert "Total ▲" in page
    assert 'href="/?status=REVIEW&amp;sort=merchant&amp;dir=asc"' in page  # another column starts ascending


def test_the_filter_form_shows_the_current_choices_and_reports_ignored_ones(act_as, client, employee):
    act_as(employee)

    page = client.get("/?status=FAILED&merchant=cafe&total_min=5&uploaded_from=nonsense").text

    assert re.search(r'value="FAILED" checked', page)
    assert 'value="cafe"' in page and 'name="total_min" inputmode="decimal" size="8" value="5"' in page
    assert "Uploaded from: &#39;nonsense&#39; is not a date" in page


def test_paging_links_appear_only_when_there_is_more(act_as, client, session, employee):
    for _ in range(51):
        make_receipt(session, employee)
    act_as(employee)

    first = client.get("/").text
    second = client.get("/?page=2").text

    assert "Showing 1&ndash;50 of 51" in first and "Next &rsaquo;" in first and "Previous" not in first
    assert "Showing 51&ndash;51 of 51" in second and "Previous" in second and "Next &rsaquo;" not in second


def test_the_sidebar_counts_receipts_that_need_attention_and_links_to_them(act_as, client, session, employee):
    for status in (S.FAILED, S.REVIEW, S.REJECTED, S.SUBMITTED, S.APPROVED):
        make_receipt(session, employee, status=status)
    act_as(employee)

    page = client.get("/").text

    assert '<span class="count">3</span>' in page
    assert 'href="/?status=FAILED&amp;status=REVIEW&amp;status=REJECTED"' in page
    assert "My Receipts" in page and "Upload New Receipt" in page and '<form method="post" action="/logout"' in page  # logging out changes state, so never a GET link


# --- who sees what ---------------------------------------------------------------------------


def test_a_manager_who_opens_the_upload_page_is_told_it_is_for_employees(act_as, client, manager):
    act_as(manager)

    page = client.get("/receipts/new")

    assert page.status_code == 200
    assert "Employees only" in page.text
    assert "Upload New Receipt" not in page.text


def test_someone_elses_receipt_looks_like_a_receipt_that_does_not_exist(act_as, client, session, employee, other_employee):
    theirs = make_receipt(session, other_employee)
    act_as(employee)

    for url in (f"/receipts/{theirs.id}", f"/fragments/receipts/{theirs.id}", f"/fragments/receipts/{theirs.id}/row",
                f"/fragments/receipts/{theirs.id}/ready", "/receipts/99999"):
        assert client.get(url).status_code == 404, url
    for url in (f"/receipts/{theirs.id}", f"/receipts/{theirs.id}/retry", f"/receipts/{theirs.id}/manual-entry", f"/receipts/{theirs.id}/reopen"):
        assert client.post(url, data=form(), follow_redirects=False).status_code == 404, url


def test_a_manager_cannot_open_an_employees_receipt_page(act_as, client, session, employee, manager):
    mine = make_receipt(session, employee)
    act_as(manager)

    assert client.get(f"/receipts/{mine.id}").status_code == 404


# --- the upload page ---------------------------------------------------------------------------


def test_the_upload_page_has_a_form_that_matches_the_endpoint(act_as, client, employee):
    act_as(employee)

    page = client.get("/receipts/new")

    assert page.status_code == 200  # "new" is not mistaken for a receipt id
    assert 'method="post" action="/receipts" enctype="multipart/form-data"' in page.text
    assert 'type="file" name="file"' in page.text
    assert "up to 10 MB" in page.text
    assert "disabled = true" in page.text  # the double-click guard
    assert 'aria-current="page"' in page.text


# --- the detail pane ---------------------------------------------------------------------------


def test_a_receipt_in_review_is_editable_with_one_blank_row_if_it_has_no_items(act_as, client, session, employee):
    receipt = make_receipt(session, employee, status=S.REVIEW, original_filename="manual.png")
    act_as(employee)

    page = client.get(f"/receipts/{receipt.id}").text

    assert "manual.png" in page
    assert f'src="/receipts/{receipt.id}/file"' in page
    assert "<fieldset class=\"fields\">" in page  # not disabled
    assert page.count('name="item_amount"') == 1  # always one row to start from
    assert 'name="action" value="save"' in page and 'name="action" value="submit"' in page
    assert "Submit this receipt for approval?" in page  # the pop-up text
    assert 'hx-get="/fragments/line-item-row"' in page and 'hx-target="#line-items-body"' in page


def test_the_form_shows_saved_values_and_the_category_cheat_sheet(act_as, client, session, employee):
    receipt = review_receipt(session, employee, description="client lunch")
    act_as(employee)

    page = client.get(f"/receipts/{receipt.id}").text

    for expected in ['name="merchant" value="Cafe"', 'name="purchase_date" value="2026-05-01"', 'name="currency" maxlength="3" size="4" value="USD"',
                     'name="total" inputmode="decimal" class="amount" value="15.00"', 'name="tax" inputmode="decimal" class="amount" value="1.00"',
                     "client lunch", 'name="item_amount" inputmode="decimal" size="9" value="14.00"', 'name="item_category" list="categories" value="Meals"']:
        assert expected in page
    assert '<aside class="cheatsheet"' in page and "<li>Lodging</li>" in page and "<li>Office supplies</li>" in page
    assert '<datalist id="categories">' in page


@pytest.mark.parametrize("status", [S.SUBMITTED, S.APPROVED, S.REJECTED])
def test_other_statuses_show_the_same_form_locked(act_as, client, session, employee, status):
    receipt = review_receipt(session, employee, status=status)
    act_as(employee)

    page = client.get(f"/receipts/{receipt.id}").text

    assert '<fieldset class="fields" disabled>' in page
    assert "Locked" not in page and "&#128274;" not in page  # the greyed-out fields are the only sign
    assert 'name="action"' not in page  # no Save or Submit
    assert "cheatsheet" not in page and "datalist" not in page
    assert "+ Add line item" not in page and "Remove" not in page
    assert 'value="Cafe"' in page  # the values are still shown


def test_a_receipt_being_extracted_shows_the_image_and_polls_for_the_result(act_as, client, session, employee):
    receipt = make_receipt(session, employee, status=S.PROCESSING)
    act_as(employee)

    page = client.get(f"/receipts/{receipt.id}?sort=total").text

    assert f'src="/receipts/{receipt.id}/file"' in page
    assert f'hx-get="/fragments/receipts/{receipt.id}/ready?sort=total" hx-trigger="every 2s" hx-target="#detail-pane" hx-swap="outerHTML"' in page
    assert "Extracting the receipt" in page
    assert "<form method=\"post\" action=\"/receipts/%d" % receipt.id not in page


def test_a_failed_receipt_shows_why_and_both_ways_forward_but_no_form(act_as, client, session, employee):
    receipt = make_receipt(session, employee, status=S.FAILED, failure_reason="The model did not answer.")
    act_as(employee)

    page = client.get(f"/receipts/{receipt.id}").text

    assert "Extraction failed." in page and "The model did not answer." in page
    assert f'action="/receipts/{receipt.id}/retry"' in page and f'action="/receipts/{receipt.id}/manual-entry"' in page
    assert 'class="receipt-form"' not in page


def test_a_rejected_receipt_shows_the_managers_comment_under_the_image_and_a_reopen_button(act_as, client, session, employee, manager):
    receipt = review_receipt(session, employee, status=S.REJECTED)
    session.add(Review(receipt_id=receipt.id, manager_id=manager.id, decision=Decision.REJECTED, comment="Missing the itemised bill"))
    session.commit()
    act_as(employee)

    page = client.get(f"/receipts/{receipt.id}").text

    assert "Rejected by your manager" in page and "Missing the itemised bill" in page
    assert page.index("Missing the itemised bill") > page.index('class="preview"')  # under the image
    assert f'action="/receipts/{receipt.id}/reopen"' in page


def test_the_page_with_a_receipt_selected_keeps_the_tables_choices_in_every_link(act_as, client, session, employee):
    receipt = review_receipt(session, employee)
    act_as(employee)

    page = client.get(f"/receipts/{receipt.id}?status=REVIEW&sort=total").text

    assert f'<form id="filters" class="filters" method="get" action="/receipts/{receipt.id}"' in page  # filtering keeps this receipt open
    assert f'action="/receipts/{receipt.id}?status=REVIEW&amp;sort=total" class="receipt-form"' in page
    assert '<a href="/?status=REVIEW&amp;sort=total" class="close-preview">Close Preview</a>' in page
    assert f"#row-{receipt.id} > td" in page and 'hx-swap-oob' not in page  # highlighted on a whole page


# --- fragments -----------------------------------------------------------------------------------


def test_the_pane_fragment_is_only_the_pane_plus_a_row_highlight_for_htmx_to_swap_in(act_as, client, session, employee):
    receipt = review_receipt(session, employee)
    act_as(employee)

    fragment = client.get(f"/fragments/receipts/{receipt.id}?status=REVIEW", headers={"HX-Request": "true"}).text

    assert fragment.startswith('<section id="detail-pane"')
    assert "<html" not in fragment and "<nav" not in fragment
    assert f'<style id="selected-style" hx-swap-oob="true">#row-{receipt.id} > td' in fragment


def test_the_ready_fragment_says_nothing_to_change_until_extraction_is_done(act_as, client, session, employee):
    receipt = make_receipt(session, employee, status=S.PROCESSING)
    act_as(employee)

    waiting = client.get(f"/fragments/receipts/{receipt.id}/ready")
    receipt.status = S.REVIEW
    session.commit()
    done = client.get(f"/fragments/receipts/{receipt.id}/ready")

    assert waiting.status_code == 204 and waiting.content == b""
    assert done.status_code == 200 and done.text.startswith('<section id="detail-pane"') and 'name="merchant"' in done.text
    assert "every 2s" not in done.text  # the polling ends with the swap


def test_the_row_fragment_polls_only_while_the_receipt_is_in_progress(act_as, client, session, employee):
    receipt = make_receipt(session, employee, status=S.PROCESSING)
    act_as(employee)

    waiting = client.get(f"/fragments/receipts/{receipt.id}/row?sort=total")
    receipt.status = S.REVIEW
    receipt.merchant = "Cafe"
    session.commit()
    done = client.get(f"/fragments/receipts/{receipt.id}/row?sort=total")

    assert waiting.text.lstrip().startswith("<tr") and 'hx-trigger="every 2s"' in waiting.text and "PROCESSING" in waiting.text
    assert done.text.lstrip().startswith("<tr") and "hx-trigger" not in done.text
    assert "REVIEW" in done.text and "Cafe" in done.text and "spinner" not in done.text


def test_a_blank_line_item_row_can_be_fetched(act_as, client, employee):
    act_as(employee)

    response = client.get("/fragments/line-item-row")

    assert response.status_code == 200
    assert response.text.lstrip().startswith("<tr") and response.text.count("<tr") == 1
    assert 'name="item_amount"' in response.text and 'name="item_category"' in response.text and "Remove" in response.text
    assert 'value=""' in response.text


@pytest.mark.parametrize("url", ["/fragments/receipts/1", "/fragments/receipts/1/row", "/fragments/receipts/1/ready", "/fragments/line-item-row"])
def test_a_logged_out_htmx_request_is_told_to_go_to_the_login_page(client, url):
    response = client.get(url, headers={"HX-Request": "true"})

    assert response.status_code == 401
    assert response.headers["hx-redirect"] == "/login"


def test_fragments_do_not_use_up_a_one_time_message(act_as, client, session, employee):
    receipt = make_receipt(session, employee, status=S.PROCESSING)
    act_as(employee)
    client.post(f"/receipts/{receipt.id}/reopen", headers=HTML, follow_redirects=False)  # fails: sets a message
    client.get(f"/fragments/receipts/{receipt.id}/row")
    client.get(f"/fragments/receipts/{receipt.id}/ready")

    page = client.get(f"/receipts/{receipt.id}").text

    assert "not possible for this receipt" in page
    assert "not possible for this receipt" not in client.get(f"/receipts/{receipt.id}").text  # shown once


# --- saving ------------------------------------------------------------------------------------


def test_save_stores_the_edits_and_goes_back_to_the_receipt_with_the_tables_choices(act_as, client, session, employee):
    receipt = make_receipt(session, employee, status=S.REVIEW)
    act_as(employee)

    response = client.post(
        f"/receipts/{receipt.id}?status=REVIEW&sort=total",
        data=form(
            merchant="  Blue Bottle  ", currency="eur", total="1,5", description="  lunch ",
            item_amount=["10.50", "", "4", ""], item_category=["MEALS", "", "  travel ", ""],
        ) | {"total": "15.00"},
        follow_redirects=False,
    )

    assert response.status_code == 303
    assert response.headers["location"] == f"/receipts/{receipt.id}?status=REVIEW&sort=total"
    saved = states(session, receipt)
    assert (saved.merchant, saved.currency, saved.purchase_date, saved.total_cents, saved.tax_cents, saved.description) == (
        "Blue Bottle", "EUR", date(2026, 5, 1), 1500, 100, "lunch",
    )
    items = [(item.amount_cents, item.category.name) for item in session.scalars(select(LineItem).where(LineItem.receipt_id == receipt.id).order_by(LineItem.id))]
    assert items == [(1050, "Meals"), (400, "Travel")]  # blank rows dropped, category names matched ignoring case
    assert saved.status == S.REVIEW  # saving never moves the status
    assert events(session, receipt) == []  # and writes no audit event (module 4)


def test_save_shows_a_message_once(act_as, client, session, employee):
    receipt = make_receipt(session, employee, status=S.REVIEW)
    act_as(employee)
    client.post(f"/receipts/{receipt.id}", data=form(), follow_redirects=False)

    first = client.get(f"/receipts/{receipt.id}").text
    second = client.get(f"/receipts/{receipt.id}").text

    assert '<div class="flash flash-success" role="status">Saved.</div>' in first
    assert "Saved." not in second


def test_incomplete_values_can_be_saved_because_required_fields_are_only_checked_at_submit(act_as, client, session, employee):
    receipt = make_receipt(session, employee, status=S.REVIEW, merchant="Old")
    act_as(employee)

    response = client.post(
        f"/receipts/{receipt.id}",
        data=form(merchant="", purchase_date="", currency="", total="", tax="", item_amount=[""], item_category=[""]),
        follow_redirects=False,
    )

    assert response.status_code == 303
    saved = states(session, receipt)
    assert (saved.merchant, saved.purchase_date, saved.currency, saved.total_cents, saved.tax_cents) == (None, None, None, None, None)
    assert session.scalars(select(LineItem).where(LineItem.receipt_id == receipt.id)).all() == []


def test_every_problem_is_shown_at_once_with_the_typed_values_and_nothing_is_saved(act_as, client, session, employee):
    receipt = review_receipt(session, employee)
    act_as(employee)

    response = client.post(
        f"/receipts/{receipt.id}",
        data=form(
            merchant="Changed", purchase_date="2026-02-31", currency="DOLLARS", total="$15", tax="1.234",
            item_amount=["abc", "", "5"], item_category=["meals", "Travel", "Snacks"],
        ),
        follow_redirects=False,
    )

    assert response.status_code == 422
    text = response.text
    for problem in [
        "Currency must be a three-letter code such as USD.",
        "Purchase date must be a valid date.",
        "Total: Enter an amount",
        "Tax: Enter an amount",
        "Line item 1: Enter an amount",
        "Line item 2: enter an amount, or clear the category to remove the row.",
        "Line item 3: &#39;Snacks&#39; is not in the category list.",
    ]:
        assert problem in text, problem
    assert 'value="Changed"' in text and 'value="DOLLARS"' in text and 'value="$15"' in text  # what was typed
    assert text.count('name="item_amount"') == 3  # every row, as typed
    saved = states(session, receipt)
    assert (saved.merchant, saved.currency, saved.total_cents) == ("Cafe", "USD", 1500)  # unchanged


def test_a_receipt_that_is_no_longer_in_review_cannot_be_saved(act_as, client, session, employee):
    receipt = review_receipt(session, employee, status=S.SUBMITTED)
    act_as(employee)

    browser = client.post(f"/receipts/{receipt.id}", data=form(merchant="Sneaky"), headers=HTML, follow_redirects=False)
    script = client.post(f"/receipts/{receipt.id}", data=form(merchant="Sneaky"))

    assert browser.status_code == 303 and browser.headers["location"] == f"/receipts/{receipt.id}"
    assert script.status_code == 409
    assert states(session, receipt).merchant == "Cafe"
    assert "not possible for this receipt" in client.get(f"/receipts/{receipt.id}").text


def test_an_unknown_button_is_refused(act_as, client, session, employee):
    receipt = review_receipt(session, employee)
    act_as(employee)

    assert client.post(f"/receipts/{receipt.id}", data=form(action="delete")).status_code == 400


# --- submitting --------------------------------------------------------------------------------


def test_submit_saves_the_edits_then_submits(act_as, client, session, employee):
    receipt = review_receipt(session, employee)
    act_as(employee)

    response = client.post(f"/receipts/{receipt.id}", data=form(merchant="Edited Cafe", action="submit"), follow_redirects=False)

    assert response.status_code == 303
    saved = states(session, receipt)
    assert (saved.status, saved.merchant) == (S.SUBMITTED, "Edited Cafe")
    assert events(session, receipt) == ["RECEIPT_SUBMITTED"]
    assert "Receipt submitted for approval." in client.get(f"/receipts/{receipt.id}").text


def test_a_refused_submit_lists_every_problem_and_keeps_the_edits(act_as, client, session, employee):
    receipt = review_receipt(session, employee)
    act_as(employee)

    response = client.post(
        f"/receipts/{receipt.id}",
        data=form(merchant="", total="0", tax="", item_amount=["5"], item_category=[""], action="submit"),
        follow_redirects=False,
    )

    assert response.status_code == 422
    for problem in ["Merchant is required.", "Total must be greater than zero.", "Line item 1: choose a category."]:
        assert problem in response.text
    saved = states(session, receipt)
    assert saved.status == S.REVIEW
    assert saved.total_cents == 0 and saved.merchant is None  # the edits were saved before the refusal
    assert events(session, receipt) == []


def test_a_mismatch_is_shown_before_submitting_and_submit_anyway_goes_through(act_as, client, session, employee):
    receipt = review_receipt(session, employee)
    act_as(employee)
    mismatched = form(total="20.00", action="submit")  # items 14.00 + tax 1.00 = 15.00, not 20.00

    first = client.post(f"/receipts/{receipt.id}", data=mismatched, follow_redirects=False)
    page = client.get(f"/receipts/{receipt.id}").text

    assert first.status_code == 303
    assert states(session, receipt).status == S.REVIEW  # not submitted yet
    assert "Line items plus tax do not match the total" in page  # the one-time message
    assert "Line items plus tax come to 15.00 USD, but the total is 20.00 (difference 5.00)." in " ".join(page.split())
    assert "will see this" not in page and "can see this" not in page  # no reminder that the manager will see it
    assert page.count('class="amount invalid"') == 2 and 'class="invalid"' in page  # total, tax and the amounts are marked
    assert 'name="action" value="submit_anyway"' in page and 'value="submit"' not in page
    assert "totals do not match. Submit this receipt anyway?" in page

    second = client.post(f"/receipts/{receipt.id}", data=mismatched | {"action": "submit_anyway"}, follow_redirects=False)

    assert second.status_code == 303
    assert states(session, receipt).status == S.SUBMITTED
    submitted = session.scalars(select(AuditEvent).where(AuditEvent.receipt_id == receipt.id)).one()
    assert submitted.detail["totals_mismatch"] == {"line_items_plus_tax_cents": 1500, "total_cents": 2000, "difference_cents": 500}
    locked = client.get(f"/receipts/{receipt.id}").text
    assert "do not match" in locked and "can see this" not in locked


def test_a_receipt_whose_totals_agree_has_no_warning_and_a_plain_submit_button(act_as, client, session, employee):
    receipt = review_receipt(session, employee)
    act_as(employee)

    page = client.get(f"/receipts/{receipt.id}").text

    assert "do not match" not in page and 'class="amount invalid"' not in page
    assert 'name="action" value="submit"' in page and "submit_anyway" not in page


def test_submit_anyway_still_refuses_an_incomplete_receipt(act_as, client, session, employee):
    receipt = review_receipt(session, employee)
    act_as(employee)

    response = client.post(f"/receipts/{receipt.id}", data=form(total="20.00", merchant="", action="submit_anyway"), follow_redirects=False)

    assert response.status_code == 422 and "Merchant is required." in response.text
    assert states(session, receipt).status == S.REVIEW


# --- retry, manual entry, reopen -------------------------------------------------------------------


def test_retry_restarts_extraction_and_the_receipt_reaches_review(act_as, client, session, employee, upload_dir):
    put_file(upload_dir)
    receipt = make_receipt(session, employee, status=S.FAILED, generated_filename="lunch.png", failure_reason="It broke.")
    act_as(employee)

    response = client.post(f"/receipts/{receipt.id}/retry?sort=total", follow_redirects=False)

    assert response.status_code == 303 and response.headers["location"] == f"/receipts/{receipt.id}?sort=total"
    saved = states(session, receipt)
    assert saved.status == S.REVIEW and saved.failure_reason is None  # the background task ran against the test database
    assert events(session, receipt) == ["EXTRACTION_STARTED", "EXTRACTION_SUCCEEDED"]  # the retry, then the result


def test_a_retry_that_fails_again_leaves_the_receipt_failed_with_a_reason(act_as, client, session, employee, upload_dir, monkeypatch):
    put_file(upload_dir)
    monkeypatch.setattr(settings, "mock_fail", True)
    receipt = make_receipt(session, employee, status=S.FAILED, generated_filename="lunch.png")
    act_as(employee)

    client.post(f"/receipts/{receipt.id}/retry", follow_redirects=False)

    saved = states(session, receipt)
    assert saved.status == S.FAILED and saved.failure_reason


def test_manual_entry_opens_the_form_with_no_items_but_one_row_to_fill(act_as, client, session, employee):
    receipt = make_receipt(session, employee, status=S.FAILED, failure_reason="Unreadable.")
    act_as(employee)

    response = client.post(f"/receipts/{receipt.id}/manual-entry", follow_redirects=False)

    assert response.status_code == 303
    assert states(session, receipt).status == S.REVIEW
    assert events(session, receipt) == ["MANUAL_ENTRY_CHOSEN"]
    page = client.get(f"/receipts/{receipt.id}").text
    assert page.count('name="item_amount"') == 1 and "Unreadable." not in page.split('class="preview"')[0]


def test_reopening_a_rejected_receipt_keeps_the_comment_in_view(act_as, client, session, employee, manager):
    receipt = review_receipt(session, employee, status=S.REJECTED)
    session.add(Review(receipt_id=receipt.id, manager_id=manager.id, decision=Decision.REJECTED, comment="Wrong total"))
    session.commit()
    act_as(employee)

    response = client.post(f"/receipts/{receipt.id}/reopen", follow_redirects=False)

    assert response.status_code == 303
    assert states(session, receipt).status == S.REVIEW
    page = client.get(f"/receipts/{receipt.id}").text
    assert "Earlier rejection by your manager" in page and "Wrong total" in page and 'name="action" value="save"' in page


@pytest.mark.parametrize("move", ["retry", "manual-entry", "reopen"])
def test_a_move_from_the_wrong_status_goes_back_with_a_message_in_a_browser_and_409_for_scripts(act_as, client, session, employee, move):
    receipt = review_receipt(session, employee)  # in REVIEW: none of these three moves starts there
    act_as(employee)

    browser = client.post(f"/receipts/{receipt.id}/{move}", headers=HTML, follow_redirects=False)
    script = client.post(f"/receipts/{receipt.id}/{move}")

    assert browser.status_code == 303 and browser.headers["location"] == f"/receipts/{receipt.id}"
    assert script.status_code == 409
    assert states(session, receipt).status == S.REVIEW


# --- how errors look ---------------------------------------------------------------------------


def test_a_browser_gets_an_error_page_and_a_script_gets_json(act_as, client, employee):
    act_as(employee)

    page = client.get("/receipts/99999", headers=HTML)
    api = client.get("/receipts/99999")

    assert page.status_code == api.status_code == 404
    assert "text/html" in page.headers["content-type"] and "Receipt not found." in page.text and 'href="/"' in page.text
    assert api.json() == {"detail": "Receipt not found."}


def test_a_malformed_address_is_a_page_for_a_browser_too(act_as, client, employee):
    act_as(employee)

    page = client.get("/receipts/not-a-number", headers=HTML)

    assert page.status_code == 422 and "text/html" in page.headers["content-type"]
    assert client.get("/receipts/not-a-number").json()["detail"][0]["type"] == "int_parsing"


def test_a_page_that_does_not_exist_is_a_page_for_a_browser(client):
    page = client.get("/no-such-page", headers=HTML)

    assert page.status_code == 404 and "<h2>404</h2>" in page.text


def test_a_logged_out_browser_is_still_sent_to_the_login_page(client):
    response = client.get("/receipts/1", headers=HTML, follow_redirects=False)

    assert response.status_code == 303 and response.headers["location"] == "/login"


def test_a_blank_tax_counts_as_zero_in_the_totals_check(act_as, client, session, employee):
    receipt = review_receipt(session, employee, tax_cents=None, total_cents=1400)  # items 14.00, no tax, total 14.00
    act_as(employee)

    response = client.post(f"/receipts/{receipt.id}", data=form(total="14.00", tax="", action="submit"), follow_redirects=False)

    assert response.status_code == 303
    assert states(session, receipt).status == S.SUBMITTED  # no mismatch step in between


def test_the_mismatch_is_shown_for_what_was_typed_even_when_another_field_is_wrong(act_as, client, session, employee):
    receipt = review_receipt(session, employee)  # saved: items 14.00 + tax 1.00 = total 15.00, no mismatch
    act_as(employee)

    response = client.post(
        f"/receipts/{receipt.id}", data=form(currency="DOLLARS", total="20.00", tax="", action="submit"), follow_redirects=False
    )

    assert response.status_code == 422
    text = " ".join(response.text.split())
    assert "Currency must be a three-letter code" in text  # the other problem
    assert "Line items plus tax come to 14.00 USD, but the total is 20.00 (difference 6.00)." in text  # blank tax counted as 0
    assert 'class="amount invalid"' in text
    assert states(session, receipt).total_cents == 1500  # nothing was saved


def test_no_mismatch_is_claimed_when_an_amount_could_not_be_read(act_as, client, session, employee):
    receipt = review_receipt(session, employee)
    act_as(employee)

    response = client.post(f"/receipts/{receipt.id}", data=form(total="20.00", tax="1.234"), follow_redirects=False)

    assert response.status_code == 422 and "Tax: " in response.text
    assert "do not match" not in response.text  # a comparison that uses a guess would mislead


def test_a_stale_saved_mismatch_is_not_shown_beside_typed_values_that_agree(act_as, client, session, employee):
    receipt = review_receipt(session, employee, total_cents=2000)  # saved: does NOT match
    act_as(employee)

    response = client.post(f"/receipts/{receipt.id}", data=form(currency="DOLLARS"), follow_redirects=False)  # typed: 15.00, matches

    assert response.status_code == 422 and "do not match" not in response.text


def test_the_page_loads_its_script_and_each_row_has_the_link_a_row_click_presses(act_as, client, session, employee):
    receipt = make_receipt(session, employee, status=S.FAILED)  # a row whose action buttons are not links
    act_as(employee)

    page = client.get("/").text
    script = client.get("/static/app.js")

    assert re.search(r'<script src="[^"]*/static/app.js" defer></script>', page)
    assert re.search(rf'<a class="row-open" href="/receipts/{receipt.id}"[^>]*hx-get="/fragments/receipts/{receipt.id}"', page)
    assert script.status_code == 200
    for hook in ["tr[id^='row-']", "a.row-open", "a.close-preview", "input[name='item_category']", "#categories option"]:
        assert hook in script.text, hook


def test_the_filters_sit_above_the_table_in_column_order_and_status_is_a_dropdown(act_as, client, employee):
    act_as(employee)

    page = client.get("/?status=FAILED&status=REVIEW").text

    form_html = page[page.index('<form id="filters"'):page.index("</form>", page.index('<form id="filters"'))]
    assert page.index('<form id="filters"') < page.index('<table class="receipts">')  # above the table, not inside its header
    order = [form_html.index(name) for name in ("uploaded_from", "merchant", "purchase_from", "total_min", "status-filter", "Apply")]
    assert order == sorted(order)
    assert '<details class="status-filter">' in form_html and "2 selected" in form_html
    assert '<button type="submit" class="primary">Apply</button>' in form_html
    assert '<a class="btn" href="/">Clear</a>' in form_html
    assert 'class="filter-row"' not in page


def test_the_remove_button_is_skipped_by_the_tab_key(act_as, client, employee):
    act_as(employee)

    assert 'class="linklike" tabindex="-1"' in client.get("/fragments/line-item-row").text


def test_the_sidebar_shows_who_is_logged_in_between_the_title_and_the_links_and_has_a_theme_button(act_as, client, employee):
    act_as(employee)

    page = client.get("/").text

    assert page.index("Receipt Approval</div>") < page.index('<div class="who">') < page.index(">My Receipts<")
    assert page.index('data-theme-toggle') < page.index('class="meta"')  # the button sits above the extractor line
    assert page.index('action="/logout"') < page.index("data-theme-toggle")


def test_the_saved_theme_is_applied_before_the_page_is_drawn_on_every_page(client, act_as, employee):
    login = client.get("/login").text
    act_as(employee)
    app_page = client.get("/").text

    for page in (login, app_page):
        script = page.index('localStorage.getItem("theme")')
        assert script < page.index('rel="stylesheet"')  # set before the stylesheet applies, so there is no flash
    assert "data-theme-toggle" not in login  # the button lives in the sidebar


def test_the_stylesheet_has_both_themes_and_the_script_remembers_the_choice(client):
    css = client.get("/static/style.css").text
    script = client.get("/static/app.js").text

    assert ':root[data-theme="light"]' in css and ':root[data-theme="dark"]' in css
    assert "localStorage.setItem(\"theme\"" in script and "[data-theme-toggle]" in script


# --- module 8 follow-ups: where Reopen sits, and how wide the form column is --------------------------------


def test_reopen_sits_under_the_line_items_in_a_button_row_and_above_the_messages(act_as, client, session, employee, manager):
    receipt = review_receipt(session, employee, status=S.REJECTED)
    session.add(Review(receipt_id=receipt.id, manager_id=manager.id, decision=Decision.REJECTED, comment="Wrong total"))
    session.commit()
    act_as(employee)

    page = client.get(f"/receipts/{receipt.id}").text

    reopen = page.index(f'action="/receipts/{receipt.id}/reopen"')
    assert page.index('<table class="line-items">') < page.index("</fieldset>") < reopen < page.index("Wrong total")
    assert page.index('class="receipt-form"') < reopen  # not above the form any more
    assert '<div class="buttons"><button type="submit" class="primary">Reopen for editing</button></div>' in page[reopen:]
    assert page.count("Reopen for editing") == 1 and page.count('action="/receipts/%d/reopen"' % receipt.id) == 1


@pytest.mark.parametrize("status", [S.REVIEW, S.SUBMITTED, S.APPROVED, S.FAILED, S.PROCESSING])
def test_only_a_rejected_receipt_offers_reopen(act_as, client, session, employee, status):
    receipt = review_receipt(session, employee, status=status)
    act_as(employee)

    assert "/reopen" not in client.get(f"/receipts/{receipt.id}").text


def test_the_form_column_is_narrower_than_the_preview_in_both_views(client):
    css = client.get("/static/style.css").text

    assert ".detail { display: grid; grid-template-columns: minmax(14rem, 1fr) minmax(12.4rem, 0.53fr);" in css
    # the line-item boxes shrink with the column instead of running out of it
    assert 'table.line-items input[name="item_category"] { width: 100%;' in css and "table.line-items { width: 100%; }" in css


# --- the extractor choice and the live-extractor notes on the upload page (module 9) -------------------


def test_the_upload_page_offers_only_mock_without_a_key(act_as, client, employee, monkeypatch):
    monkeypatch.setattr(settings, "gemini_api_key", "")
    act_as(employee)

    page = client.get("/receipts/new").text

    assert 'name="extractor"' in page
    assert '<option value="mock" selected>' in page
    assert 'value="gemini"' not in page


def test_the_upload_page_offers_live_when_a_key_is_set_and_hides_the_google_note_for_mock(act_as, client, employee, monkeypatch):
    monkeypatch.setattr(settings, "gemini_api_key", "k")
    monkeypatch.setattr(settings, "extractor", "mock")
    act_as(employee)

    page = " ".join(client.get("/receipts/new").text.split())  # the note wraps across lines in the template

    assert '<option value="gemini">' in page and '<option value="mock" selected>' in page
    assert 'id="live-note" hidden' in page  # hidden until Live is picked (a one-line script shows it)
    assert "document.getElementById('live-note').hidden = this.value !== 'gemini'" in page  # the show/hide wiring
    assert "sends the receipt image to Google" in page
    assert "Very long or faded receipts may be read incompletely" in page


def test_the_google_note_is_shown_when_live_is_the_default(act_as, client, employee, monkeypatch):
    monkeypatch.setattr(settings, "gemini_api_key", "k")
    monkeypatch.setattr(settings, "extractor", "gemini")
    act_as(employee)

    page = client.get("/receipts/new").text

    assert '<option value="gemini" selected>' in page
    assert 'id="live-note" hidden' not in page


def test_the_picker_names_the_gemini_model_and_the_sidebar_no_longer_shows_the_extractor(act_as, client, employee, monkeypatch):
    monkeypatch.setattr(settings, "gemini_api_key", "k")
    monkeypatch.setattr(settings, "gemini_model", "some-model-name")
    act_as(employee)

    upload_page = client.get("/receipts/new").text
    table_page = client.get("/").text

    assert ">Gemini (some-model-name)</option>" in upload_page
    assert "Extractor:" not in upload_page and "Extractor:" not in table_page
    assert 'href="/health"' in table_page  # the health link stays
