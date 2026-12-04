"""The manager's pages: the receipts table (every employee's submitted or decided receipts) with the selected
receipt's image and details beside it, and the Approve / Reject form.

The table is shown at "/" (employee.py hands a manager to queue_page below); everything else lives under /manager,
and the whole router is behind require_manager, so anyone else gets 404 (see auth.py). Who may approve or reject
is decided in services/workflow.py as well. As in employee.py, a page and its fragment are separate URLs:
/manager/receipts/5 is a whole page, /manager/fragments/receipts/5 is only the detail pane."""

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.auth import get_current_user, require_manager
from app.db import get_db
from app.models import Category, LineItem, Receipt, Review, User
from app.services.confidence import HINTS, field_marks
from app.services.duplicates import find_duplicates
from app.services.history import receipt_history
from app.services.money import format_cents
from app.services.receipt_list import MANAGER_COLUMNS, MANAGER_SORT_COLUMNS, MANAGER_VISIBLE, parse_filters, query_manager_receipts
from app.services.workflow import InvalidTransition, ValidationFailed, approve, reject, totals_mismatch
from app.templating import flash, render, wants_html

router = APIRouter(prefix="/manager", dependencies=[Depends(require_manager)])

ACTIONS = ("approve", "reject")


# --- small helpers --------------------------------------------------------------


def _visible_receipt(db: Session, receipt_id: int) -> Receipt:
    """A receipt the manager may see: submitted or decided. A draft (or a receipt that does not exist) answers
    404, so the manager pages never show work the employee has not handed in."""
    receipt = db.get(Receipt, receipt_id)
    if receipt is None or receipt.status not in MANAGER_VISIBLE:
        raise HTTPException(status_code=404, detail="Receipt not found.")
    return receipt


def _back_to_table(request: Request) -> RedirectResponse:
    """303 to the table, keeping the filter, sort and page choices from this request's URL."""
    query = request.url.query
    return RedirectResponse("/" + (f"?{query}" if query else ""), status_code=303)


def _selected_context(
    request: Request,
    db: Session,
    user: User,
    receipt: Receipt,
    problems: list[str] | None,
    comment: str,
    comment_invalid: bool,
):
    """Everything the detail pane needs, and the table's link settings (the URL's filter/sort/page choices)."""
    filters = parse_filters(request.query_params, MANAGER_SORT_COLUMNS)
    query = filters.query()
    items = db.scalars(select(LineItem).where(LineItem.receipt_id == receipt.id).order_by(LineItem.id))
    rows = [(format_cents(item.amount_cents), item.category.name if item.category else "") for item in items]
    # The same text values the template shows, so the colours can be compared with what was read.
    shown = {
        "merchant": receipt.merchant or "",
        "purchase_date": receipt.purchase_date.isoformat() if receipt.purchase_date else "",
        "currency": receipt.currency or "",
        "total": format_cents(receipt.total_cents),
        "tax": format_cents(receipt.tax_cents),
        "rows": rows,
    }
    return {
        "filters": filters,
        "qsx": f"?{query}" if query else "",
        "selected": receipt,
        "page_path": f"/manager/receipts/{receipt.id}",
        "rows": rows,
        "conf": field_marks(receipt, shown, list(db.scalars(select(Category.name)))),
        "conf_hints": HINTS,
        "duplicates": find_duplicates(db, receipt),  # every employee's
        "history": receipt_history(db, receipt, user),
        # Every decision so far, newest first: a resubmitted receipt shows the earlier rejections too.
        "reviews": list(db.scalars(select(Review).where(Review.receipt_id == receipt.id).order_by(Review.id.desc()))),
        "mismatch": totals_mismatch(db, receipt),
        "problems": problems or [],
        "comment": comment,
        "comment_invalid": comment_invalid,
        "editable": False,  # read by the shared line-item row: the manager never edits
    }


def _workspace(
    request: Request,
    db: Session,
    user: User,
    selected: Receipt | None,
    *,
    problems: list[str] | None = None,
    comment: str = "",
    comment_invalid: bool = False,
    status_code: int = 200,
):
    """The whole receipts page: the table, and the detail pane when a receipt is selected."""
    if selected is not None:
        context = _selected_context(request, db, user, selected, problems, comment, comment_invalid)
        filters = context["filters"]
    else:
        filters = parse_filters(request.query_params, MANAGER_SORT_COLUMNS)
        query = filters.query()
        context = {"filters": filters, "qsx": f"?{query}" if query else "", "selected": None, "page_path": "/"}
    context.update(
        nav="queue",
        columns=MANAGER_COLUMNS,
        status_choices=[status.value for status in MANAGER_VISIBLE],
        page=query_manager_receipts(db, filters),
    )
    return render(request, user, "manager_queue.html", db=db, status_code=status_code, **context)


def queue_page(request: Request, db: Session, user: User):
    """The manager's home page, called by employee.py's "/" route. Not a route of this router, because "/" is
    one address for both roles; the manager part of it is all in this file."""
    return _workspace(request, db, user, None)


# --- pages and the fragment HTMX fetches ----------------------------------------------


@router.get("/receipts/{receipt_id}")
def receipt_page(
    receipt_id: int, request: Request, db: Session = Depends(get_db), user: User = Depends(get_current_user)
):
    return _workspace(request, db, user, _visible_receipt(db, receipt_id))


@router.get("/fragments/receipts/{receipt_id}")
def pane_fragment(
    receipt_id: int, request: Request, db: Session = Depends(get_db), user: User = Depends(get_current_user)
):
    receipt = _visible_receipt(db, receipt_id)
    context = _selected_context(request, db, user, receipt, None, "", False)
    return render(request, user, "_manager_pane_fragment.html", fragment=True, **context)


# --- the decision ---------------------------------------------------------------------


@router.post("/receipts/{receipt_id}/decision")
def decide(
    receipt_id: int,
    request: Request,
    comment: str = Form(""),
    action: str = Form(""),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """The Approve and Reject buttons. A rejection needs a comment (the workflow checks it and the form shows the
    problem); an approval's comment is optional. Afterwards the manager is back at the table."""
    if action not in ACTIONS:
        raise HTTPException(status_code=400, detail="Unknown action.")
    receipt = _visible_receipt(db, receipt_id)
    try:
        if action == "approve":
            approve(db, receipt, user, comment)
        else:
            reject(db, receipt, user, comment)
        db.commit()
    except ValidationFailed as error:
        db.rollback()
        return _workspace(
            request, db, user, receipt, problems=error.problems, comment=comment, comment_invalid=True, status_code=422
        )
    except InvalidTransition:
        db.rollback()
        if not wants_html(request):
            raise  # a script gets the usual 409 from the error handler
        # Already decided: for example the button was pressed twice. The table shows the receipt's current status.
        flash(request, "That receipt is no longer waiting for a decision. The table shows its current status.")
        return _back_to_table(request)

    flash(request, "Receipt approved." if action == "approve" else "Receipt rejected.", "success")
    return _back_to_table(request)
