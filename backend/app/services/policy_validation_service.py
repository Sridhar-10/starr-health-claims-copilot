"""Validation of claim evidence against the SOAP member/policy record.

``validate_evidence_against_soap`` is pure: it takes the evidence package and
the SOAP fields and returns issues (same shape as the evidence issues).
``validate_claim_policy`` keeps the original ORM-facing signature and result
shape for existing callers.
"""

from datetime import date
from typing import Any

from app.models.claim import Claim
from app.models.policy import Policy
from app.services.claim_evidence_service import (
    SEVERITY_HIGH,
    SEVERITY_LOW,
    SEVERITY_MEDIUM,
    _issue,
    _source,
    build_claim_evidence,
    document_views_from_claim,
)
from app.services.document_fields import (
    edit_distance_at_most_one,
    LOW_CONFIDENCE_NAME_THRESHOLD,
    NAME_MATCH_THRESHOLD,
    name_similarity,
    normalize_policy_number,
)
from app.services.policy_rules_service import resolve_product_code

REQUIRED_SOAP_FIELDS = (
    "PolicyNumber",
    "Plan",
    "MemberName",
    "SumInsured",
    "FirstPolicyStartDate",
)


def normalize_text(value: Any) -> str:
    """Normalize text for reliable comparison (kept for existing callers)."""
    import re

    if value is None:
        return ""
    return re.sub(r"\s+", " ", str(value)).strip().casefold()


def normalize_date(value: Any) -> str:
    """Normalize date values to ISO format (kept for existing callers)."""
    if value is None:
        return ""
    if isinstance(value, date):
        return value.isoformat()
    return str(value).strip()[:10]


def _first_valid(observations: list[dict]) -> dict | None:
    return next((o for o in observations if o["valid"] and o["value"] is not None), None)


def validate_evidence_against_soap(
    evidence: dict,
    soap_policy: dict | None,
    claim_policy_number: str | None,
    admission_date: date | None,
) -> list[dict]:
    """Return issues from comparing documents with the SOAP member record."""
    if soap_policy is None:
        return [_issue("member_record_unavailable", SEVERITY_HIGH,
                       "The SOAP member/policy record could not be retrieved.")]

    issues: list[dict] = []
    fields = evidence["fields"]

    missing = [f for f in REQUIRED_SOAP_FIELDS if soap_policy.get(f) in (None, "")]
    if missing:
        issues.append(_issue("soap_fields_missing", SEVERITY_HIGH,
                             f"SOAP response is missing fields: {missing}"))

    # ---- policy number the claim was filed under vs SOAP
    soap_number = soap_policy.get("PolicyNumber")
    if (
        claim_policy_number and soap_number
        and normalize_policy_number(claim_policy_number) != normalize_policy_number(soap_number)
    ):
        issues.append(_issue("policy_number_soap_mismatch", SEVERITY_HIGH,
                             f"Claim policy number {claim_policy_number} differs from the SOAP "
                             f"policy number {soap_number}.", clause="7.4"))

    # ---- member name
    soap_name = soap_policy.get("MemberName")
    name_obs = [o for o in fields.get("patient_name", []) if o["valid"] and o["value"]]
    if soap_name and name_obs:
        for obs in name_obs:
            score = name_similarity(obs["value"], soap_name)
            if score >= NAME_MATCH_THRESHOLD:
                continue
            if score < LOW_CONFIDENCE_NAME_THRESHOLD:
                issues.append(_issue(
                    "patient_name_soap_mismatch", SEVERITY_HIGH,
                    f"Patient name {obs['value']!r} on {obs['filename']} does not match the "
                    f"SOAP member name {soap_name!r}.", [_source(obs)], clause="7.4"))
            else:
                issues.append(_issue(
                    "patient_name_soap_uncertain", SEVERITY_MEDIUM,
                    f"Patient name {obs['value']!r} on {obs['filename']} only partly matches "
                    f"the SOAP member name {soap_name!r} (similarity {score:.2f}).",
                    [_source(obs)]))

    # ---- member card vs SOAP
    card_plan = _first_valid([o for o in fields.get("plan", []) if o["document_type"] == "member_card"])
    soap_plan = (soap_policy.get("Plan") or "").strip().upper()
    if card_plan and soap_plan and card_plan["value"] != soap_plan:
        issues.append(_issue(
            "card_plan_mismatch", SEVERITY_HIGH,
            f"Member card shows plan {card_plan['raw']!r} but SOAP records plan {soap_plan}.",
            [_source(card_plan)], clause="7.4"))

    card_si = _first_valid(fields.get("sum_insured", []))
    try:
        soap_si = int(float(soap_policy.get("SumInsured")))
    except (TypeError, ValueError):
        soap_si = None
    if card_si and soap_si is not None and card_si["value"] != soap_si:
        issues.append(_issue(
            "card_sum_insured_mismatch", SEVERITY_HIGH,
            f"Member card shows sum insured {card_si['value']} but SOAP records {soap_si}.",
            [_source(card_si)], clause="7.4"))

    soap_dob = soap_policy.get("DateOfBirth")
    for obs in fields.get("date_of_birth", []):
        if not obs["valid"]:
            issues.append(_issue("unreadable_date_of_birth", SEVERITY_LOW,
                                 f"Date of birth on {obs['filename']} is unreadable ({obs['raw']!r}).",
                                 [_source(obs)]))
        elif soap_dob and obs["value"] != soap_dob[:10]:
            if edit_distance_at_most_one(obs["value"], soap_dob[:10]):
                issues.append(_issue(
                    "card_dob_ocr_variance", SEVERITY_LOW,
                    f"Member card date of birth {obs['value']} differs from SOAP "
                    f"{soap_dob[:10]} by one character; treated as OCR noise "
                    "(SOAP is used for age).", [_source(obs)]))
            else:
                issues.append(_issue(
                    "card_dob_mismatch", SEVERITY_HIGH,
                    f"Member card date of birth {obs['value']} differs from SOAP "
                    f"{soap_dob[:10]}.", [_source(obs)], clause="7.4"))

    # ---- age / sex on clinical documents vs SOAP
    if soap_dob and admission_date:
        try:
            dob = date.fromisoformat(soap_dob[:10])
            derived = admission_date.year - dob.year - (
                (admission_date.month, admission_date.day) < (dob.month, dob.day))
            for obs in fields.get("age", []):
                if obs["valid"] and abs(obs["value"] - derived) > 1:
                    issues.append(_issue(
                        "age_soap_mismatch", SEVERITY_MEDIUM,
                        f"{obs['filename']} states age {obs['value']} but the SOAP date of "
                        f"birth gives {derived} at admission.", [_source(obs)]))
        except ValueError:
            pass

    soap_gender = (soap_policy.get("Gender") or "").strip().upper()[:1]
    for obs in fields.get("sex", []):
        if obs["valid"] and soap_gender and obs["value"] != soap_gender:
            issues.append(_issue(
                "sex_soap_mismatch", SEVERITY_MEDIUM,
                f"{obs['filename']} states sex {obs['value']} but SOAP records {soap_gender}.",
                [_source(obs)]))

    return issues


