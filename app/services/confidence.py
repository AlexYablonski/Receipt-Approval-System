"""What sits at the right end of each form field (module 10): the reader-confidence eye, or an undo button once
the field has been edited. The scores come from the extractor and are stored in receipts.confidence; "edited" is
worked out by comparing the form's text with receipts.extracted_data. Nothing is stored or changed here.

green: score 0.8 or more    yellow: 0.5 up to 0.8    orange: above 0, below 0.5
red: the reader left the field blank, or score 0. A blank tax gets no eye.

Details typed in by hand (no extracted data) show a red eye on every blank field except tax, and no undo."""

from dataclasses import dataclass

from app.models import Receipt, ReceiptStatus as S
from app.services.money import format_cents, parse_money

SHOWN_IN = (S.REVIEW, S.SUBMITTED)
GREEN_FROM = 0.8
YELLOW_FROM = 0.5

HINTS = {
    "green": "The reader was confident about this value.",
    "yellow": "Please check this value.",
    "orange": "This value looks doubtful.",
    "red": "Nothing was read here.",
}


def level(score) -> str | None:
    # bool is a kind of int in Python, and the column is free-form JSON, so anything unexpected means "no colour".
    if isinstance(score, bool) or not isinstance(score, (int, float)):
        return None
    if score >= GREEN_FROM:
        return "green"
    if score >= YELLOW_FROM:
        return "yellow"
    return "orange" if score > 0 else "red"


def _cents(text: str) -> int | None:
    try:
        return parse_money(text)
    except ValueError:
        return None


@dataclass(frozen=True)
class FieldMark:
    eye: str | None  # the colour of the eye shown while the field holds `read`; None for no eye
    read: str  # what the reader returned, as the form writes it ("" for nothing)
    edited: bool  # the form now holds something else
    kind: str = "text"  # "money" compares amounts, so "15" and "15.00" are the same
    undo: bool = True  # False when there is no reading to go back to


def _same(current: str, read: str, kind: str) -> bool:
    # app.js (sameValue) makes the same comparison while the person types.
    if not current or not read:
        return current == read
    if kind == "money":
        return _cents(current) is not None and _cents(current) == _cents(read)
    return current.casefold() == read.casefold()


def _mark(current: str, read: str, score, *, kind: str = "text", flag_blank: bool = True) -> FieldMark:
    if read:
        eye = level(score)
    else:
        eye = "red" if flag_blank else None
    return FieldMark(eye, read, not _same((current or "").strip(), read, kind), kind)


def _typed_mark(current: str, kind: str = "text") -> FieldMark:
    """A field of a receipt typed in by hand: red until something is in it."""
    return FieldMark("red", "", bool((current or "").strip()), kind, undo=False)


def _marks_for_typed_details(form: dict) -> dict:
    rows = []
    for index, (amount, category) in enumerate(form["rows"]):
        # A further blank row is one the person added, which gets no icon.
        added = index > 0 and not amount.strip() and not category.strip()
        rows.append({"amount": None if added else _typed_mark(amount, "money"),
                     "category": None if added else _typed_mark(category)})
    return {
        "merchant": _typed_mark(form["merchant"]),
        "purchase_date": _typed_mark(form["purchase_date"]),
        "currency": _typed_mark(form["currency"]),
        "total": _typed_mark(form["total"], "money"),
        "tax": None,
        "rows": rows,
    }


def field_marks(receipt: Receipt, form: dict, category_names: list[str]) -> dict | None:
    """A FieldMark (or None) for each field of `form`, the text values on show. Returns None for the statuses in
    which nothing is shown."""
    if receipt.status not in SHOWN_IN:
        return None
    read = receipt.extracted_data
    if not read:
        return _marks_for_typed_details(form)
    scores = receipt.confidence or {}
    marks: dict = {
        "merchant": _mark(form["merchant"], (read.get("merchant") or "").strip(), scores.get("merchant")),
        "purchase_date": _mark(form["purchase_date"], read.get("purchase_date") or "", scores.get("purchase_date")),
        "currency": _mark(form["currency"], read.get("currency") or "", scores.get("currency")),
        "total": _mark(form["total"], format_cents(read.get("total_cents")), scores.get("total"), kind="money"),
        # Many receipts show no tax, so a blank tax is not something to flag.
        "tax": _mark(form["tax"], format_cents(read.get("tax_cents")), scores.get("tax"), kind="money",
                     flag_blank=False),
    }

    items = read.get("line_items") or []
    item_scores = scores.get("line_items") or []
    # What the form showed straight after reading: a name that is not the company's was left blank.
    read_rows = []
    for item in items:
        name = item.get("category") or ""
        read_rows.append((format_cents(item.get("amount_cents")), name if name in category_names else ""))

    rows = []
    for index, source in enumerate(_pair_rows(form["rows"], read_rows)):
        amount, category = form["rows"][index]
        if source is None:
            # A row the person added gets no icon. The one row shown when no items were read counts as read blank.
            if not items and index == 0:
                rows.append({"amount": _mark(amount, "", None, kind="money"), "category": _mark(category, "", None)})
            else:
                rows.append({"amount": None, "category": None})
            continue
        score = item_scores[source] if source < len(item_scores) else {}
        read_amount, read_category = read_rows[source]
        rows.append({
            "amount": _mark(amount, read_amount, score.get("amount"), kind="money"),
            "category": _mark(category, read_category, score.get("category")),
        })
    marks["rows"] = rows
    return marks


def _pair_rows(rows: list[tuple[str, str]], read_rows: list[tuple[str, str]]) -> list[int | None]:
    """For each row on the form, which read line item it came from (or None). Rows are not numbered in the
    database, but they can only be removed or added at the end, never reordered. So:
    1. rows whose amount is unchanged are matched in order, as many as possible (a matching category breaks ties);
    2. between two such matches, rows whose amount was edited are matched in order, but only when the form and
       the reading have the same number of rows there. Otherwise it is unclear which is which, so none is
       matched: a missing icon is better than another row's score."""

    def worth(i: int, j: int) -> int:
        amount, category = rows[i]
        if _cents(amount) is None or _cents(amount) != _cents(read_rows[j][0]):
            return 0
        return 3 if category.strip().casefold() == read_rows[j][1].casefold() else 2

    n, m = len(rows), len(read_rows)
    best = [[0] * (m + 1) for _ in range(n + 1)]  # best[i][j]: top score using rows[i:] and read_rows[j:]
    for i in reversed(range(n)):
        for j in reversed(range(m)):
            take = worth(i, j) + best[i + 1][j + 1] if worth(i, j) else 0
            best[i][j] = max(take, best[i + 1][j], best[i][j + 1])

    anchors = []
    i = j = 0
    while i < n and j < m:
        if worth(i, j) and best[i][j] == worth(i, j) + best[i + 1][j + 1]:
            anchors.append((i, j))
            i, j = i + 1, j + 1
        elif best[i][j] == best[i + 1][j]:
            i += 1
        else:
            j += 1

    pairs: list[int | None] = [None] * n
    previous = (-1, -1)
    for anchor in [*anchors, (n, m)]:
        # A completely blank row is dropped on save, so it does not count here.
        between = [i for i in range(previous[0] + 1, anchor[0]) if rows[i][0].strip() or rows[i][1].strip()]
        read_between = range(previous[1] + 1, anchor[1])
        if len(between) == len(read_between):
            for i, j in zip(between, read_between):
                pairs[i] = j
        if anchor[0] < n:
            pairs[anchor[0]] = anchor[1]
        previous = anchor
    return pairs
