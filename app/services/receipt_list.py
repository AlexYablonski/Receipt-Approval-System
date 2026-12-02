"""The My Receipts table: reading the filter, sort and page choices from the URL, and running the query.
No web code here, so it is tested directly against the database.

Everything is scoped to one owner. Sorting goes through a fixed list of columns (SORT_COLUMNS), so a value
from the URL is only ever used to pick from that list, never put into the query as text."""

import math
import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from urllib.parse import urlencode

from sqlalchemy import func, select
from sqlalchemy.orm import Session
from starlette.datastructures import QueryParams

from app.models import Receipt, ReceiptStatus, User
from app.services.money import parse_money

PAGE_SIZE = 50

# URL name -> database column; the only things a "sort" value in the URL can pick
SORT_COLUMNS = {
    "uploaded": Receipt.created_at,
    "merchant": Receipt.merchant,
    "purchase_date": Receipt.purchase_date,
    "total": Receipt.total_cents,
    "currency": Receipt.currency,
    "tax": Receipt.tax_cents,
    "description": Receipt.description,
    "status": Receipt.status,
}
COLUMNS = [
    ("uploaded", "Uploaded (UTC)"),
    ("merchant", "Merchant"),
    ("purchase_date", "Purchase date"),
    ("total", "Total"),
    ("currency", "Currency"),
    ("tax", "Tax"),
    ("description", "Description"),
    ("status", "Status"),
]

# The manager's table (module 8): it replaces Description with the employee's name, and lists every employee's
# receipts that have been submitted (waiting for a decision) or decided. Drafts are the employee's own work.
MANAGER_VISIBLE = (ReceiptStatus.SUBMITTED, ReceiptStatus.APPROVED, ReceiptStatus.REJECTED)
MANAGER_SORT_COLUMNS = {**{key: column for key, column in SORT_COLUMNS.items() if key != "description"}, "employee": User.name}
MANAGER_COLUMNS = [("employee", "Employee") if key == "description" else (key, label) for key, label in COLUMNS]
DEFAULT_SORT = "uploaded"
DEFAULT_DIRECTION = "desc"

_DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
DATE_FIELDS = {
    "uploaded_from": "Uploaded from",
    "uploaded_to": "Uploaded to",
    "purchase_from": "Purchase date from",
    "purchase_to": "Purchase date to",
}
MONEY_FIELDS = {"total_min": "Total at least", "total_max": "Total at most"}


@dataclass
class ReceiptFilters:
    """What the person asked for. Text values are kept as typed (so the form can show them again); a value
    that cannot be read is dropped and listed in `problems`, and the rest of the filter still applies."""

    statuses: list[ReceiptStatus]
    merchant: str
    text: dict[str, str]  # the date and money fields, as typed (only valid ones)
    sort: str
    direction: str
    page: int
    problems: list[str]
    employee: str = ""  # the manager's table only: the employee's name contains this

    def date_value(self, name: str) -> date | None:
        return date.fromisoformat(self.text[name]) if self.text.get(name) else None

    def cents_value(self, name: str) -> int | None:
        return parse_money(self.text.get(name))

    def query(self, **overrides) -> str:
        """The URL query string for these choices, with some changed. `None` removes a choice. Choices
        that are at their default are left out, so a plain page has a plain URL."""
        values: dict[str, object] = {
            "status": [status.value for status in self.statuses],
            "merchant": self.merchant,
            "employee": self.employee,
            **self.text,
            "sort": self.sort if self.sort != DEFAULT_SORT else None,
            "dir": self.direction if self.direction != DEFAULT_DIRECTION else None,
            "page": self.page if self.page > 1 else None,
        }
        values.update(overrides)
        pairs: list[tuple[str, str]] = []
        for name, value in values.items():
            if value is None or value == "" or value == []:
                continue
            if isinstance(value, list):
                pairs.extend((name, str(item)) for item in value)
            else:
                pairs.append((name, str(value)))
        return urlencode(pairs)


