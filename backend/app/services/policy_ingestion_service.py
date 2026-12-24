from pathlib import Path

import pymupdf
from sqlalchemy.orm import Session

from app.models.policy import Policy
from app.schemas.policy import PolicyCreate


def extract_policy_text(pdf_path: str) -> str:
    path = Path(pdf_path)

    if not path.exists():
        raise FileNotFoundError(f"Policy PDF not found: {pdf_path}")

    if path.suffix.lower() != ".pdf":
        raise ValueError("Only PDF policy documents are supported")

    with pymupdf.open(path) as document:
        pages = [page.get_text() for page in document]

    text = "\n".join(
        f"--- Page {index + 1} ---\n{page_text}"
        for index, page_text in enumerate(pages)
    ).strip()

    if not text:
        raise ValueError("No readable text found in policy PDF")

    return text


def ingest_policy(
    db: Session,
    policy_data: PolicyCreate,
) -> Policy:
    pdf_path = policy_data.policy_wording_file

    if not pdf_path:
        raise ValueError("Policy wording PDF path is required")

    extracted_text = extract_policy_text(pdf_path)

    existing_policy = (
        db.query(Policy)
        .filter(
            Policy.policy_number == policy_data.policy_number,
            Policy.version == policy_data.version,
        )
        .first()
    )

    if existing_policy:
        raise ValueError(
            f"Policy already exists: {policy_data.policy_number} "
            f"version {policy_data.version}"
        )

    rules = {
        **policy_data.rules,
        "source": {
            "filename": Path(pdf_path).name,
            "uin": policy_data.uin,
            "extraction_method": "pymupdf",
        },
        "full_text": extracted_text,
    }

    policy = Policy(
        policy_number=policy_data.policy_number,
        uin=policy_data.uin,
        version=policy_data.version,
        policy_name=policy_data.policy_name,
        policy_wording_file=pdf_path,
        rules=rules,
    )

    try:
        db.add(policy)
        db.commit()
        db.refresh(policy)
        return policy
    except Exception:
        db.rollback()
        raise