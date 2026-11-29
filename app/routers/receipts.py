"""Receipt upload, and serving a stored receipt file back. Routers only check that the person is logged
in; who may do what is decided in services/workflow.py (project rule 7 and module 4)."""

from collections.abc import Callable

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, UploadFile
from fastapi.responses import FileResponse, RedirectResponse
from sqlalchemy.orm import Session

from app.auth import get_current_user
from app.config import settings
from app.db import get_db, get_session_factory
from app.models import Receipt, Role, User
from app.services import storage
from app.services.workflow import PermissionDenied, process_receipt, register_upload

router = APIRouter()

# Which HTTP status each way of rejecting an upload gets.
REJECTION_STATUS = {
    storage.EmptyFile: 400,
    storage.UnsupportedFileType: 415,
    storage.FileTooLarge: 413,
}


@router.post("/receipts")
def upload_receipt(
    file: UploadFile,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
    session_factory: Callable[[], Session] = Depends(get_session_factory),
):
    # 1. Store the file. If this fails, nothing was written, so there is nothing to clean up.
    try:
        stored = storage.save_upload(file.file, settings.upload_dir, settings.max_upload_bytes)
    except storage.UploadRejected as error:
        raise HTTPException(status_code=REJECTION_STATUS[type(error)], detail=str(error)) from error

    # 2. Create the row. The file is saved first, so a row never points at a missing file. If this step
    #    fails, the only damage is the stored file, so delete it.
    try:
        receipt = register_upload(
            db,
            user,
            original_filename=storage.clean_filename(file.filename),
            generated_filename=stored.generated_filename,
            file_hash=stored.file_hash,
        )
        db.commit()
    except Exception as error:
        db.rollback()
        storage.delete_stored_file(settings.upload_dir, stored.generated_filename)
        if isinstance(error, PermissionDenied):
            raise HTTPException(status_code=403, detail=str(error)) from error
        raise

    # 3. Background tasks run after the response is sent, so the commit above has happened by then and
    #    process_receipt (which opens its own session) can see the row.
    background_tasks.add_task(process_receipt, receipt.id, session_factory=session_factory)

    # 303 See Other: the browser follows with a GET, so refreshing the page does not upload again.
    # The receipt page itself is built in module 7.
    return RedirectResponse(f"/receipts/{receipt.id}", status_code=303)


@router.get("/receipts/{receipt_id}/file")
def download_receipt_file(
    receipt_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    receipt = db.get(Receipt, receipt_id)
    # A missing receipt and someone else's receipt both answer 404, so ids cannot be probed.
    if receipt is None or not (user.role == Role.MANAGER or receipt.owner_id == user.id):
        raise HTTPException(status_code=404, detail="Receipt not found.")

    path = settings.upload_dir / receipt.generated_filename
    if not path.is_file():
        raise HTTPException(status_code=404, detail="The receipt file is missing.")

    extension = path.suffix  # chosen by save_upload from the file's contents, never from user input
    return FileResponse(
        path,
        media_type=storage.MEDIA_TYPES[extension],
        # nosniff: the browser must use the type above and not guess one from the content.
        headers={"X-Content-Type-Options": "nosniff", "Cache-Control": "private"},
    )
