"""Turning typed money into integer cents and back. Money is never a float in this app (project rule 8):
floats cannot hold amounts like 0.10 exactly, so "12.34" is read as the integers 12 and 34."""

import re

# Digits with an optional decimal point and one or two decimals. No currency symbol, no thousands
# separators, no sign: refunds and discounts are not supported (a README future improvement). [0-9] and
# not \d, because \d also matches digits from other scripts.
_AMOUNT = re.compile(r"[0-9]{1,12}(\.[0-9]{1,2})?")

AMOUNT_HELP = "Enter an amount such as 12.34 (digits and an optional decimal point; no symbols or commas)."


def parse_money(text: str | None) -> int | None:
    """"12.34" -> 1234, "12" -> 1200, "0.5" -> 50. A blank value is None. Anything else that is not an
    amount raises ValueError with a message that is safe to show."""
    if text is None:
        return None
    text = text.strip()
    if not text:
        return None
    if not _AMOUNT.fullmatch(text):
        raise ValueError(AMOUNT_HELP)
    whole, _, fraction = text.partition(".")
    return int(whole) * 100 + int(fraction.ljust(2, "0"))


def format_cents(cents: int | None) -> str:
    """1234 -> "12.34". None -> "" (an empty cell or input)."""
    if cents is None:
        return ""
    sign = "-" if cents < 0 else ""
    whole, fraction = divmod(abs(cents), 100)
    return f"{sign}{whole}.{fraction:02d}"
