"""The reader-confidence eyes and the undo button (module 10): which score gets which colour, which values count as
edited, how line items are followed when rows are removed, what typed-in receipts show, and where it all appears."""

import re
from datetime import date

import pytest

from app.models import Receipt, ReceiptStatus as S
from app.services.confidence import field_marks, level
from tests.helpers import make_receipt
from tests.test_employee_pages import form, review_receipt

NAMES = ["Meals", "Travel"]
READ = {
    "merchant": "Cafe", "purchase_date": "2026-05-01", "currency": "USD", "total_cents": 1500, "tax_cents": 100,
    "line_items": [{"amount_cents": 1400, "category": "Meals"}],
}
SCORES = {
    "merchant": 0.9, "purchase_date": 0.5, "currency": 0.3, "total": 0.8, "tax": 0.0,
    "line_items": [{"amount": 0.9, "category": 0.8}],
}


def shown(**overrides):
    values = {"merchant": "Cafe", "purchase_date": "2026-05-01", "currency": "USD", "total": "15.00", "tax": "1.00",
              "rows": [("14.00", "Meals")]}
    values.update(overrides)
    return values


def raw_marks(values=None, **receipt):
    fields = dict(status=S.REVIEW, extracted_data=READ, confidence=SCORES)
    fields.update(receipt)
    return field_marks(Receipt(**fields), values or shown(), NAMES)


def seen(mark):
    """What an editable form shows for one field: an eye colour, "undo", or None for nothing."""
    if mark is None:
        return None
    if mark.edited:
        return "undo" if mark.undo else None
    return mark.eye


def marks(values=None, **receipt):
    found = raw_marks(values, **receipt)
    if found is None:
        return None
    result = {name: seen(mark) for name, mark in found.items() if name != "rows"}
    result["rows"] = [{name: seen(mark) for name, mark in row.items()} for row in found["rows"]]
    return result


@pytest.mark.parametrize(
    "score, colour",
    [(1.0, "green"), (0.8, "green"), (0.79, "yellow"), (0.5, "yellow"), (0.49, "orange"), (0.01, "orange"),
     (0.0, "red"), (None, None), ("high", None), (True, None)],
)
def test_score_to_colour(score, colour):
    assert level(score) == colour


def test_unedited_fields_are_coloured_by_their_score():
    assert marks() == {
        "merchant": "green", "purchase_date": "yellow", "currency": "orange", "total": "green", "tax": "red",
        "rows": [{"amount": "green", "category": "green"}],
    }


def test_an_edited_value_trades_its_eye_for_undo():
    result = marks(shown(merchant="Bar", purchase_date="2026-05-02", currency="EUR", total="16", tax="2",
                         rows=[("13", "Travel")]))
    assert result == {"merchant": "undo", "purchase_date": "undo", "currency": "undo", "total": "undo", "tax": "undo",
                      "rows": [{"amount": "undo", "category": "undo"}]}


def test_undo_goes_back_to_the_value_the_reader_returned():
    found = raw_marks(shown(merchant="Bar", total="16", rows=[("13", "Travel")]))
    assert (found["merchant"].read, found["total"].read, found["total"].kind) == ("Cafe", "15.00", "money")
    assert (found["rows"][0]["amount"].read, found["rows"][0]["category"].read) == ("14.00", "Meals")


def test_writing_the_same_value_another_way_is_not_an_edit():
    result = marks(shown(merchant=" cafe ", currency="usd", total="15", rows=[("14", "meals")]))
    assert (result["merchant"], result["currency"], result["total"]) == ("green", "orange", "green")
    assert result["rows"] == [{"amount": "green", "category": "green"}]


@pytest.mark.parametrize("read_tax", [None, 100])
def test_text_that_is_not_an_amount_counts_as_edited(read_tax):
    result = marks(shown(total="abc", tax="x"), extracted_data=dict(READ, tax_cents=read_tax))
    assert (result["total"], result["tax"]) == ("undo", "undo")


def test_a_field_the_person_cleared_offers_undo_and_is_not_red():
    result = marks(shown(merchant="", total="", rows=[("14.00", "")]))
    assert (result["merchant"], result["total"], result["rows"][0]["category"]) == ("undo", "undo", "undo")


def test_a_field_the_reader_left_blank_is_red():
    read = dict(READ, merchant=None)
    assert marks(shown(merchant=""), extracted_data=read)["merchant"] == "red"
    assert marks(shown(merchant="Typed"), extracted_data=read)["merchant"] == "undo"


