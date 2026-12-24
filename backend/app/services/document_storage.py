"""Validated storage of claim documents (shared by upload and download paths)."""

import hashlib
import uuid
from pathlib import Path

import magic
from sqlalchemy.orm import Session

from app.core.config import settings
from app.models.claim import Claim
from app.models.document import ClaimDocument

MAX_FILE_SIZE = 10 * 1024 * 1024

ALLOWED_MIME_TYPES = {
    "application/pdf": "pdf",
    "image/jpeg": "jpg",
    "image/png": "png",
}

DEFAULT_STORAGE_DIR = Path(__file__).resolve().parents[3] / "storage" / "claims"


class DocumentRejected(Exception):
    """The content is not an acceptable claim document."""

    def __init__(self, status_code: int, detail: str):
        self.status_code = status_code
        self.detail = detail
        super().__init__(detail)


def storage_dir() -> Path:
    return Path(settings.storage_dir) if settings.storage_dir else DEFAULT_STORAGE_DIR


def sniff_document(content: bytes) -> str:
    """Return the MIME type of ``content`` or raise :class:`DocumentRejected`."""
    mime_type = magic.from_buffer(content, mime=True)

    if mime_type not in ALLOWED_MIME_TYPES:
        raise DocumentRejected(415, "Only PDF, JPG, and PNG files are allowed")

    if mime_type == "application/pdf":
        import pymupdf

        try:
            with pymupdf.open(stream=content, filetype="pdf") as pdf:
                if pdf.page_count == 0:
                    raise ValueError("Empty PDF")
        except Exception:
            raise DocumentRejected(400, "Invalid or corrupted PDF file")

    return mime_type


def store_document(
    db: Session,
    claim: Claim,
    filename: str,
    content: bytes,
) -> ClaimDocument:
    """Validate, hash and store ``content``; create the ClaimDocument row."""
    if not content:
        raise DocumentRejected(400, "Uploaded file is empty")
    if len(content) > MAX_FILE_SIZE:
        raise DocumentRejected(413, "File size must not exceed 10 MB")

    mime_type = sniff_document(content)
    extension = ALLOWED_MIME_TYPES[mime_type]

    document_id = uuid.uuid4()
    directory = storage_dir()
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{document_id}.{extension}"

    try:
        with path.open("xb") as handle:
            handle.write(content)

        document = ClaimDocument(
            id=document_id,
            claim_id=claim.id,
            filename=Path(filename).name[:255] or f"{document_id}.{extension}",
            file_path=str(path),
            document_type=extension,
            sha256=hashlib.sha256(content).hexdigest(),
            mime_type=mime_type,
            processing_status="pending",
        )
        db.add(document)
        db.commit()
        db.refresh(document)
        return document
    except Exception:
        db.rollback()
        if path.exists():
            path.unlink()
        raise