def parse_filters(params: QueryParams | Mapping[str, str], sort_columns=SORT_COLUMNS) -> ReceiptFilters:
    """`sort_columns` is the list of columns a "sort" value may pick from (the manager's table has its own)."""
    getlist = params.getlist if hasattr(params, "getlist") else lambda key: [params[key]] if key in params else []
    problems: list[str] = []

    statuses = []
    for raw in getlist("status"):
        try:
            status = ReceiptStatus(raw)
        except ValueError:
            continue  # an unknown status is ignored quietly: nothing the person typed
        if status not in statuses:
            statuses.append(status)

    text: dict[str, str] = {}
    for name, label in DATE_FIELDS.items():
        raw = (params.get(name) or "").strip()
        if not raw:
            continue
        try:
            if not _DATE.fullmatch(raw):
                raise ValueError
            date.fromisoformat(raw)
        except ValueError:
            problems.append(f"{label}: '{raw}' is not a date (use YYYY-MM-DD). That filter was ignored.")
            continue
        text[name] = raw
    for name, label in MONEY_FIELDS.items():
        raw = (params.get(name) or "").strip()
        if not raw:
            continue
        try:
            parse_money(raw)
        except ValueError:
            problems.append(f"{label}: '{raw}' is not an amount. That filter was ignored.")
            continue
        text[name] = raw

    sort = params.get("sort") or DEFAULT_SORT
    if sort not in sort_columns:
        sort = DEFAULT_SORT
    direction = params.get("dir") or DEFAULT_DIRECTION
    if direction not in ("asc", "desc"):
        direction = DEFAULT_DIRECTION
    try:
        page = max(1, int(params.get("page") or 1))
    except ValueError:
        page = 1

    return ReceiptFilters(
        statuses=statuses,
        merchant=(params.get("merchant") or "").strip(),
        employee=(params.get("employee") or "").strip(),
        text=text,
        sort=sort,
        direction=direction,
        page=page,
        problems=problems,
    )


@dataclass
class ReceiptPage:
    rows: list[Receipt]
    total: int  # all matching receipts, over every page
    page: int
    pages: int
    first: int  # position of the first and last row shown, counting from 1 (0 when there are none)
    last: int


def query_receipts(db: Session, owner_id: int, filters: ReceiptFilters) -> ReceiptPage:
    """One employee's own receipts."""
    return _run(db, select(Receipt).where(Receipt.owner_id == owner_id), filters, SORT_COLUMNS)


def query_manager_receipts(db: Session, filters: ReceiptFilters) -> ReceiptPage:
    """Every employee's submitted or decided receipts, for the manager. The status limit is part of the query
    itself, so a status typed into the URL can only narrow it, never widen it to drafts."""
    statement = select(Receipt).join(User, Receipt.owner_id == User.id).where(Receipt.status.in_(MANAGER_VISIBLE))
    if filters.employee:
        # Here and not in _run: only this query joins the users table. autoescape, as for the merchant search.
        statement = statement.where(User.name.icontains(filters.employee, autoescape=True))
    return _run(db, statement, filters, MANAGER_SORT_COLUMNS)


def _run(db: Session, statement, filters: ReceiptFilters, sort_columns) -> ReceiptPage:
    """Apply the filters to a statement that already says whose receipts these are, then sort and cut one page."""
    if filters.statuses:
        statement = statement.where(Receipt.status.in_(filters.statuses))
    if filters.merchant:
        # autoescape: a % or _ typed in the search box is an ordinary character
        statement = statement.where(Receipt.merchant.icontains(filters.merchant, autoescape=True))
    if (day := filters.date_value("uploaded_from")) is not None:
        statement = statement.where(Receipt.created_at >= datetime.combine(day, time.min))
    if (day := filters.date_value("uploaded_to")) is not None:
        statement = statement.where(Receipt.created_at < datetime.combine(day + timedelta(days=1), time.min))
    if (day := filters.date_value("purchase_from")) is not None:
        statement = statement.where(Receipt.purchase_date >= day)
    if (day := filters.date_value("purchase_to")) is not None:
        statement = statement.where(Receipt.purchase_date <= day)
    if (cents := filters.cents_value("total_min")) is not None:
        statement = statement.where(Receipt.total_cents >= cents)
    if (cents := filters.cents_value("total_max")) is not None:
        statement = statement.where(Receipt.total_cents <= cents)

    total = db.scalar(select(func.count()).select_from(statement.subquery()))
    pages = max(1, math.ceil(total / PAGE_SIZE))
    page = min(filters.page, pages)

    column = sort_columns[filters.sort]
    direction = column.desc() if filters.direction == "desc" else column.asc()
    # Rows with no value yet (still being extracted) come first in either direction; the id keeps the
    # order stable between pages when values are equal.
    statement = statement.order_by(column.is_(None).desc(), direction, Receipt.id.desc())
    rows = list(db.scalars(statement.limit(PAGE_SIZE).offset((page - 1) * PAGE_SIZE)))

    first = (page - 1) * PAGE_SIZE + 1 if rows else 0
    return ReceiptPage(rows=rows, total=total, page=page, pages=pages, first=first, last=first + len(rows) - 1 if rows else 0)
