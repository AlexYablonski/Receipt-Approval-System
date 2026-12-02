"""Tests for services/receipt_list.py: reading the URL's filter/sort/page choices, and the query itself.
Run directly against a temporary database (no web app)."""

from datetime import date, datetime

import pytest
from starlette.datastructures import QueryParams

from app.models import ReceiptStatus as S
from app.services.receipt_list import PAGE_SIZE, parse_filters, query_receipts
from tests.helpers import make_receipt, make_user


@pytest.fixture
def owner(session):
    return make_user(session, email="owner@example.com")


def params(text: str = ""):
    return parse_filters(QueryParams(text))


def merchants(db, owner, text=""):
    return [r.merchant for r in query_receipts(db, owner.id, params(text)).rows]


# --- reading the URL -----------------------------------------------------------------


def test_a_plain_url_means_newest_first_page_one_no_filters():
    f = params()
    assert (f.sort, f.direction, f.page, f.statuses, f.merchant, f.text, f.problems) == (
        "uploaded", "desc", 1, [], "", {}, [],
    )


def test_status_can_be_chosen_more_than_once_and_unknown_ones_are_ignored():
    f = params("status=FAILED&status=REVIEW&status=BANANA&status=REVIEW")
    assert f.statuses == [S.FAILED, S.REVIEW]


@pytest.mark.parametrize("text", ["sort=banana", "sort=id; DROP TABLE receipts", "sort="])
def test_a_sort_that_is_not_in_the_fixed_list_falls_back_to_the_default(text):
    assert params(text).sort == "uploaded"


@pytest.mark.parametrize("text, page", [("page=3", 3), ("page=0", 1), ("page=-4", 1), ("page=abc", 1), ("", 1)])
def test_page_numbers(text, page):
    assert params(text).page == page


@pytest.mark.parametrize(
    "text",
    ["uploaded_from=yesterday", "purchase_to=2024-13-45", "uploaded_to=2024-1-5", "total_min=abc", "total_max=$5"],
)
def test_a_choice_that_cannot_be_read_is_dropped_and_reported_and_the_rest_still_applies(text):
    f = params(text + "&merchant=cafe")

    assert f.text == {}
    assert len(f.problems) == 1 and "ignored" in f.problems[0]
    assert f.merchant == "cafe"


def test_the_query_string_keeps_choices_and_leaves_out_defaults():
    f = params("status=REVIEW&status=FAILED&merchant=cafe&total_min=5&sort=total&dir=asc&page=2")

    assert f.query() == "status=REVIEW&status=FAILED&merchant=cafe&total_min=5&sort=total&dir=asc&page=2"
    assert f.query(page=None, sort="merchant") == "status=REVIEW&status=FAILED&merchant=cafe&total_min=5&sort=merchant&dir=asc"
    assert params().query() == ""
    assert params("page=1&sort=uploaded&dir=desc").query() == ""
    assert params("merchant=a b&").query() == "merchant=a+b"


# --- the query -----------------------------------------------------------------------


def test_only_the_owners_receipts_are_listed(session, owner):
    other = make_user(session, email="other@example.com")
    make_receipt(session, owner, merchant="Mine")
    make_receipt(session, other, merchant="Theirs")

    assert merchants(session, owner) == ["Mine"]


def test_newest_upload_comes_first_by_default(session, owner):
    make_receipt(session, owner, merchant="old", created_at=datetime(2026, 1, 1))
    make_receipt(session, owner, merchant="new", created_at=datetime(2026, 3, 1))
    make_receipt(session, owner, merchant="middle", created_at=datetime(2026, 2, 1))

    assert merchants(session, owner) == ["new", "middle", "old"]
    assert merchants(session, owner, "dir=asc") == ["old", "middle", "new"]


@pytest.mark.parametrize("direction", ["asc", "desc"])
def test_receipts_with_no_value_yet_come_first_in_either_direction(session, owner, direction):
    make_receipt(session, owner, merchant="b", total_cents=200)
    make_receipt(session, owner, merchant="still processing", total_cents=None, status=S.PROCESSING)
    make_receipt(session, owner, merchant="a", total_cents=100)

    rows = query_receipts(session, owner.id, params(f"sort=total&dir={direction}")).rows

    assert rows[0].merchant == "still processing"
    totals = [r.total_cents for r in rows[1:]]
    assert totals == sorted(totals, reverse=direction == "desc")


@pytest.mark.parametrize(
    "sort, field",
    [("merchant", "merchant"), ("purchase_date", "purchase_date"), ("total", "total_cents"), ("currency", "currency"),
     ("tax", "tax_cents"), ("description", "description"), ("status", "status")],
)
def test_every_column_can_be_sorted_both_ways(session, owner, sort, field):
    values = {
        "merchant": ["b", "c", "a"], "purchase_date": [date(2026, 2, 1), date(2026, 3, 1), date(2026, 1, 1)],
        "total_cents": [20, 30, 10], "currency": ["EUR", "USD", "CAD"], "tax_cents": [2, 3, 1],
        "description": ["y", "z", "x"], "status": [S.REVIEW, S.SUBMITTED, S.APPROVED],
    }[field]
    for value in values:
        make_receipt(session, owner, **{field: value})

    ascending = [getattr(r, field) for r in query_receipts(session, owner.id, params(f"sort={sort}&dir=asc")).rows]
    descending = [getattr(r, field) for r in query_receipts(session, owner.id, params(f"sort={sort}&dir=desc")).rows]

    assert ascending == sorted(values)
    assert descending == sorted(values, reverse=True)


