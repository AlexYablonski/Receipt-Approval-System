"""Saving uploaded receipt files to disk. Knows nothing about the database or about who is uploading.

save_upload() checks the file, hashes it and stores it under a random name. The caller (the upload
router) then creates the database row and deletes the file again if that fails.

Only images are ever stored: a single-page PDF is converted to a PNG while it is saved (module 7), so the
page preview, the extractor and the stored file are all just images. The PDF itself is not kept; the hash
is of the bytes that were uploaded, so the same PDF uploaded twice is still seen as a duplicate.
"""

import hashlib
import os
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO

import pypdfium2 as pdfium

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
# There is no ".pdf": an uploaded PDF is converted to a PNG before it is stored.
MEDIA_TYPES = {".png": "image/png", ".jpg": "image/jpeg"}

MAX_FILENAME_LENGTH = 255

PDF_RENDER_DPI = 200  # a PDF page is 1/72 inch units; 200 dpi keeps small receipt print readable
MAX_RENDER_SIDE_PX = 4000  # the stored image's longest side never exceeds this, whatever the page size


class UploadRejected(Exception):
    """The upload cannot be accepted. The message is safe to show to the user."""


class EmptyFile(UploadRejected):
    pass


class UnsupportedFileType(UploadRejected):
    pass


class FileTooLarge(UploadRejected):
    pass


class UnreadablePdf(UploadRejected):
    pass


class MultiPagePdf(UploadRejected):
    pass


@dataclass(frozen=True)
class StoredFile:
    generated_filename: str  # name on disk inside the upload folder, e.g. "3f2a...c9.png"
    file_hash: str  # SHA-256 of the uploaded bytes (for a PDF: of the PDF), as hex
    size_bytes: int  # size of the uploaded bytes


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


def _pdf_to_png(pdf_path: Path, png_path: Path) -> None:
    """Render the only page of a PDF to a PNG file. Raises UnreadablePdf or MultiPagePdf."""
    unreadable = UnreadablePdf("The PDF could not be read. It may be damaged or password-protected.")
    try:
        pdf = pdfium.PdfDocument(pdf_path)
    except pdfium.PdfiumError as error:
        raise unreadable from error
    try:
        pages = len(pdf)
        if pages == 0:
            raise unreadable
        if pages > 1:
            raise MultiPagePdf(
                f"This PDF has {pages} pages, and only single-page PDFs are accepted. Open the PDF, choose "
                "Print, pick 'Save as PDF' (or 'Microsoft Print to PDF') as the printer, print only the "
                "page you need, and upload the new file."
            )
        page = pdf[0]
        try:
            width, height = page.get_size()  # in points
            if width <= 0 or height <= 0:
                raise unreadable
            scale = PDF_RENDER_DPI / 72
            longest_side = max(width, height) * scale
            if longest_side > MAX_RENDER_SIDE_PX:
                scale *= MAX_RENDER_SIDE_PX / longest_side
            page.render(scale=scale).to_pil().convert("RGB").save(png_path, format="PNG")
        except pdfium.PdfiumError as error:
            raise unreadable from error
        finally:
            page.close()
    finally:
        pdf.close()  # also releases the file, which matters on Windows before it is deleted


def save_upload(source: BinaryIO, upload_dir: Path, max_bytes: int) -> StoredFile:
    """Check, hash and store one uploaded file.

    Raises EmptyFile, UnsupportedFileType, FileTooLarge, UnreadablePdf or MultiPagePdf, and leaves nothing
    behind in that case. The upload is streamed to a temporary name in `upload_dir`, and the final file is
    renamed into place only when it is complete, so a half-written file never has its final name.
    os.replace is atomic: the file appears whole or not at all. A PDF is converted to a PNG first and the
    PDF is removed."""
    upload_dir.mkdir(parents=True, exist_ok=True)

    first_chunk = source.read(CHUNK_SIZE)
    if not first_chunk:
        raise EmptyFile("The file is empty.")
    extension = _detect_extension(first_chunk)
    if extension is None:
        raise UnsupportedFileType("Only JPEG, PNG and PDF files are accepted.")

    temp_path = upload_dir / f".{uuid.uuid4().hex}.tmp"
    converted_path = upload_dir / f".{uuid.uuid4().hex}.png.tmp"
    stored_extension = ".png" if extension == ".pdf" else extension
    final_name = f"{uuid.uuid4().hex}{stored_extension}"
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
        if extension == ".pdf":
            _pdf_to_png(temp_path, converted_path)
            os.replace(converted_path, upload_dir / final_name)
        else:
            os.replace(temp_path, upload_dir / final_name)
    except BaseException:
        # also covers shutdown signals; nothing is left half-written
        temp_path.unlink(missing_ok=True)
        converted_path.unlink(missing_ok=True)
        raise
    temp_path.unlink(missing_ok=True)  # a PDF original is not kept (for other types the rename moved it)
    return StoredFile(generated_filename=final_name, file_hash=digest.hexdigest(), size_bytes=size)


def delete_stored_file(upload_dir: Path, generated_filename: str) -> None:
    """Remove a stored file after the database step failed. A file that is already gone is fine."""
    (upload_dir / generated_filename).unlink(missing_ok=True)
