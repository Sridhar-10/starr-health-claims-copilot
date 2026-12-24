"""Explainable fraud and document-quality flags.

Flags are *signals for an officer*, never verdicts: nothing here rejects a
claim.  High-severity flags route the claim to QUERY via the adjudication
engine; low/medium flags are recorded for the workbench.  Every flag carries
the source evidence it was derived from.
"""

import hashlib
from decimal import Decimal

from app.services.claim_evidence_service import SEVERITY_HIGH, SEVERITY_LOW, SEVERITY_MEDIUM

# Issue codes that indicate possible tampering / misrepresentation (7.4).
FRAUD_SIGNAL_CODES = {
    "bill_total_mismatch",
    "bill_repeated_line_items",
    "bill_multiple_totals",
    "multiple_distinct_bills",
    "patient_name_conflict",
    "patient_name_soap_mismatch",
    "policy_number_conflict",
    "policy_number_soap_mismatch",
    "admission_date_conflict",
    "discharge_date_conflict",
    "discharge_before_admission",
    "room_rent_arithmetic",
    "room_days_exceed_stay",
    "card_plan_mismatch",
    "card_sum_insured_mismatch",
    "card_dob_mismatch",
    "duplicate_claim_submission",
    "potential_duplicate_submission",
    "duplicate_document",
    "age_conflict",
}

# OCR thresholds mirror document_extractor (good >= 80, review >= 60).
OCR_REVIEW_THRESHOLD = 80.0
OCR_POOR_THRESHOLD = 60.0


def bill_fingerprint(bill: dict | None) -> str | None:
    """Stable fingerprint of a bill's content, robust to re-scanning.

    Built from the printed bill number, total and normalised line items, so
    the same bill submitted twice (different PDF bytes) matches.
    """
    if not bill:
        return None

    parsed = bill["parsed"]
    number = (bill.get("header", {}).get("bill_number") or {}).get("value")

    if not number or parsed["total"] is None:
        return None

    # Truncate to whole rupees: OCR fraction noise (``21,600.90`` for
    # ``21,600.00``) must not make a re-scanned bill look different.
    def rupees(value) -> int:
        return int(Decimal(value))

    lines = sorted(
        f"{l['category'] or l['label']}={rupees(l['amount'])}" for l in parsed["lines"]
    )
    payload = "|".join([str(number).strip().upper(), str(rupees(parsed["total"])), *lines])
    return hashlib.sha256(payload.encode()).hexdigest()


def flags_from_issues(issues: list[dict]) -> list[dict]:
    flags = []

    for issue in issues:
        code = issue["code"]
        category = (
            "fraud_signal" if code in FRAUD_SIGNAL_CODES
            else "document_quality" if code.startswith(("unreadable", "bill_paise", "bill_ocr", "patient_name_ocr", "policy_number_ocr"))
            else "data_quality"
        )

        # Absence of an optional supporting document is not a flag.
        if code in {"missing_lab_report", "missing_prescription", "missing_member_card"}:
            continue

        flags.append({
            "flag_type": code,
            "severity": issue["severity"],
            "description": issue["message"],
            "evidence": {
                "category": category,
                "clause": issue.get("clause"),
                "sources": issue.get("evidence", []),
            },
        })

    return flags


def ocr_quality_flags(documents: list[dict]) -> list[dict]:
    flags = []

    for doc in documents:
        confidence = doc.get("ocr_confidence")
        if confidence is None or doc.get("duplicate_of"):
            continue
        if confidence < OCR_POOR_THRESHOLD:
            severity, label = SEVERITY_MEDIUM, "poor"
        elif confidence < OCR_REVIEW_THRESHOLD:
            severity, label = SEVERITY_LOW, "needs review"
        else:
            continue

        flags.append({
            "flag_type": "low_ocr_confidence",
            "severity": severity,
            "description": (
                f"{doc['filename']} was read with {confidence:.1f}% average OCR confidence "
                f"({label}); extracted values from it carry more uncertainty."
            ),
            "evidence": {
                "category": "document_quality",
                "clause": None,
                "sources": [{"document_id": doc["document_id"], "filename": doc["filename"]}],
            },
        })

    return flags


def duplicate_submission_flags(
    fingerprint: str | None,
    original_claims: list[str],
    later_claims: list[str],
    bill: dict | None,
) -> list[dict]:
    """Flag the same bill appearing on another claim.

    ``original_claims`` were adjudicated before this one (this claim is the
    suspected duplicate -> high, routes to QUERY); ``later_claims`` arrived
    afterwards (informational for the original).
    """
    flags = []
    source = (
        [{"document_id": bill["document_id"], "filename": bill["filename"],
          "snippet": bill["parsed"]["total_evidence"]}] if bill else []
    )

    if original_claims:
        flags.append({
            "flag_type": "duplicate_claim_submission",
            "severity": SEVERITY_HIGH,
            "description": (
                "The same bill (identical bill number, total and line items) was already "
                f"submitted on claim(s) {', '.join(sorted(original_claims))}."
            ),
            "evidence": {"category": "fraud_signal", "clause": "7.4",
                         "fingerprint": fingerprint, "sources": source,
                         "other_claims": sorted(original_claims)},
        })

    if later_claims:
        flags.append({
            "flag_type": "potential_duplicate_submission",
            "severity": SEVERITY_MEDIUM,
            "description": (
                "This bill was later submitted again on claim(s) "
                f"{', '.join(sorted(later_claims))}."
            ),
            "evidence": {"category": "fraud_signal", "clause": "7.4",
                         "fingerprint": fingerprint, "sources": source,
                         "other_claims": sorted(later_claims)},
        })

    return flags


def issues_from_flags(flags: list[dict]) -> list[dict]:
    """Convert blocking flags back to engine issues (duplicate submission)."""
    return [
        {
            "code": f["flag_type"],
            "severity": f["severity"],
            "message": f["description"],
            "clause": f["evidence"].get("clause"),
            "evidence": f["evidence"].get("sources", []),
        }
        for f in flags
        if f["flag_type"] == "duplicate_claim_submission"
    ]
