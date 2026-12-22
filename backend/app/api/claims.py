import hashlib
import uuid
from pathlib import Path
from uuid import UUID

import magic
from fastapi import (
    APIRouter,
    Depends,
    HTTPException,
    Query,
    UploadFile,
    File,
    status,
)
from sqlalchemy import select, func
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.models.claim import Claim
from app.models.document import ClaimDocument
from app.schemas.claim import (
    ClaimCreate,
    ClaimResponse,
    ClaimListResponse,
)
from app.schemas.document import (
    ClaimDocumentResponse,
    DocumentUploadResponse,
)

from app.services.extraction_service import process_document_extraction
from app.schemas.document import DocumentExtractionResponse

router = APIRouter(prefix="/claims", tags=["Claims"])



BASE_DIR = Path(__file__).resolve().parents[2]
STORAGE_DIR = BASE_DIR.parent / "storage" / "claims"

MAX_FILE_SIZE = 10 * 1024 * 1024

ALLOWED_MIME_TYPES = {
    "application/pdf": "pdf",
    "image/jpeg": "jpg",
    "image/png": "png",
}

def validate_document(content: bytes) -> str:
    mime_type = magic.from_buffer(content, mime=True)

    if mime_type not in ALLOWED_MIME_TYPES:
        raise HTTPException(
            status_code=415,
            detail="Only PDF, JPG, and PNG files are allowed",
        )

    if mime_type == "application/pdf":
        import pymupdf

        try:
            with pymupdf.open(stream=content, filetype="pdf") as pdf:
                if pdf.page_count == 0:
                    raise ValueError("Empty PDF")
        except Exception:
            raise HTTPException(
                status_code=400,
                detail="Invalid or corrupted PDF file",
            )

    return mime_type


@router.post(
    "",
    response_model=ClaimResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_claim(
    payload: ClaimCreate,
    db: Session = Depends(get_db),
):
    if (
        payload.admission_date
        and payload.discharge_date
        and payload.discharge_date < payload.admission_date
    ):
        raise HTTPException(
            status_code=422,
            detail="Discharge date cannot be before admission date",
        )

    claim = Claim(**payload.model_dump())

    db.add(claim)

    try:
        db.commit()
        db.refresh(claim)
    except IntegrityError:
        db.rollback()
        raise HTTPException(
            status_code=409,
            detail="Claim number already exists",
        )

    return claim


@router.get("", response_model=ClaimListResponse)
def list_claims(
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=20, ge=1, le=100),
    db: Session = Depends(get_db),
):
    total = db.scalar(
        select(func.count()).select_from(Claim)
    )

    claims = db.scalars(
        select(Claim)
        .order_by(Claim.created_at.desc())
        .offset(skip)
        .limit(limit)
    ).all()

    return {
        "total": total or 0,
        "items": claims,
    }


@router.get("/{claim_id}", response_model=ClaimResponse)
def get_claim(
    claim_id: UUID,
    db: Session = Depends(get_db),
):
    claim = db.get(Claim, claim_id)

    if not claim:
        raise HTTPException(
            status_code=404,
            detail="Claim not found",
        )

    return claim


@router.get(
    "/{claim_id}/documents",
    response_model=list[ClaimDocumentResponse],
)
def list_claim_documents(
    claim_id: UUID,
    db: Session = Depends(get_db),
):
    claim = db.get(Claim, claim_id)

    if not claim:
        raise HTTPException(
            status_code=404,
            detail="Claim not found",
        )

    return db.scalars(
        select(ClaimDocument)
        .where(ClaimDocument.claim_id == claim_id)
        .order_by(ClaimDocument.created_at.desc())
    ).all()


@router.post(
    "/{claim_id}/documents",
    response_model=DocumentUploadResponse,
    status_code=status.HTTP_201_CREATED,
)
async def upload_claim_document(
    claim_id: UUID,
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
):
    # 1. Verify that the claim exists
    claim = db.get(Claim, claim_id)

    if not claim:
        raise HTTPException(
            status_code=404,
            detail="Claim not found",
        )

    # 2. Validate filename
    if not file.filename:
        raise HTTPException(
            status_code=400,
            detail="Filename is required",
        )

    original_filename = Path(file.filename).name

    if len(original_filename) > 255:
        raise HTTPException(
            status_code=400,
            detail="Filename must not exceed 255 characters",
        )

    # 3. Read file in chunks and enforce size limit
    content = bytearray()

    while True:
        chunk = await file.read(1024 * 1024)

        if not chunk:
            break

        content.extend(chunk)

        if len(content) > MAX_FILE_SIZE:
            raise HTTPException(
                status_code=413,
                detail="File size must not exceed 10 MB",
            )

    if not content:
        raise HTTPException(
            status_code=400,
            detail="Uploaded file is empty",
        )

    content_bytes = bytes(content)

    # 4. Validate actual file content
    mime_type = validate_document(content_bytes)
    file_extension = ALLOWED_MIME_TYPES[mime_type]

    # 5. Calculate SHA-256
    file_hash = hashlib.sha256(content_bytes).hexdigest()

    # 6. Generate a safe storage filename
    document_id = uuid.uuid4()

    STORAGE_DIR.mkdir(parents=True, exist_ok=True)

    stored_filename = f"{document_id}.{file_extension}"
    file_path = STORAGE_DIR / stored_filename

    # 7. Save file
    try:
        with file_path.open("xb") as stored_file:
            stored_file.write(content_bytes)

        # 8. Save metadata in PostgreSQL
        document = ClaimDocument(
            id=document_id,
            claim_id=claim_id,
            filename=original_filename,
            file_path=str(file_path),
            document_type=file_extension,
            sha256=file_hash,
            mime_type=mime_type,
            processing_status="pending",
        )

        db.add(document)
        db.commit()
        db.refresh(document)

    except Exception:
        db.rollback()

        if file_path.exists():
            file_path.unlink()

        raise HTTPException(
            status_code=500,
            detail="Failed to store uploaded document",
        )

    finally:
        await file.close()

    return DocumentUploadResponse(
        id=document.id,
        claim_id=document.claim_id,
        filename=document.filename,
        file_type=document.mime_type,
        file_size=len(content_bytes),
        sha256=document.sha256,
        processing_status=document.processing_status,
        created_at=document.created_at,
    )



@router.post(
    "/{claim_id}/documents/{document_id}/extract",
    response_model=DocumentExtractionResponse,
)
def extract_claim_document(
    claim_id: UUID,
    document_id: UUID,
    db: Session = Depends(get_db),
):
    document = db.get(ClaimDocument, document_id)

    if not document or document.claim_id != claim_id:
        raise HTTPException(
            status_code=404,
            detail="Document not found for this claim",
        )

    try:
        extraction = process_document_extraction(document, db)

    except Exception:
        raise HTTPException(
            status_code=500,
            detail="Document text extraction failed",
        )

    extracted_data = extraction.extracted_data

    return DocumentExtractionResponse(
        document_id=document.id,
        total_pages=extracted_data["total_pages"],
        ocr_pages=extracted_data["ocr_pages"],
        extracted_characters=extracted_data["extracted_characters"],
        full_text=extracted_data["full_text"],
        pages=extracted_data["pages"],
        processing_status=document.processing_status,
    )
