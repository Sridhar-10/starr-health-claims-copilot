from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict


class ClaimDocumentResponse(BaseModel):
    id: UUID
    claim_id: UUID
    filename: str
    document_type: str | None
    sha256: str | None
    mime_type: str | None
    processing_status: str
    created_at: datetime

    model_config = ConfigDict(from_attributes=True)


class DocumentUploadResponse(BaseModel):
    id: UUID
    claim_id: UUID
    filename: str
    file_type: str
    file_size: int
    sha256: str
    processing_status: str
    created_at: datetime

class ExtractedPageResponse(BaseModel):
    page_number: int
    text: str
    extraction_method: str


class DocumentExtractionResponse(BaseModel):
    document_id: UUID
    total_pages: int
    ocr_pages: int
    extracted_characters: int
    full_text: str
    pages: list[ExtractedPageResponse]
    processing_status: str