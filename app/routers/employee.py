"""The employee's pages: My Receipts (a filterable table, with the selected receipt's image and form beside
it), the upload page, saving and submitting a receipt, and the small pieces of HTML that HTMX fetches in the
background (a table row, the detail pane, a blank line-item row).

Routers only check that the person is logged in and may see the page; who may make each move is decided in
services/workflow.py (module 4). A page and its fragments are separate URLs: /receipts/5 is always a whole
page (so a refresh or a bookmark works), /fragments/receipts/5 is only the detail pane."""

import re
from collections.abc import Callable
from datetime import date
from itertools import zip_longest

from fastapi import APIRouter, BackgroundTasks, Depends, Form, HTTPException, Request, Response
from fastapi.responses import RedirectResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.auth import get_current_user
from app.db import get_db, get_session_factory
from app.models import Category, LineItem, Receipt, ReceiptStatus as S, Review, Role, User
from app.routers import manager
from app.services.confidence import HINTS, field_marks
from app.services.duplicates import find_duplicates
from app.services.history import receipt_history
from app.services.money import format_cents, parse_money
from app.services.receipt_list import COLUMNS, parse_filters, query_receipts
from app.services.workflow import (
    CURRENCY_FORMAT,
    ValidationFailed,
    choose_manual_entry,
    process_receipt,
    reopen,
    retry,
    set_line_items,
    submit,
    submit_problems,
    totals_difference,
    totals_mismatch,
    update_receipt,
)
from app.templating import flash, render

router = APIRouter()

IN_PROGRESS = (S.UPLOADED, S.PROCESSING)
# Statuses in which a manager's decision, or a totals mismatch, is worth showing next to the receipt.
AFTER_REVIEW = (S.REVIEW, S.SUBMITTED, S.REJECTED, S.APPROVED)
ACTIONS = ("save", "submit", "submit_anyway")
_DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")


# --- small helpers --------------------------------------------------------------


def _owned_receipt(db: Session, user: User, receipt_id: int) -> Receipt:
    """Someone else's receipt answers 404, the same as one that does not exist, so ids cannot be probed
    (the same rule as the file endpoint)."""
    receipt = db.get(Receipt, receipt_id)
    if receipt is None or receipt.owner_id != user.id:
        raise HTTPException(status_code=404, detail="Receipt not found.")
    return receipt


def _items(db: Session, receipt: Receipt) -> list[LineItem]:
    return list(db.scalars(select(LineItem).where(LineItem.receipt_id == receipt.id).order_by(LineItem.id)))


def _back_to(request: Request, receipt_id: int) -> RedirectResponse:
    """303 to the receipt's page, keeping the table's filter, sort and page choices from this request's URL."""
    query = request.url.query
    return RedirectResponse(f"/receipts/{receipt_id}" + (f"?{query}" if query else ""), status_code=303)


def _form_from_receipt(db: Session, receipt: Receipt) -> dict:
    """The form's text values, from the saved receipt. A receipt with no line items still shows one blank row."""
    items = [
        (format_cents(item.amount_cents), item.category.name if item.category else "") for item in _items(db, receipt)
    ]
    return {
        "merchant": receipt.merchant or "",
        "purchase_date": receipt.purchase_date.isoformat() if receipt.purchase_date else "",
        "currency": receipt.currency or "",
        "total": format_cents(receipt.total_cents),
        "tax": format_cents(receipt.tax_cents),
        "description": receipt.description or "",
        "rows": items or [("", "")],
    }


def _selected_context(
    request: Request,
    db: Session,
    receipt: Receipt,
    form: dict | None,
    problems: list[str] | None,
    typed_mismatch: dict | None = None,
):
    """Everything the detail pane needs, and the table's link settings (the URL's filter/sort/page choices)."""
    filters = parse_filters(request.query_params)
    query = filters.query()
    editable = receipt.status == S.REVIEW
    review = None
    mismatch = None
    if receipt.status in AFTER_REVIEW:
        review = db.scalar(select(Review).where(Review.receipt_id == receipt.id).order_by(Review.id.desc()).limit(1))
        # While typed-but-unsaved values are on show, the mismatch must describe those values, not the saved ones.
        mismatch = typed_mismatch if form is not None else totals_mismatch(db, receipt)
    shown_form = form if form is not None else _form_from_receipt(db, receipt)
    all_categories = list(db.scalars(select(Category.name).order_by(Category.name)))
    duplicates = find_duplicates(db, receipt)
    return {
        "filters": filters,
        "qsx": f"?{query}" if query else "",
        "selected": receipt,
        "page_path": f"/receipts/{receipt.id}",
        "form": shown_form,
        "problems": problems or [],
        "editable": editable,
        "review": review,
        "mismatch": mismatch,
        "category_names": all_categories if editable else [],
        "conf": field_marks(receipt, shown_form, all_categories),
        "conf_hints": HINTS,
        # Only the employee's own matches are described. An exact match with someone else's receipt is reported
        # without details, because it stops the submission.
        "duplicates": duplicates.owned_by(receipt.owner_id),
        "other_exact": bool(duplicates.exact) and not duplicates.owned_by(receipt.owner_id).exact,
        "history": receipt_history(db, receipt, receipt.owner),
    }


