
import io
from pathlib import Path

import pymupdf
import pytesseract
from PIL import Image
from pytesseract import Output


def extract_ocr_data(image: Image.Image) -> dict:
    """Extract text and calculate word-level OCR confidence."""

    data = pytesseract.image_to_data(
        image,
        lang="eng",
        output_type=Output.DICT,
    )

    words = []
    confidences = []
    low_confidence_words = 0

    for index, word in enumerate(data["text"]):
        word = word.strip()

        if not word:
            continue

        try:
            confidence = float(data["conf"][index])
        except (ValueError, TypeError):
            continue

        if confidence < 0:
            continue

        words.append(word)
        confidences.append(confidence)

        if confidence < 60:
            low_confidence_words += 1

    total_words = len(words)

    average_confidence = (
        round(sum(confidences) / total_words, 2)
        if total_words
        else 0.0
    )

    if average_confidence >= 80:
        quality_status = "good"
    elif average_confidence >= 60:
        quality_status = "review_required"
    else:
        quality_status = "poor"

    return {
        "text": " ".join(words),
        "average_confidence": average_confidence,
        "total_words": total_words,
        "low_confidence_words": low_confidence_words,
        "quality_status": quality_status,
    }


def extract_text_from_pdf(file_path: str) -> dict:
    """Extract text from a PDF, using OCR for scanned pages."""

    extracted_pages = []
    total_pages = 0
    ocr_pages = 0
    page_confidences = []

    with pymupdf.open(file_path) as pdf:
        total_pages = pdf.page_count

        for page_number, page in enumerate(pdf):
            text = page.get_text("text").strip()
            extraction_method = "embedded_text"
            ocr_metrics = None

            if not text:
                pixmap = page.get_pixmap(
                    matrix=pymupdf.Matrix(2, 2),
                    alpha=False,
                )

                image = Image.open(
                    io.BytesIO(pixmap.tobytes("png"))
                )

                ocr_metrics = extract_ocr_data(image)
                text = ocr_metrics["text"]
                extraction_method = "ocr"
                ocr_pages += 1
                page_confidences.append(
                    ocr_metrics["average_confidence"]
                )

            extracted_pages.append({
                "page_number": page_number + 1,
                "text": text,
                "extraction_method": extraction_method,
                "ocr_metrics": ocr_metrics,
            })

    full_text = "\n\n".join(
        page["text"] for page in extracted_pages
    )

    return {
        "total_pages": total_pages,
        "ocr_pages": ocr_pages,
        "pages": extracted_pages,
        "full_text": full_text,
        "average_confidence": (
            round(sum(page_confidences) / len(page_confidences), 2)
            if page_confidences else None
        ),
    }


def extract_text_from_image(file_path: str) -> dict:
    """Extract text from a JPG or PNG image using OCR."""

    image = Image.open(file_path).convert("RGB")
    ocr_result = extract_ocr_data(image)

    return {
        "total_pages": 1,
        "ocr_pages": 1,
        "pages": [
            {
                "page_number": 1,
                "text": ocr_result["text"],
                "extraction_method": "ocr",
                "ocr_metrics": {
                    "average_confidence": ocr_result["average_confidence"],
                    "total_words": ocr_result["total_words"],
                    "low_confidence_words": ocr_result["low_confidence_words"],
                    "quality_status": ocr_result["quality_status"],
                },
            }
        ],
        "full_text": ocr_result["text"],
        "average_confidence": ocr_result["average_confidence"],
    }


def extract_document_text(file_path: str) -> dict:
    """Choose the appropriate extraction method."""

    path = Path(file_path)

    if not path.exists():
        raise FileNotFoundError(
            f"Document not found: {path.name}"
        )

    extension = path.suffix.lower()

    if extension == ".pdf":
        return extract_text_from_pdf(str(path))

    if extension in {".jpg", ".jpeg", ".png"}:
        return extract_text_from_image(str(path))

    raise ValueError("Unsupported document format")
