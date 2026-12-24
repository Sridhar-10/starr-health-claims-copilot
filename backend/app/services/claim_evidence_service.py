"""Claim evidence assembly.

Turns a claim's OCR'd documents into one traceable evidence package:

* every document is classified and de-duplicated;
* every field is kept as a list of *observations*, each carrying the document
  id, filename and source snippet it came from;
* cross-document inconsistencies become explicit ``issues`` (never silently
  resolved).

The functions here are pure (no DB, no network) and work on
:class:`DocumentView` objects; :func:`document_views_from_claim` adapts ORM
rows.
"""

from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Any

from app.services.bill_parser import extract_bill_line_items
from app.services.document_fields import (
    DOC_BILL,
    DOC_CARD,
    DOC_DISCHARGE,
    DOC_LAB,
    DOC_PRESCRIPTION,
    LOW_CONFIDENCE_NAME_THRESHOLD,
    NAME_MATCH_THRESHOLD,
    edit_distance_at_most_one,
    extract_document_fields,
    name_similarity,
)

SEVERITY_HIGH = "high"
SEVERITY_MEDIUM = "medium"
SEVERITY_LOW = "low"

# Documents policy clause 7.1 requires for every claim.
REQUIRED_DOCUMENT_TYPES = {
    DOC_BILL: "final bill",
    DOC_DISCHARGE: "discharge summary",
}

NAME_DOC_TYPES = (DOC_BILL, DOC_DISCHARGE, DOC_CARD, DOC_PRESCRIPTION, DOC_LAB)


@dataclass(frozen=True)
class DocumentView:
    document_id: str
    filename: str
    text: str
    sha256: str | None = None
    ocr_confidence: float | None = None


def document_views_from_claim(claim) -> list[DocumentView]:
    """Adapt ORM ``Claim.documents`` to :class:`DocumentView` objects."""
    views = []

    for document in sorted(claim.documents, key=lambda d: d.filename):
        extraction = document.extraction
        data = (extraction.extracted_data or {}) if extraction else {}

        views.append(
            DocumentView(
                document_id=str(document.id),
                filename=document.filename,
                text=data.get("full_text", "") or "",
                sha256=document.sha256,
                ocr_confidence=(
                    extraction.confidence_score if extraction else None
                ),
            )
        )

    return views


