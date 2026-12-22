from pathlib import Path

from app.services.document_extractor import extract_document_text


STORAGE_DIR = Path("../storage/claims")

for file_path in STORAGE_DIR.iterdir():
    if file_path.suffix.lower() not in {".jpg", ".jpeg", ".png"}:
        continue

    result = extract_document_text(str(file_path))

    print("\n" + "=" * 60)
    print(f"File: {file_path.name}")
    print(f"Average confidence: {result['average_confidence']}")

    metrics = result["pages"][0]["ocr_metrics"]

    print(f"Total words: {metrics['total_words']}")
    print(f"Low-confidence words: {metrics['low_confidence_words']}")
    print(f"Quality status: {metrics['quality_status']}")
    print(f"Extracted text: {result['full_text'][:300]}")