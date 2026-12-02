"""Tests for services/money.py: typed text to integer cents and back."""

import pytest

from app.services.money import format_cents, parse_money


@pytest.mark.parametrize(
    "text, cents",
    [
        ("12.34", 1234),
        ("12", 1200),
        ("0.5", 50),
        ("0.05", 5),
        ("0", 0),
        ("  7.10  ", 710),  # spaces around the text are trimmed
        ("", None),
        ("   ", None),
        (None, None),
        ("999999999999.99", 99999999999999),  # 12 digits before the point is the most accepted
    ],
)
def test_amounts_are_read_as_integer_cents(text, cents):
    assert parse_money(text) == cents


@pytest.mark.parametrize(
    "text",
    [
        "$12.34",  # no currency symbol
        "1,234.50",  # no thousands separator
        "12,50",  # no decimal comma
        "12.345",  # at most two decimals
        "-5",  # no sign: refunds are not supported
        "+5",
        ".5",
        "12.",
        "1e3",
        "abc",
        "12 34",
        "1000000000000",  # 13 digits
        "١٢٣",  # digits from another script are not digits here
    ],
)
def test_text_that_is_not_an_amount_is_refused_with_a_message(text):
    with pytest.raises(ValueError, match="Enter an amount"):
        parse_money(text)


@pytest.mark.parametrize(
    "cents, text",
    [(1234, "12.34"), (1200, "12.00"), (5, "0.05"), (0, "0.00"), (-5, "-0.05"), (-1234, "-12.34"), (None, "")],
)
def test_cents_are_shown_with_two_decimals(cents, text):
    assert format_cents(cents) == text


@pytest.mark.parametrize("cents", [0, 1, 99, 100, 101, 1234, 99999999999999])
def test_formatting_then_parsing_gives_the_same_cents(cents):
    assert parse_money(format_cents(cents)) == cents
