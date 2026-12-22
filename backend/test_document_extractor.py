from pathlib import Path

from app.services.document_extractor import extract_document_text


STORAGE_DIR = Path("../storage/claims")


for file_path in STORAGE_DIR.iterdir():
    if not file_path.is_file():
        continue

    print(f"\n{'=' * 60}")
    print(f"File: {file_path.name}")

    try:
        result = extract_document_text(str(file_path))

        print(f"Total pages: {result['total_pages']}")
        print(f"OCR pages: {result['ocr_pages']}")
        print(f"Extracted characters: {len(result['full_text'])}")
        print(f"Preview: {result['full_text'][:500]}")

    except Exception as error:
        print(f"Extraction failed: {error}")