def collect_document_fields(claim: Claim) -> dict:
    """Aggregate valid structured fields across a claim's documents."""
    evidence = build_claim_evidence(document_views_from_claim(claim))
    result = {}
    for name in ("patient_name", "policy_number", "admission_date",
                 "discharge_date", "diagnosis"):
        values = sorted({
            str(o["value"]) for o in evidence["fields"].get(name, [])
            if o["valid"] and o["value"] not in (None, "")
        })
        result[name] = values
    return result


def validate_claim_policy(claim: Claim, soap_policy: dict, db) -> dict:
    """Validate extracted claim evidence against SOAP policy data."""
    evidence = build_claim_evidence(
        document_views_from_claim(claim), claim.policy_number
    )

    admission = None
    values = {o["value"] for o in evidence["fields"].get("admission_date", []) if o["valid"]}
    if len(values) == 1:
        admission = date.fromisoformat(next(iter(values)))

    issues = list(evidence["issues"])
    issues.extend(
        validate_evidence_against_soap(
            evidence, soap_policy, claim.policy_number, admission
        )
    )

    product_code = None
    policy_record = None
    plan = (soap_policy or {}).get("Plan")

    if plan:
        try:
            product_code = resolve_product_code(plan)
            policy_record = (
                db.query(Policy).filter(Policy.policy_number == product_code).first()
            )
            if not policy_record:
                issues.append(_issue("policy_record_missing", SEVERITY_HIGH,
                                     f"No ingested policy found for SOAP plan: {plan}"))
        except ValueError as exc:
            issues.append(_issue("plan_unsupported", SEVERITY_HIGH, str(exc)))

    blocking = [i["message"] for i in issues if i["severity"] == SEVERITY_HIGH]

    return {
        "status": "ready" if not blocking else "review_required",
        "issues": blocking,
        "all_issues": issues,
        "evidence": collect_document_fields(claim),
        "soap_policy": {
            "policy_number": (soap_policy or {}).get("PolicyNumber"),
            "member_name": (soap_policy or {}).get("MemberName"),
            "plan": plan,
            "sum_insured": (soap_policy or {}).get("SumInsured"),
            "first_policy_start_date": (soap_policy or {}).get("FirstPolicyStartDate"),
        },
        "resolved_product_code": product_code,
        "policy_record_id": str(policy_record.id) if policy_record else None,
    }