@pytest.mark.parametrize("read_tax, expected", [(None, None), (100, "undo")])
def test_a_blank_tax_never_gets_an_eye(read_tax, expected):
    assert marks(shown(tax=""), extracted_data=dict(READ, tax_cents=read_tax))["tax"] == expected


def test_a_category_the_company_does_not_have_was_left_blank_so_it_is_red():
    read = dict(READ, line_items=[{"amount_cents": 1400, "category": "Snacks"}])
    assert marks(shown(rows=[("14.00", "")]), extracted_data=read)["rows"][0]["category"] == "red"


def test_an_added_row_has_no_colour():
    assert marks(shown(rows=[("14.00", "Meals"), ("", "")]))["rows"][1] == {"amount": None, "category": None}


def test_the_blank_row_when_no_items_were_read_is_red():
    read = dict(READ, line_items=[])
    assert marks(shown(rows=[("", "")]), extracted_data=read)["rows"] == [{"amount": "red", "category": "red"}]


@pytest.mark.parametrize("status", [S.UPLOADED, S.PROCESSING, S.FAILED, S.APPROVED, S.REJECTED])
def test_no_colours_in_other_statuses(status):
    assert marks(status=status) is None
    assert marks(status=status, extracted_data=None) is None


BLANK = shown(merchant="", purchase_date="", currency="", total="", tax="", rows=[("", "")])


def typed(values):
    return marks(values, extracted_data=None, confidence=None)


def test_typed_in_details_start_red_everywhere_except_tax():
    assert typed(BLANK) == {"merchant": "red", "purchase_date": "red", "currency": "red", "total": "red", "tax": None,
                            "rows": [{"amount": "red", "category": "red"}]}


def test_a_filled_typed_field_shows_nothing_and_there_is_no_reading_to_undo_to():
    assert typed(shown(rows=[("14.00", ""), ("", "")])) == {
        "merchant": None, "purchase_date": None, "currency": None, "total": None, "tax": None,
        "rows": [{"amount": None, "category": "red"}, {"amount": None, "category": None}],
    }


# --- the pages ------------------------------------------------------------------------------


def scored(session, owner, **overrides):
    return review_receipt(session, owner, extracted_data=READ, confidence=SCORES, **overrides)


def field(page, label):
    """The input with whatever icon is visible beside it (hidden ones are cut out)."""
    found = re.search(rf'<label>{label} <span class="field">.*?</label>', page, re.S).group(0)
    return re.sub(r'<(span|button)\b[^>]*class="(?:eye|undo)\b[^>]* hidden>.*?</\1>', "", found, flags=re.S)


@pytest.mark.parametrize("status", [S.REVIEW, S.SUBMITTED])
def test_the_employee_and_the_manager_see_the_eyes(act_as, client, session, employee, manager, status):
    receipt = scored(session, employee, status=status)
    act_as(employee)
    page = client.get(f"/receipts/{receipt.id}").text
    assert "eye-green" in field(page, "Merchant") and "eye-yellow" in field(page, "Purchase date")
    if status == S.SUBMITTED:
        act_as(manager)
        page = client.get(f"/manager/receipts/{receipt.id}").text
        assert "eye-green" in field(page, "Merchant") and "eye-orange" in field(page, "Currency")


@pytest.mark.parametrize("status", [S.APPROVED, S.REJECTED])
def test_decided_receipts_show_no_eyes(act_as, client, session, employee, manager, status):
    receipt = scored(session, employee, status=status)
    for user, url in ((employee, f"/receipts/{receipt.id}"), (manager, f"/manager/receipts/{receipt.id}")):
        act_as(user)
        assert 'class="eye' not in client.get(url).text


def test_saving_an_edit_swaps_that_fields_eye_for_undo(act_as, client, session, employee):
    receipt = scored(session, employee)
    act_as(employee)
    page = client.get(f"/receipts/{receipt.id}").text
    assert 'class="undo"' not in field(page, "Merchant")
    client.post(f"/receipts/{receipt.id}", data=form(merchant="Bar"))
    page = client.get(f"/receipts/{receipt.id}").text
    assert "eye-" not in field(page, "Merchant")
    assert 'class="undo"' in field(page, "Merchant") and 'data-read="Cafe"' in field(page, "Merchant")
    assert "eye-yellow" in field(page, "Purchase date") and 'class="undo"' not in field(page, "Purchase date")
    assert 'value="Bar"' in field(page, "Merchant")


