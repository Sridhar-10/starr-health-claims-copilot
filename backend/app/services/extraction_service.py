
from sqlalchemy.orm import Session

from app.models.document import ClaimDocument, Extraction
from app.services.document_extractor import extract_document_text
from app.services.structured_extraction_service import extract_structured_claim


def process_document_extraction(
    document: ClaimDocument,
    db: Session,
) -> Extraction:
    """Extract OCR text, structured claim fields, and persist the result."""

    document.processing_status = "processing"
    db.commit()

    try:
        result = extract_document_text(document.file_path)

        methods = {
            page["extraction_method"]
            for page in result["pages"]
            if page["text"].strip()
        }

        if len(methods) == 1:
            extraction_method = methods.pop()
        elif len(methods) > 1:
            extraction_method = "mixed"
        else:
            extraction_method = "none"

        # Extract structured claim fields from OCR text.
        structured_claim = extract_structured_claim(
            result["full_text"]
        )

        extraction_data = {
            "total_pages": result["total_pages"],
            "ocr_pages": result["ocr_pages"],
            "pages": result["pages"],
            "full_text": result["full_text"],
            "extracted_characters": len(result["full_text"]),
            "average_confidence": result["average_confidence"],
            "structured_claim": structured_claim.model_dump(mode="json"),
        }

        extraction = (
            db.query(Extraction)
            .filter(Extraction.document_id == document.id)
            .first()
        )

        if extraction:
            extraction.extracted_data = extraction_data
            extraction.extraction_method = extraction_method
            extraction.confidence_score = result["average_confidence"]
        else:
            extraction = Extraction(
                document_id=document.id,
                extracted_data=extraction_data,
                extraction_method=extraction_method,
                confidence_score=result["average_confidence"],
            )
            db.add(extraction)

        document.processing_status = "completed"

        db.commit()
        db.refresh(extraction)

        return extraction

    except Exception:
        db.rollback()

        document = db.get(ClaimDocument, document.id)

        if document:
            document.processing_status = "failed"
            db.commit()

        raise
