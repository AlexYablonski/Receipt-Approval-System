"""Duplicate detection (module 10). Computed when a page is drawn or a receipt is submitted: nothing is stored
on the receipt and there is no unique constraint in the database.

Two kinds of match:
- exact: the same file bytes (the same SHA-256), whoever uploaded them. A second upload is refused against a
         receipt in any status (find_same_file). Submitting checks again, for copies saved before that rule.
- near:  a different file with the same merchant (ignoring capitals), purchase date, total and currency.
         It only warns.

Apart from the upload check, only receipts that are SUBMITTED or APPROVED count as "already handed in", so the
one submitted first is never the one that is warned."""

from dataclasses import dataclass, field

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import AuditEvent, Receipt, ReceiptStatus as S

COUNTED = (S.SUBMITTED, S.APPROVED)
# The statuses in which a receipt's matches are looked for.
CHECKED = (S.REVIEW, *COUNTED)
# audit_events.event_type; written by workflow.py (which imports this module, so the name is repeated here).
SUBMITTED_EVENT = "RECEIPT_SUBMITTED"


@dataclass
class Duplicates:
    exact: list[Receipt] = field(default_factory=list)
    near: list[Receipt] = field(default_factory=list)

    def owned_by(self, user_id: int) -> "Duplicates":
        """Only the matches among one person's receipts: what an employee may be shown."""
        return Duplicates(
            exact=[r for r in self.exact if r.owner_id == user_id],
            near=[r for r in self.near if r.owner_id == user_id],
        )


def _submission_order(session: Session, receipt: Receipt) -> tuple[int, int]:
    """Sorts receipts by when they were last submitted. Audit event ids only ever grow, so they give the order
    even when two timestamps are equal. The receipt id breaks the tie for a row with no such event."""
    event_id = session.scalar(
        select(func.max(AuditEvent.id)).where(
            AuditEvent.receipt_id == receipt.id, AuditEvent.event_type == SUBMITTED_EVENT
        )
    )
    return (event_id or 0, receipt.id)


def _merchant_key(merchant: str | None) -> str:
    # casefold in Python: SQLite's lower() only handles ASCII letters.
    return (merchant or "").strip().casefold()


def find_same_file(session: Session, file_hash: str) -> list[Receipt]:
    """Every receipt, whoever owns it and whatever its status, that was uploaded from these exact bytes."""
    return list(session.scalars(select(Receipt).where(Receipt.file_hash == file_hash).order_by(Receipt.id)))


def find_duplicates(session: Session, receipt: Receipt) -> Duplicates:
    """The receipts handed in BEFORE this one that match it. For a receipt still in REVIEW that is every
    submitted or approved match, because this one would be the later submission."""
    if receipt.status not in CHECKED:
        return Duplicates()
    others = select(Receipt).where(Receipt.id != receipt.id, Receipt.status.in_(COUNTED)).order_by(Receipt.id)

    exact = list(session.scalars(others.where(Receipt.file_hash == receipt.file_hash)))

    near: list[Receipt] = []
    key = _merchant_key(receipt.merchant)
    if key and None not in (receipt.purchase_date, receipt.total_cents, receipt.currency):
        candidates = session.scalars(
            others.where(
                Receipt.file_hash != receipt.file_hash,
                Receipt.purchase_date == receipt.purchase_date,
                Receipt.total_cents == receipt.total_cents,
                Receipt.currency == receipt.currency,
            )
        )
        near = [other for other in candidates if _merchant_key(other.merchant) == key]

    if receipt.status in COUNTED:
        mine = _submission_order(session, receipt)
        exact = [other for other in exact if _submission_order(session, other) < mine]
        near = [other for other in near if _submission_order(session, other) < mine]
    return Duplicates(exact=exact, near=near)


def exact_duplicate_problem(receipt: Receipt, duplicates: Duplicates) -> str | None:
    """Why this receipt cannot be submitted, in words its owner may read. Another person's receipt is never
    described: the owner only learns that the file is already in."""
    if not duplicates.exact:
        return None
    own = duplicates.owned_by(receipt.owner_id).exact
    if own:
        uploaded = own[0].created_at.strftime("%Y-%m-%d %H:%M")
        return f"This exact file is already submitted (your receipt uploaded {uploaded} UTC). It cannot be submitted twice."
    return "This exact file has already been submitted, so it cannot be submitted again."
