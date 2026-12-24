
import re

from app.schemas.extraction import ExtractedField, StructuredClaimExtraction


def _extract_field(text: str, patterns: list[str]) -> ExtractedField:
    for pattern in patterns:
        match = re.search(pattern, text, re.IGNORECASE | re.MULTILINE)

        if match:
            value = match.group(1).strip(" :|-\t")
            if value:
                return ExtractedField(
                    value=value,
                    evidence=match.group(0).strip(),
                    confidence=0.85,
                )

    return ExtractedField()


def extract_structured_claim(text: str) -> StructuredClaimExtraction:
    patient = _extract_field(
        text,
        [
            r"(?:Patient|Patient Name|Name)\s*:\s*([A-Za-z][A-Za-z .'-]*?)(?=\s+(?:Age|Age / Sex|Policy No|IP No|Collected|Date)\s*:|\s*[~|]|$)"
        ],
    )

    policy = _extract_field(
        text,
        [
            r"\b(STH[A-Z0-9]+)\b",
            r"Policy Number\s*:\s*([A-Z0-9/\-]+)",
        ],
    )

    diagnosis = _extract_field(
        text,
        [
            r"Diagnosis\s*:\s*(.+?)(?=\s+(?:Procedure|Treating doctor|Course in hospital)\s*:|$)"
        ],
    )

    admission = _extract_field(
        text,
        [
            r"(?:Date of Admission|Admission Date|Admitted|DOA)\s*:\s*([0-9]{4}-[0-9]{2}-[0-9]{2})"
        ],
    )

    discharge = _extract_field(
        text,
        [
            r"(?:Date of Discharge|Discharge Date|Discharged|DOD)\s*:\s*([0-9]{4}-[0-9]{2}-[0-9]{2})"
        ],
    )

    amount = _extract_field(
        text,
        [
            r"\bTOTAL\s*[:\-₹Rs. ]*\s*([0-9,]+(?:\.[0-9]{1,2})?)"
        ],
    )

    hospital = _extract_field(
        text,
        [
            r"^(.+?)\s*(?:\|\s*GSTIN|\s+DISCHARGE SUMMARY)"
        ],
    )

    return StructuredClaimExtraction(
        patient_name=patient,
        policy_number=policy,
        diagnosis=diagnosis,
        admission_date=admission,
        discharge_date=discharge,
        billed_amount=amount,
        hospital_name=hospital,
    )
