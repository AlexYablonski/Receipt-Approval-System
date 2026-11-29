"""Tests for services/storage.py: type detection, hashing, size limit, naming and cleanup.
No database or web app is involved; files go to pytest's temporary folder."""

import hashlib
import io
import re

import pytest

from app.services.storage import (
    CHUNK_SIZE,
    EmptyFile,
    FileTooLarge,
    UnsupportedFileType,
    clean_filename,
    delete_stored_file,
    save_upload,
)

PNG = b"\x89PNG\r\n\x1a\n" + b"fake image bytes"
PDF = b"%PDF-1.7\nfake pdf bytes"
JPEG = b"\xff\xd8\xff\xe0" + b"fake jpeg bytes"
LARGE_PDF = b"%PDF-1.7\n" + bytes(range(256)) * 1000  # about 256 KB, several chunks


def names_in(folder):
    return sorted(path.name for path in folder.iterdir())


class BrokenSource(io.BytesIO):
    """Delivers the first chunk, then fails, like a dropped connection."""

    def __init__(self, first: bytes):
        super().__init__(first)
        self.reads = 0

    def read(self, size=-1):
        self.reads += 1
        if self.reads > 1:
            raise OSError("connection lost")
        return super().read(size)


@pytest.mark.parametrize("content, extension", [(PNG, ".png"), (PDF, ".pdf"), (JPEG, ".jpg")])
def test_supported_types_are_stored_under_a_generated_name(tmp_path, content, extension):
    stored = save_upload(io.BytesIO(content), tmp_path, max_bytes=1000)

    assert re.fullmatch(r"[0-9a-f]{32}" + re.escape(extension), stored.generated_filename)
    assert (tmp_path / stored.generated_filename).read_bytes() == content
    assert stored.file_hash == hashlib.sha256(content).hexdigest()
    assert stored.size_bytes == len(content)
    assert names_in(tmp_path) == [stored.generated_filename]  # no temporary file left behind


def test_a_file_larger_than_one_chunk_is_stored_and_hashed_intact(tmp_path):
    assert len(LARGE_PDF) > 3 * CHUNK_SIZE
    stored = save_upload(io.BytesIO(LARGE_PDF), tmp_path, max_bytes=len(LARGE_PDF))

    assert (tmp_path / stored.generated_filename).read_bytes() == LARGE_PDF
    assert stored.file_hash == hashlib.sha256(LARGE_PDF).hexdigest()
    assert stored.size_bytes == len(LARGE_PDF)


def test_the_same_bytes_uploaded_twice_get_different_names(tmp_path):
    first = save_upload(io.BytesIO(PNG), tmp_path, max_bytes=1000)
    second = save_upload(io.BytesIO(PNG), tmp_path, max_bytes=1000)

    assert first.generated_filename != second.generated_filename
    assert first.file_hash == second.file_hash  # duplicates are still recognizable by hash
    assert len(names_in(tmp_path)) == 2


def test_the_upload_folder_is_created_if_missing(tmp_path):
    folder = tmp_path / "data" / "uploads"
    stored = save_upload(io.BytesIO(PNG), folder, max_bytes=1000)

    assert (folder / stored.generated_filename).is_file()


@pytest.mark.parametrize(
    "content",
    [
        b"just some text",
        b"GIF89a" + b"x" * 20,
        b"RIFF\x00\x00\x00\x00WEBPVP8 ",
        b"PK\x03\x04" + b"x" * 20,
        b"\x00" * 20,
        b" %PDF-1.7\n",  # the start of the file must match exactly; leading bytes are refused
        b"<html><script>alert(1)</script></html>",
    ],
)
def test_other_content_is_refused_and_nothing_is_written(tmp_path, content):
    with pytest.raises(UnsupportedFileType):
        save_upload(io.BytesIO(content), tmp_path, max_bytes=1000)

    assert names_in(tmp_path) == []


def test_an_empty_file_is_refused(tmp_path):
    with pytest.raises(EmptyFile):
        save_upload(io.BytesIO(b""), tmp_path, max_bytes=1000)

    assert names_in(tmp_path) == []


def test_a_file_exactly_at_the_limit_is_accepted(tmp_path):
    stored = save_upload(io.BytesIO(PNG), tmp_path, max_bytes=len(PNG))

    assert stored.size_bytes == len(PNG)


def test_a_file_one_byte_over_the_limit_is_refused_and_nothing_is_left(tmp_path):
    with pytest.raises(FileTooLarge):
        save_upload(io.BytesIO(PNG), tmp_path, max_bytes=len(PNG) - 1)

    assert names_in(tmp_path) == []


def test_a_file_that_goes_over_the_limit_after_several_chunks_leaves_nothing(tmp_path):
    # Part of the file is already written when the limit is hit; the temporary file must be removed.
    with pytest.raises(FileTooLarge):
        save_upload(io.BytesIO(LARGE_PDF), tmp_path, max_bytes=2 * CHUNK_SIZE)

    assert names_in(tmp_path) == []


def test_a_failure_while_reading_leaves_nothing_behind(tmp_path):
    with pytest.raises(OSError):
        save_upload(BrokenSource(PNG), tmp_path, max_bytes=1000)

    assert names_in(tmp_path) == []


@pytest.mark.parametrize(
    "given, expected",
    [
        ("lunch.pdf", "lunch.pdf"),
        ("C:\\fakepath\\lunch.pdf", "lunch.pdf"),
        ("../../etc/passwd", "passwd"),
        ("a/b/c.png", "c.png"),
        ("tab\tand\nnewline.pdf", "tabandnewline.pdf"),
        ("  spaced.png  ", "spaced.png"),
        ("café €12.jpg", "café €12.jpg"),
        ("", "receipt"),
        (None, "receipt"),
        ("   ", "receipt"),
        ("folder/", "receipt"),
    ],
)
def test_clean_filename(given, expected):
    assert clean_filename(given) == expected


def test_clean_filename_limits_the_length():
    assert len(clean_filename("x" * 1000 + ".pdf")) == 255


def test_delete_stored_file_removes_it_and_ignores_a_missing_one(tmp_path):
    stored = save_upload(io.BytesIO(PNG), tmp_path, max_bytes=1000)

    delete_stored_file(tmp_path, stored.generated_filename)
    delete_stored_file(tmp_path, stored.generated_filename)  # already gone: no error

    assert names_in(tmp_path) == []
