"""A receipt's audit events as sentences a person can read (module 10). Read-only."""

from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import AuditEvent, Receipt, Review, Role, User
from app.services.money import format_cents
from app.services.workflow import EventType as E


@dataclass
class Entry:
    when: datetime
    who: str
    what: str
    notes: list[str]


def _who(event: AuditEvent, viewer: User) -> str:
    if event.actor is None:
        return "System"
    if event.actor_id == viewer.id:
        return "You"
    # As in the notices on the employee's page (module 7), a manager is not named to an employee.
    if viewer.role == Role.EMPLOYEE:
        return "Your manager" if event.actor.role == Role.MANAGER else "Another user"
    return event.actor.name


def _duplicate_notes(db: Session, ids: list[int], viewer: User) -> list[str]:
    notes = []
    for other in db.scalars(select(Receipt).where(Receipt.id.in_(ids)).order_by(Receipt.id)):
        uploaded = other.created_at.strftime("%Y-%m-%d %H:%M")
        if viewer.role == Role.MANAGER:
            notes.append(f"Possible duplicate at submission: {other.owner.name}'s receipt uploaded {uploaded} UTC.")
        elif other.owner_id == viewer.id:
            notes.append(f"Possible duplicate at submission: your receipt uploaded {uploaded} UTC.")
        # A match with someone else's receipt is for the manager only.
    return notes


def _describe(db: Session, receipt: Receipt, event: AuditEvent, viewer: User) -> tuple[str, list[str]]:
    detail = event.detail or {}
    kind = event.event_type
    if kind == E.RECEIPT_UPLOADED:
        return f"uploaded {detail.get('original_filename') or 'the file'}", []
    if kind == E.EXTRACTION_STARTED:
        verb = "retried" if event.from_status == "FAILED" else "started"
        name = detail.get("extractor")
        return f"{verb} reading the receipt" + (f" with {name.capitalize()}" if name else ""), []
    if kind == E.EXTRACTION_SUCCEEDED:
        count = detail.get("line_item_count")
        return "finished reading the receipt", [] if count is None else [f"Line items read: {count}"]
    if kind == E.EXTRACTION_FAILED:
        return "could not read the receipt", [detail["reason"]] if detail.get("reason") else []
    if kind == E.MANUAL_ENTRY_CHOSEN:
        return "chose to enter the details by hand", []
    if kind == E.RECEIPT_SUBMITTED:
        notes = []
        if mismatch := detail.get("totals_mismatch"):
            notes.append(f"Totals did not match (difference {format_cents(mismatch['difference_cents'])}).")
        if ids := detail.get("near_duplicate_ids"):
            notes.extend(_duplicate_notes(db, ids, viewer))
        return "submitted it for approval", notes
    if kind in (E.RECEIPT_APPROVED, E.RECEIPT_REJECTED):
        review = db.get(Review, detail["review_id"]) if detail.get("review_id") else None
        what = "approved it" if kind == E.RECEIPT_APPROVED else "rejected it"
        return what, [f"Comment: {review.comment}"] if review and review.comment else []
    if kind == E.RECEIPT_REOPENED:
        return "reopened it for editing", []
    return kind, []  # an event type this page does not know yet is still listed


def receipt_history(db: Session, receipt: Receipt, viewer: User) -> list[Entry]:
    """Oldest first. The caller has already checked that `viewer` may open this receipt."""
    events = db.scalars(select(AuditEvent).where(AuditEvent.receipt_id == receipt.id).order_by(AuditEvent.id))
    entries = []
    for event in events:
        what, notes = _describe(db, receipt, event, viewer)
        entries.append(Entry(when=event.created_at, who=_who(event, viewer), what=what, notes=notes))
    return entries