def _workspace(
    request: Request,
    db: Session,
    user: User,
    selected: Receipt | None,
    *,
    form: dict | None = None,
    problems: list[str] | None = None,
    typed_mismatch: dict | None = None,
    status_code: int = 200,
):
    """The whole My Receipts page: the table, and the detail pane when a receipt is selected."""
    if selected is not None:
        context = _selected_context(request, db, selected, form, problems, typed_mismatch)
        filters = context["filters"]
    else:
        filters = parse_filters(request.query_params)
        query = filters.query()
        context = {"filters": filters, "qsx": f"?{query}" if query else "", "selected": None, "page_path": "/"}
    context.update(
        nav="receipts",
        columns=COLUMNS,
        status_choices=[status.value for status in S],
        page=query_receipts(db, user.id, filters),
    )
    return render(request, user, "receipts.html", db=db, status_code=status_code, **context)


def _pane_response(request: Request, db: Session, user: User, receipt: Receipt):
    context = _selected_context(request, db, receipt, None, None)
    return render(request, user, "_pane_fragment.html", fragment=True, **context)


# --- pages ----------------------------------------------------------------------


@router.get("/")
def my_receipts(request: Request, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    if user.role == Role.MANAGER:
        # The manager's queue lives at the same address but is its own code (routers/manager.py).
        return manager.queue_page(request, db, user)
    return _workspace(request, db, user, None)


# Declared before /receipts/{receipt_id}, otherwise "new" would be read as a receipt id.
@router.get("/receipts/new")
def upload_page(request: Request, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    if user.role != Role.EMPLOYEE:
        return render(request, user, "manager_placeholder.html", db=db)
    return render(request, user, "upload.html", db=db, nav="upload", error=None)


@router.get("/receipts/{receipt_id}")
def receipt_page(
    receipt_id: int, request: Request, db: Session = Depends(get_db), user: User = Depends(get_current_user)
):
    return _workspace(request, db, user, _owned_receipt(db, user, receipt_id))


# --- fragments HTMX fetches in the background ----------------------------------------


@router.get("/fragments/receipts/{receipt_id}")
def pane_fragment(
    receipt_id: int, request: Request, db: Session = Depends(get_db), user: User = Depends(get_current_user)
):
    return _pane_response(request, db, user, _owned_receipt(db, user, receipt_id))


@router.get("/fragments/receipts/{receipt_id}/ready")
def pane_when_ready(
    receipt_id: int, request: Request, db: Session = Depends(get_db), user: User = Depends(get_current_user)
):
    """Polled every 2 seconds while a receipt is being extracted. 204 No Content means "nothing to change":
    HTMX leaves the page alone (so the image does not flicker) until the status moves on."""
    receipt = _owned_receipt(db, user, receipt_id)
    if receipt.status in IN_PROGRESS:
        return Response(status_code=204)
    return _pane_response(request, db, user, receipt)


@router.get("/fragments/receipts/{receipt_id}/row")
def row_fragment(
    receipt_id: int, request: Request, db: Session = Depends(get_db), user: User = Depends(get_current_user)
):
    """One table row, polled while its receipt is being extracted. Once the status moves on, the row that
    comes back has no polling attributes, so the polling stops by itself."""
    receipt = _owned_receipt(db, user, receipt_id)
    query = parse_filters(request.query_params).query()
    return render(
        request, user, "_row.html", fragment=True, r=receipt, qsx=f"?{query}" if query else ""
    )


@router.get("/fragments/line-item-row")
def blank_line_item_row(request: Request, user: User = Depends(get_current_user)):
    return render(
        request, user, "_line_item_row.html", fragment=True, amount="", category="", editable=True, mismatch=None
    )


# --- saving, submitting and the other moves --------------------------------------------


def _parse_form(db: Session, form: dict, rows: list[tuple[str, str]]):
    """Read the typed text. Returns (receipt fields, line items as (cents, category id), problems, totals mismatch
    of the typed amounts or None). Nothing is saved here; every problem is collected so the employee sees them
    all at once."""
    problems: list[str] = []
    amounts_unreadable = False  # a total, tax or line item could not be read, so a comparison would mislead
    fields: dict = {"merchant": form["merchant"], "description": form["description"]}

    currency = form["currency"].strip()
    if currency and not CURRENCY_FORMAT.fullmatch(currency):
        problems.append("Currency must be a three-letter code such as USD.")
    fields["currency"] = currency

    raw_date = form["purchase_date"].strip()
    fields["purchase_date"] = None
    if raw_date:
        try:
            if not _DATE.fullmatch(raw_date):
                raise ValueError
            fields["purchase_date"] = date.fromisoformat(raw_date)
        except ValueError:
            problems.append("Purchase date must be a valid date.")

    for name, label in (("total", "Total"), ("tax", "Tax")):
        try:
            fields[f"{name}_cents"] = parse_money(form[name])
        except ValueError as error:
            fields[f"{name}_cents"] = None
            amounts_unreadable = True
            problems.append(f"{label}: {error}")

    category_ids = {name.lower(): id_ for id_, name in db.execute(select(Category.id, Category.name))}
    items: list[tuple[int, int | None]] = []
    for number, (amount, category) in enumerate(rows, start=1):
        amount, category = amount.strip(), category.strip()
        if not amount and not category:
            continue  # an empty row is dropped
        if not amount:
            problems.append(f"Line item {number}: enter an amount, or clear the category to remove the row.")
            amounts_unreadable = True
            continue
        try:
            cents = parse_money(amount)
        except ValueError as error:
            problems.append(f"Line item {number}: {error}")
            amounts_unreadable = True
            continue
        category_id = None
        if category:
            category_id = category_ids.get(category.lower())
            if category_id is None:
                problems.append(f"Line item {number}: '{category}' is not in the category list.")
                amounts_unreadable = True
                continue
        items.append((cents, category_id))
    mismatch = None
    if not amounts_unreadable and fields["total_cents"] is not None and items:
        mismatch = totals_difference(fields["total_cents"], fields["tax_cents"], [cents for cents, _ in items])
    return fields, items, problems, mismatch


@router.post("/receipts/{receipt_id}")
def save_receipt(
    receipt_id: int,
    request: Request,
    merchant: str = Form(""),
    purchase_date: str = Form(""),
    currency: str = Form(""),
    total: str = Form(""),
    tax: str = Form(""),
    description: str = Form(""),
    item_amount: list[str] = Form([]),
    item_category: list[str] = Form([]),
    action: str = Form("save"),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """The Save and Submit buttons of the review form. Edits are always saved first. Submit then moves the
    receipt on; if it is refused, the edits stay saved and the problems are shown."""
    if action not in ACTIONS:
        raise HTTPException(status_code=400, detail="Unknown action.")
    receipt = _owned_receipt(db, user, receipt_id)

    rows = list(zip_longest(item_amount, item_category, fillvalue=""))
    form = {
        "merchant": merchant,
        "purchase_date": purchase_date,
        "currency": currency,
        "total": total,
        "tax": tax,
        "description": description,
        "rows": rows or [("", "")],
    }
    fields, items, problems, typed_mismatch = _parse_form(db, form, rows)

    def show_problems(found: list[str], typed: dict | None):
        db.rollback()
        return _workspace(
            request, db, user, receipt, form=typed, problems=found, typed_mismatch=typed_mismatch, status_code=422
        )

    if problems:
        return show_problems(problems, form)
    try:
        # A receipt that is not in REVIEW raises InvalidTransition here, before anything is written.
        update_receipt(db, receipt, user, **fields)
        set_line_items(db, receipt, user, items)
        db.commit()
    except ValidationFailed as error:
        return show_problems(error.problems, form)

    if action == "save":
        flash(request, "Saved.", "success")
        return _back_to(request, receipt.id)

    # Submit. Real problems come first. A totals mismatch does not block submitting (module 4), but the
    # employee is shown it first and has to press "Submit anyway".
    found = submit_problems(db, receipt)
    if found:
        return show_problems(found, None)
    if action == "submit":
        # Warnings do not block, but each is shown once before "Submit anyway" sends the receipt.
        warnings = []
        if totals_mismatch(db, receipt) is not None:
            warnings.append("Line items plus tax do not match the total. Check the highlighted fields, or press Submit anyway.")
        if find_duplicates(db, receipt).owned_by(user.id).near:
            warnings.append("This looks like a receipt you already submitted. Check the notice below, or press Submit anyway.")
        if warnings:
            for warning in warnings:
                flash(request, warning, "warning")
            return _back_to(request, receipt.id)
    try:
        submit(db, receipt, user)
        db.commit()
    except ValidationFailed as error:
        return show_problems(error.problems, None)
    flash(request, "Receipt submitted for approval.", "success")
    return _back_to(request, receipt.id)


@router.post("/receipts/{receipt_id}/retry")
def retry_extraction(
    receipt_id: int,
    request: Request,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
    session_factory: Callable[[], Session] = Depends(get_session_factory),
):
    receipt = _owned_receipt(db, user, receipt_id)
    retry(db, receipt, user)
    db.commit()
    # The commit above comes first: the task runs after the response and opens its own session.
    background_tasks.add_task(process_receipt, receipt.id, session_factory=session_factory)
    return _back_to(request, receipt.id)


@router.post("/receipts/{receipt_id}/manual-entry")
def enter_manually(
    receipt_id: int, request: Request, db: Session = Depends(get_db), user: User = Depends(get_current_user)
):
    receipt = _owned_receipt(db, user, receipt_id)
    choose_manual_entry(db, receipt, user)
    db.commit()
    return _back_to(request, receipt.id)


@router.post("/receipts/{receipt_id}/reopen")
def reopen_receipt(
    receipt_id: int, request: Request, db: Session = Depends(get_db), user: User = Depends(get_current_user)
):
    receipt = _owned_receipt(db, user, receipt_id)
    reopen(db, receipt, user)
    db.commit()
    return _back_to(request, receipt.id)