def test_a_locked_receipt_offers_no_undo(act_as, client, session, employee, manager):
    receipt = scored(session, employee, status=S.SUBMITTED, merchant="Bar")
    for user, url in ((employee, f"/receipts/{receipt.id}"), (manager, f"/manager/receipts/{receipt.id}")):
        act_as(user)
        page = client.get(url).text
        assert 'class="undo"' not in page
        assert "eye-" not in field(page, "Merchant") and "eye-yellow" in field(page, "Purchase date")


def test_choosing_to_enter_details_by_hand_shows_red_eyes(act_as, client, session, employee):
    receipt = make_receipt(session, employee, status=S.FAILED, failure_reason="Nothing readable.")
    act_as(employee)
    client.post(f"/receipts/{receipt.id}/manual-entry")
    page = client.get(f"/receipts/{receipt.id}").text
    for label in ("Merchant", "Purchase date", "Currency", "Total"):
        assert "eye-red" in field(page, label)
    assert "eye-" not in field(page, "Tax")
    assert page.count('class="eye eye-red"') == 6  # four fields and the blank line item's two
    assert 'class="undo"' not in page

    client.post(f"/receipts/{receipt.id}", data=form())
    page = client.get(f"/receipts/{receipt.id}").text
    assert "eye-" not in field(page, "Merchant") and 'class="undo"' not in page


def test_a_row_added_with_the_button_has_no_icon(act_as, client, employee):
    act_as(employee)
    row = client.get("/fragments/line-item-row").text
    assert "item_amount" in row and 'class="eye' not in row and 'class="undo"' not in row


# --- line items when rows are removed ----------------------------------------------------

THREE = dict(READ, line_items=[
    {"amount_cents": 100, "category": "Meals"},
    {"amount_cents": 200, "category": "Travel"},
    {"amount_cents": 300, "category": "Meals"},
])
THREE_SCORES = dict(SCORES, line_items=[
    {"amount": 0.9, "category": 0.9},
    {"amount": 0.5, "category": 0.5},
    {"amount": 0.3, "category": 0.3},
])
ONE, TWO, LAST = ("1.00", "Meals"), ("2.00", "Travel"), ("3.00", "Meals")


def row_colours(rows):
    found = marks(shown(rows=rows), extracted_data=THREE, confidence=THREE_SCORES)["rows"]
    return [(row["amount"], row["category"]) for row in found]


G, Y, O, NONE = ("green", "green"), ("yellow", "yellow"), ("orange", "orange"), (None, None)
U = "undo"


@pytest.mark.parametrize(
    "rows, colours",
    [
        ([ONE, TWO, LAST], [G, Y, O]),
        ([TWO, LAST], [Y, O]),  # first removed
        ([ONE, LAST], [G, O]),  # middle removed
        ([ONE, TWO], [G, Y]),  # last removed
        ([LAST], [O]),
        ([TWO, LAST, ("9.00", "Meals")], [Y, O, NONE]),  # removed, then one added
        ([ONE, ("2.50", "Travel"), LAST], [G, (U, "yellow"), O]),  # an edited amount keeps its category
        ([("1.50", "Meals"), ("2.50", "Travel"), ("3.50", "Meals")], [(U, "green"), (U, "yellow"), (U, "orange")]),
        ([ONE, ("2.50", "Travel"), LAST, ("", "")], [G, (U, "yellow"), O, NONE]),
        ([ONE, ("3.50", "Meals")], [G, NONE]),  # one removed and one edited: unclear, so nothing
        ([ONE, ("3.50", "Travel")], [G, NONE]),  # not even for a category that matches the removed row
        ([ONE, TWO, ("3.50", "Meals"), ("", "")], [G, Y, (U, "orange"), NONE]),  # a blank row does not count
    ],
)
def test_line_items_keep_their_own_colours(rows, colours):
    assert row_colours(rows) == colours


def test_identical_amounts_are_told_apart_by_category():
    read = dict(READ, line_items=[{"amount_cents": 100, "category": "Meals"}, {"amount_cents": 100, "category": "Travel"}])
    scores = dict(SCORES, line_items=[{"amount": 0.9, "category": 0.9}, {"amount": 0.3, "category": 0.3}])
    found = marks(shown(rows=[("1.00", "Travel")]), extracted_data=read, confidence=scores)["rows"]
    assert found == [{"amount": "orange", "category": "orange"}]