def jsonable(value: Any) -> Any:
    """Recursively convert Decimal/date values so they can be stored as JSON."""
    if isinstance(value, Decimal):
        return format(value, "f")
    if isinstance(value, (date,)):
        return value.isoformat()
    if isinstance(value, dict):
        return {str(k): jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [jsonable(v) for v in value]
    return value


def _issue(code, severity, message, evidence=None, clause=None) -> dict:
    return {
        "code": code,
        "severity": severity,
        "message": message,
        "clause": clause,
        "evidence": evidence or [],
    }


def _source(obs: dict) -> dict:
    return {
        "document_id": obs["document_id"],
        "filename": obs["filename"],
        "document_type": obs["document_type"],
        "field": obs["field"],
        "value": obs["raw"],
        "snippet": obs["snippet"],
    }


def _bill_signature(parsed: dict, fields: dict) -> tuple:
    return (
        parsed["total"],
        tuple(sorted((l["category"] or l["label"], l["amount"]) for l in parsed["lines"])),
        (fields.get("bill_number") or {}).get("value"),
    )


def _consensus(observations: list[dict]) -> tuple[Any, list[Any]]:
    """Return (value, distinct valid values) for a list of observations."""
    values = []
    for obs in observations:
        if obs["valid"] and obs["value"] not in values:
            values.append(obs["value"])
    return (values[0] if len(values) == 1 else None), values


def build_claim_evidence(
    documents: list[DocumentView],
    claim_policy_number: str | None = None,
) -> dict:
    issues: list[dict] = []
    doc_records: list[dict] = []
    fields: dict[str, list[dict]] = {}
    bills: list[dict] = []
    seen_hashes: dict[str, str] = {}

    for doc in documents:
        doc_type, extracted = extract_document_fields(doc.text)

        duplicate_of = None
        if doc.sha256:
            if doc.sha256 in seen_hashes:
                duplicate_of = seen_hashes[doc.sha256]
            else:
                seen_hashes[doc.sha256] = doc.document_id

        record = {
            "document_id": doc.document_id,
            "filename": doc.filename,
            "document_type": doc_type,
            "ocr_confidence": doc.ocr_confidence,
            "sha256": doc.sha256,
            "duplicate_of": duplicate_of,
        }
        doc_records.append(record)

        if duplicate_of:
            issues.append(
                _issue(
                    "duplicate_document",
                    SEVERITY_LOW,
                    f"{doc.filename} is byte-identical to another submitted document.",
                    [{"document_id": doc.document_id, "filename": doc.filename}],
                    clause="7.4",
                )
            )
            continue

        for field_name, obs in extracted.items():
            if obs is None:
                continue
            fields.setdefault(field_name, []).append(
                {
                    **obs,
                    "field": field_name,
                    "document_id": doc.document_id,
                    "filename": doc.filename,
                    "document_type": doc_type,
                }
            )

        if doc_type == DOC_BILL:
            parsed = extract_bill_line_items(doc.text)
            if parsed["total"] is not None or parsed["lines"]:
                bills.append(
                    {
                        "document_id": doc.document_id,
                        "filename": doc.filename,
                        "parsed": parsed,
                        "header": extracted,
                    }
                )

    types_present = {r["document_type"] for r in doc_records}

    # ---------------------------------------------------------------- bills
    distinct_bills: list[dict] = []
    for bill in bills:
        signature = _bill_signature(bill["parsed"], bill["header"])
        match = next(
            (b for b in distinct_bills if b["signature"] == signature), None
        )
        if match:
            match["duplicates"].append(bill["document_id"])
            issues.append(
                _issue(
                    "duplicate_bill_page",
                    SEVERITY_LOW,
                    f"{bill['filename']} repeats the content of {match['filename']}.",
                    [
                        {"document_id": bill["document_id"], "filename": bill["filename"]},
                        {"document_id": match["document_id"], "filename": match["filename"]},
                    ],
                )
            )
        else:
            distinct_bills.append({**bill, "signature": signature, "duplicates": []})

    bill = None

    if not distinct_bills:
        issues.append(
            _issue(
                "no_bill",
                SEVERITY_HIGH,
                "No final bill with a printed total was identified.",
                clause="7.1",
            )
        )
    elif len(distinct_bills) > 1:
        issues.append(
            _issue(
                "multiple_distinct_bills",
                SEVERITY_HIGH,
                "More than one distinct bill was submitted; they disagree.",
                [
                    {"document_id": b["document_id"], "filename": b["filename"],
                     "snippet": b["parsed"]["total_evidence"]}
                    for b in distinct_bills
                ],
                clause="7.4",
            )
        )
    else:
        bill = distinct_bills[0]
        parsed = bill["parsed"]
        src = [{"document_id": bill["document_id"], "filename": bill["filename"],
                "snippet": parsed["total_evidence"]}]

        if parsed["total"] is None:
            issues.append(_issue("bill_total_missing", SEVERITY_HIGH,
                                 "The bill's printed TOTAL could not be read.", src, "7.4"))
        elif not parsed["arithmetic_reconciled"]:
            issues.append(
                _issue(
                    "bill_total_mismatch",
                    SEVERITY_HIGH,
                    f"Bill total {parsed['total']} does not match its line items "
                    f"({parsed['subtotal']}); difference {parsed['difference']}.",
                    src,
                    "7.4",
                )
            )
        elif not parsed["exact_match"]:
            issues.append(
                _issue(
                    "bill_ocr_fraction_noise",
                    SEVERITY_LOW,
                    "Printed total differs from the line items by "
                    f"{parsed['difference']} (below the Rs 1 OCR tolerance).",
                    src,
                )
            )

        if parsed["unclassified"]:
            issues.append(
                _issue(
                    "bill_unrecognised_lines",
                    SEVERITY_HIGH,
                    "Bill rows with an unrecognised label: "
                    + ", ".join(repr(l["label"]) for l in parsed["unclassified"]),
                    [{"document_id": bill["document_id"], "filename": bill["filename"],
                      "snippet": l["evidence"]} for l in parsed["unclassified"]],
                )
            )
        if parsed["duplicate_categories"]:
            issues.append(
                _issue(
                    "bill_repeated_line_items",
                    SEVERITY_HIGH,
                    "The same expense category appears more than once: "
                    + ", ".join(parsed["duplicate_categories"]),
                    src,
                    "7.4",
                )
            )
        if parsed["multiple_totals"]:
            issues.append(_issue("bill_multiple_totals", SEVERITY_HIGH,
                                 "The bill shows more than one TOTAL row.", src, "7.4"))
        if parsed["paise_anomalies"]:
            issues.append(
                _issue(
                    "bill_paise_anomaly",
                    SEVERITY_LOW,
                    "Amounts with a non-zero fraction (likely OCR): "
                    + ", ".join(f"{a['label']} {a['printed']}" for a in parsed["paise_anomalies"]),
                    src,
                )
            )

    # ------------------------------------------------ required documents
    for doc_type, label in REQUIRED_DOCUMENT_TYPES.items():
        if doc_type not in types_present and not (doc_type == DOC_BILL and bills):
            issues.append(
                _issue(
                    f"missing_{doc_type}",
                    SEVERITY_HIGH,
                    f"No {label} was identified among the submitted documents.",
                    clause="7.1",
                )
            )

    for doc_type, label in (
        (DOC_CARD, "member ID card"),
        (DOC_PRESCRIPTION, "prescription"),
        (DOC_LAB, "investigation report"),
    ):
        if doc_type not in types_present:
            issues.append(
                _issue(f"missing_{doc_type}", SEVERITY_LOW,
                       f"No {label} was identified among the submitted documents.",
                       clause="7.1")
            )

    # --------------------------------------------------- cross-document
    issues.extend(_name_issues(fields.get("patient_name", [])))
    issues.extend(
        _policy_number_issues(fields.get("policy_number", []), claim_policy_number)
    )
    issues.extend(_date_issues(fields))
    issues.extend(_age_issues(fields))
    issues.extend(_diagnosis_issues(fields.get("diagnosis", [])))

    return {
        "documents": doc_records,
        "bill": bill,
        "fields": fields,
        "issues": issues,
        "status": (
            "review_required"
            if any(i["severity"] == SEVERITY_HIGH for i in issues)
            else "ready"
        ),
    }


# ---------------------------------------------------------------------------
# cross-document checks
# ---------------------------------------------------------------------------

def _name_issues(observations: list[dict]) -> list[dict]:
    issues: list[dict] = []
    usable = [o for o in observations if o["valid"] and o["value"]]

    if not usable:
        return [_issue("patient_name_missing", SEVERITY_HIGH,
                       "Patient name could not be read from any document.", clause="7.1")]

    # Reference = the name that most observations agree with.
    def agreement(candidate):
        return sum(
            name_similarity(candidate["value"], o["value"]) >= NAME_MATCH_THRESHOLD
            for o in usable
        )

    reference = max(usable, key=agreement)

    for obs in usable:
        score = name_similarity(reference["value"], obs["value"])
        if score >= NAME_MATCH_THRESHOLD:
            if obs["value"] != reference["value"] and score < 1.0:
                issues.append(_issue(
                    "patient_name_ocr_variance", SEVERITY_LOW,
                    f"Name {obs['value']!r} is read slightly differently from "
                    f"{reference['value']!r} (similarity {score:.2f}); treated as OCR noise.",
                    [_source(obs), _source(reference)]))
        elif score < LOW_CONFIDENCE_NAME_THRESHOLD:
            issues.append(_issue(
                "patient_name_conflict", SEVERITY_HIGH,
                f"Patient name {obs['value']!r} on {obs['filename']} differs from "
                f"{reference['value']!r} on {reference['filename']}.",
                [_source(obs), _source(reference)], clause="7.4"))
        else:
            issues.append(_issue(
                "patient_name_uncertain", SEVERITY_MEDIUM,
                f"Patient name {obs['value']!r} on {obs['filename']} only partly matches "
                f"{reference['value']!r} (similarity {score:.2f}).",
                [_source(obs), _source(reference)]))

    return issues


def _policy_number_issues(
    observations: list[dict],
    claim_policy_number: str | None = None,
) -> list[dict]:
    """Compare document policy numbers with the number the claim was filed under.

    The claim's number is what the SOAP lookup resolves, so it is the
    reference.  A one-character difference is OCR noise (low); anything
    further off is a genuine conflict (high); an unreadable token is only a
    quality note.
    """
    from app.services.document_fields import normalize_policy_number

    issues: list[dict] = []
    valid = [o for o in observations if o["valid"] and o["value"]]

    for obs in observations:
        if not obs["valid"]:
            issues.append(_issue(
                "unreadable_policy_number", SEVERITY_LOW,
                f"Policy number on {obs['filename']} is unreadable ({obs['raw']!r}).",
                [_source(obs)]))

    reference = (
        normalize_policy_number(claim_policy_number)
        if claim_policy_number
        else None
    )

    if reference is None:
        distinct = {o["value"] for o in valid}
        if len(distinct) > 1:
            issues.append(_issue(
                "policy_number_conflict", SEVERITY_HIGH,
                f"Conflicting policy numbers across documents: {sorted(distinct)}.",
                [_source(o) for o in valid], clause="7.4"))
        elif not valid:
            issues.append(_issue(
                "policy_number_missing", SEVERITY_MEDIUM,
                "Policy number could not be read from any document."))
        return issues

    if not valid:
        issues.append(_issue(
            "policy_number_missing", SEVERITY_MEDIUM,
            "Policy number could not be read from any document."))

    for obs in valid:
        if obs["value"] == reference:
            continue
        if edit_distance_at_most_one(obs["value"], reference):
            issues.append(_issue(
                "policy_number_ocr_variance", SEVERITY_LOW,
                f"Policy number {obs['value']} on {obs['filename']} differs by one "
                f"character from the claim's {reference}; treated as OCR noise.",
                [_source(obs)]))
        else:
            issues.append(_issue(
                "policy_number_conflict", SEVERITY_HIGH,
                f"Policy number {obs['value']} on {obs['filename']} does not match "
                f"the claim's policy number {reference}.",
                [_source(obs)], clause="7.4"))

    return issues


def _date_issues(fields: dict) -> list[dict]:
    issues: list[dict] = []
    resolved: dict[str, date | None] = {}

    for name, label in (("admission_date", "Admission date"),
                        ("discharge_date", "Discharge date")):
        observations = fields.get(name, [])
        value, distinct = _consensus(observations)

        for obs in observations:
            if not obs["valid"]:
                issues.append(_issue(
                    "unreadable_date", SEVERITY_LOW,
                    f"{label} on {obs['filename']} is unreadable ({obs['raw']!r}).",
                    [_source(obs)]))

        if not distinct:
            issues.append(_issue(f"{name}_missing", SEVERITY_HIGH,
                                 f"{label} could not be read from any document.",
                                 [_source(o) for o in observations], clause="7.1"))
        elif len(distinct) > 1:
            issues.append(_issue(f"{name}_conflict", SEVERITY_HIGH,
                                 f"Conflicting {label.lower()} values: {sorted(distinct)}.",
                                 [_source(o) for o in observations if o["valid"]],
                                 clause="7.4"))
        else:
            resolved[name] = date.fromisoformat(value)

    adm, dis = resolved.get("admission_date"), resolved.get("discharge_date")
    if adm and dis and dis < adm:
        issues.append(_issue(
            "discharge_before_admission", SEVERITY_HIGH,
            f"Discharge date {dis} is before admission date {adm}.",
            [_source(o) for o in fields.get("admission_date", []) + fields.get("discharge_date", [])
             if o["valid"]],
            clause="7.4"))

    return issues


def _age_issues(fields: dict) -> list[dict]:
    valid = [o for o in fields.get("age", []) if o["valid"]]
    ages = {o["value"] for o in valid}

    if len(ages) > 1:
        return [_issue("age_conflict", SEVERITY_MEDIUM,
                       f"Documents state different ages: {sorted(ages)}.",
                       [_source(o) for o in valid], clause="7.4")]
    return []


def _diagnosis_issues(observations: list[dict]) -> list[dict]:
    valid = [o for o in observations if o["valid"] and o["value"]]
    distinct = {" ".join(str(o["value"]).casefold().split()) for o in valid}

    if len(distinct) > 1:
        return [_issue("diagnosis_conflict", SEVERITY_HIGH,
                       f"Documents state different diagnoses: {sorted(distinct)}.",
                       [_source(o) for o in valid], clause="7.4")]
    if not valid:
        return [_issue("diagnosis_missing", SEVERITY_HIGH,
                       "Diagnosis could not be read from the discharge summary.",
                       clause="7.1")]
    return []


# ---------------------------------------------------------------------------
# backwards-compatible entry point
# ---------------------------------------------------------------------------

def get_claim_bill_evidence(claim) -> dict:
    """Bill-only view kept for existing callers/scripts."""
    evidence = build_claim_evidence(document_views_from_claim(claim))
    bill = evidence["bill"]
    bill_issues = [
        i for i in evidence["issues"]
        if i["code"].startswith(("bill_", "no_bill", "multiple_distinct_bills"))
        and i["severity"] == SEVERITY_HIGH
    ]

    if bill is None or bill_issues:
        return {
            "status": "review_required",
            "reason": (
                bill_issues[0]["message"] if bill_issues
                else "Expected exactly one identifiable bill document."
            ),
            "bill": (
                {"document_id": bill["document_id"], "filename": bill["filename"],
                 **bill["parsed"]} if bill else None
            ),
        }

    return {
        "status": "ready",
        "reason": None,
        "bill": {"document_id": bill["document_id"], "filename": bill["filename"],
                 **bill["parsed"]},
    }
