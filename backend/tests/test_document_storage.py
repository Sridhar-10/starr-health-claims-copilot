from pathlib import Path

import pytest

from app.models.claim import Claim
from app.services.document_storage import (
    MAX_FILE_SIZE, DocumentRejected, sniff_document, storage_dir, store_document,
)

from .scenario import pdf_with_text, png_bytes


@pytest.fixture()
def claim(db_session):
    claim = Claim(claim_number="CLM-S", policy_number="STH2400074")
    db_session.add(claim)
    db_session.commit()
    return claim


def test_pdf_and_png_are_accepted():
    assert sniff_document(pdf_with_text("hello")) == "application/pdf"
    assert sniff_document(png_bytes()) == "image/png"


@pytest.mark.parametrize("content,status", [
    (b"plain text, not a document", 415),
    (b"MZ\x90\x00 executable-ish bytes" * 10, 415),
    (b"<html><script>alert(1)</script></html>", 415),
    (b"%PDF-1.4\nthis is not really a pdf", 400),     # right magic, corrupt body
])
def test_other_content_is_refused(content, status):
    with pytest.raises(DocumentRejected) as caught:
        sniff_document(content)
    assert caught.value.status_code == status


def test_the_extension_comes_from_the_content_not_the_filename(db_session, claim):
    doc = store_document(db_session, claim, "../../etc/passwd.exe", pdf_with_text("x"))

    assert doc.filename == "passwd.exe"                     # directory part dropped
    assert doc.file_path.endswith(".pdf")
    assert Path(doc.file_path).parent == storage_dir()
    assert doc.mime_type == "application/pdf" and len(doc.sha256) == 64
    assert Path(doc.file_path).read_bytes().startswith(b"%PDF")


def test_empty_and_oversize_uploads_are_refused(db_session, claim):
    with pytest.raises(DocumentRejected) as empty:
        store_document(db_session, claim, "a.pdf", b"")
    assert empty.value.status_code == 400

    with pytest.raises(DocumentRejected) as big:
        store_document(db_session, claim, "a.pdf", b"%PDF" + b"0" * MAX_FILE_SIZE)
    assert big.value.status_code == 413


def test_refused_content_is_not_written_to_disk(db_session, claim):
    before = set(storage_dir().glob("*")) if storage_dir().exists() else set()
    with pytest.raises(DocumentRejected):
        store_document(db_session, claim, "a.txt", b"not a document")
    after = set(storage_dir().glob("*")) if storage_dir().exists() else set()
    assert before == after
