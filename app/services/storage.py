"""Saving uploaded receipt files to disk. Knows nothing about the database or about who is uploading.

save_upload() checks the file, hashes it and stores it under a random name. The caller (the upload
router) then creates the database row and deletes the file again if that fails.
"""

import hashlib
import os
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO

CHUNK_SIZE = 64 * 1024  # read and hash the upload this many bytes at a time, never all at once

# What a file must start with ("magic bytes"). The browser's Content-Type header and the file name are
# both supplied by the user, so they are never trusted. This only proves the start of the file looks
# right; a damaged file still gets through and fails later, in the extractor.
SIGNATURES: tuple[tuple[bytes, str], ...] = (
    (b"%PDF-", ".pdf"),
    (b"\x89PNG\r\n\x1a\n", ".png"),
    (b"\xff\xd8\xff", ".jpg"),
)

# Used when serving a stored file back. Keyed by the extension we chose, never by a user-supplied name.
MEDIA_TYPES = {".pdf": "application/pdf", ".png": "image/png", ".jpg": "image/jpeg"}

MAX_FILENAME_LENGTH = 255


class UploadRejected(Exception):
    """The upload cannot be accepted. The message is safe to show to the user."""


class EmptyFile(UploadRejected):
    pass


class UnsupportedFileType(UploadRejected):
    pass


class FileTooLarge(UploadRejected):
    pass


@dataclass(frozen=True)
class StoredFile:
    generated_filename: str  # name on disk inside the upload folder, e.g. "3f2a...c9.pdf"
    file_hash: str  # SHA-256 of the file's bytes, as hex
    size_bytes: int


def clean_filename(name: str | None) -> str:
    """Make a user-supplied file name safe to store and show. It is display-only: the file on disk gets
    a generated name. Drops any folder part (some browsers send C:\\fakepath\\x.pdf) and non-printable
    characters, and limits the length."""
    if not name:
        return "receipt"
    name = name.replace("\\", "/").rsplit("/", 1)[-1]
    name = "".join(ch for ch in name if ch.isprintable()).strip()
    return name[:MAX_FILENAME_LENGTH] or "receipt"


def _detect_extension(start: bytes) -> str | None:
    for signature, extension in SIGNATURES:
        if start.startswith(signature):
            return extension
    return None


def save_upload(source: BinaryIO, upload_dir: Path, max_bytes: int) -> StoredFile:
    """Check, hash and store one uploaded file.

    Raises EmptyFile, UnsupportedFileType or FileTooLarge, and leaves nothing behind in that case. The
    file is streamed to a temporary name in `upload_dir` and renamed only when it is complete, so a
    half-written file never has its final name. os.replace is atomic: the file appears whole or not at all."""
    upload_dir.mkdir(parents=True, exist_ok=True)

    first_chunk = source.read(CHUNK_SIZE)
    if not first_chunk:
        raise EmptyFile("The file is empty.")
    extension = _detect_extension(first_chunk)
    if extension is None:
        raise UnsupportedFileType("Only JPEG, PNG and PDF files are accepted.")

    temp_path = upload_dir / f".{uuid.uuid4().hex}.tmp"
    final_name = f"{uuid.uuid4().hex}{extension}"
    digest = hashlib.sha256()
    size = 0
    try:
        with temp_path.open("xb") as out:
            chunk = first_chunk
            while chunk:
                size += len(chunk)
                if size > max_bytes:
                    raise FileTooLarge(f"The file is too large. The limit is {max_bytes / 1024**2:g} MB.")
                digest.update(chunk)
                out.write(chunk)
                chunk = source.read(CHUNK_SIZE)
        os.replace(temp_path, upload_dir / final_name)
    except BaseException:
        temp_path.unlink(missing_ok=True)  # also covers shutdown signals; nothing is left half-written
        raise
    return StoredFile(generated_filename=final_name, file_hash=digest.hexdigest(), size_bytes=size)


def delete_stored_file(upload_dir: Path, generated_filename: str) -> None:
    """Remove a stored file after the database step failed. A file that is already gone is fine."""
    (upload_dir / generated_filename).unlink(missing_ok=True)