def test_equal_values_keep_a_stable_order_by_id(session, owner):
    ids = [make_receipt(session, owner, merchant="same").id for _ in range(3)]

    rows = query_receipts(session, owner.id, params("sort=merchant")).rows

    assert [r.id for r in rows] == sorted(ids, reverse=True)


def test_status_filter_matches_any_chosen_status(session, owner):
    make_receipt(session, owner, merchant="r", status=S.REVIEW)
    make_receipt(session, owner, merchant="f", status=S.FAILED)
    make_receipt(session, owner, merchant="a", status=S.APPROVED)

    assert sorted(merchants(session, owner, "status=REVIEW&status=FAILED")) == ["f", "r"]


def test_merchant_search_ignores_case_and_treats_wildcards_as_plain_characters(session, owner):
    make_receipt(session, owner, merchant="Blue Bottle Coffee")
    make_receipt(session, owner, merchant="100% Juice")
    make_receipt(session, owner, merchant="Plain")

    assert merchants(session, owner, "merchant=BOTTLE") == ["Blue Bottle Coffee"]
    assert merchants(session, owner, "merchant=%25") == ["100% Juice"]  # a typed % is not "match anything"
    assert merchants(session, owner, "merchant=_") == []


def test_upload_date_range_is_inclusive_of_both_whole_days(session, owner):
    make_receipt(session, owner, merchant="before", created_at=datetime(2026, 5, 9, 23, 59))
    make_receipt(session, owner, merchant="start", created_at=datetime(2026, 5, 10, 0, 0))
    make_receipt(session, owner, merchant="end", created_at=datetime(2026, 5, 12, 23, 59))
    make_receipt(session, owner, merchant="after", created_at=datetime(2026, 5, 13, 0, 0))

    assert sorted(merchants(session, owner, "uploaded_from=2026-05-10&uploaded_to=2026-05-12")) == ["end", "start"]


def test_purchase_date_range_is_inclusive_and_skips_receipts_without_a_date(session, owner):
    make_receipt(session, owner, merchant="in", purchase_date=date(2026, 5, 10))
    make_receipt(session, owner, merchant="out", purchase_date=date(2026, 5, 11))
    make_receipt(session, owner, merchant="none", purchase_date=None)

    assert merchants(session, owner, "purchase_from=2026-05-10&purchase_to=2026-05-10") == ["in"]
    assert sorted(merchants(session, owner, "purchase_to=2026-05-31")) == ["in", "out"]


def test_total_range_is_in_cents_and_inclusive(session, owner):
    for cents in (999, 1000, 2500, 2501):
        make_receipt(session, owner, merchant=str(cents), total_cents=cents)

    assert sorted(merchants(session, owner, "total_min=10&total_max=25")) == ["1000", "2500"]
    assert sorted(merchants(session, owner, "total_min=25.01")) == ["2501"]


def test_filters_combine(session, owner):
    make_receipt(session, owner, merchant="cafe a", status=S.REVIEW, total_cents=500)
    make_receipt(session, owner, merchant="cafe b", status=S.APPROVED, total_cents=500)
    make_receipt(session, owner, merchant="shop", status=S.REVIEW, total_cents=500)

    assert merchants(session, owner, "status=REVIEW&merchant=cafe&total_max=5") == ["cafe a"]


def test_paging_shows_fifty_at_a_time_and_counts_everything(session, owner):
    for number in range(PAGE_SIZE + 5):
        make_receipt(session, owner, merchant=f"m{number:03d}")

    first = query_receipts(session, owner.id, params("sort=merchant&dir=asc"))
    second = query_receipts(session, owner.id, params("sort=merchant&dir=asc&page=2"))

    assert (first.total, first.pages, first.page, first.first, first.last, len(first.rows)) == (55, 2, 1, 1, 50, 50)
    assert (second.page, second.first, second.last, len(second.rows)) == (2, 51, 55, 5)
    assert [r.merchant for r in first.rows + second.rows] == [f"m{n:03d}" for n in range(55)]  # nothing twice or lost


def test_a_page_past_the_end_shows_the_last_page_and_no_receipts_is_one_empty_page(session, owner):
    empty = query_receipts(session, owner.id, params("page=9"))
    assert (empty.rows, empty.total, empty.pages, empty.page, empty.first, empty.last) == ([], 0, 1, 1, 0, 0)

    for number in range(PAGE_SIZE + 1):
        make_receipt(session, owner)
    assert query_receipts(session, owner.id, params("page=99")).page == 2
