"""Pure adjudication pipeline.

documents + SOAP member record + policy rules  ->  result, evidence, flags.

No database or network access: the DB-backed service, the evaluation
endpoint and offline corpus runs all call this one function, so they cannot
drift apart.
"""

from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from app.schemas.adjudication import AdjudicationResult, EvidenceRef
from app.services.adjudication_engine import (
    AdjudicationInputs,
    EngineConfig,
    adjudicate,
)
from app.services.claim_evidence_service import (
    SEVERITY_HIGH,
    DocumentView,
    _issue,
    build_claim_evidence,
)
from app.services.fraud_service import flags_from_issues, ocr_quality_flags
from app.services.policy_rules_service import resolve_product_code
from app.services.policy_validation_service import validate_evidence_against_soap


@dataclass(frozen=True)
class PolicyContext:
    product_code: str
    rules: dict            # structured_rules
    wording: str
    policy_id: str | None = None


def consensus_value(evidence: dict, field: str):
    """Single agreed valid value for ``field`` or ``None``."""
    values = []
    for obs in evidence["fields"].get(field, []):
        if obs["valid"] and obs["value"] is not None and obs["value"] not in values:
            values.append(obs["value"])
    return values[0] if len(values) == 1 else None


def first_observation(evidence: dict, field: str) -> dict | None:
    return next(
        (o for o in evidence["fields"].get(field, []) if o["valid"] and o["value"] is not None),
        None,
    )


def _as_date(value) -> date | None:
    try:
        return date.fromisoformat(value) if value else None
    except ValueError:
        return None


def assess_claim(
    *,
    claim_number: str | None,
    claim_policy_number: str | None,
    documents: list[DocumentView],
    soap_policy: dict | None,
    policies: dict[str, PolicyContext],
    prior_utilisation: Decimal | None = None,
    network_declared: bool | None = None,
    extra_issues: list[dict] | None = None,
    extra_flags: list[dict] | None = None,
    config: EngineConfig | None = None,
) -> dict:
    evidence = build_claim_evidence(documents, claim_policy_number)

    admission = _as_date(consensus_value(evidence, "admission_date"))
    discharge = _as_date(consensus_value(evidence, "discharge_date"))

    issues = list(evidence["issues"])
    issues += validate_evidence_against_soap(
        evidence, soap_policy, claim_policy_number, admission
    )
    issues += list(extra_issues or [])

    context = None
    plan = (soap_policy or {}).get("Plan")
    if soap_policy is not None:
        if not plan:
            issues.append(_issue("plan_missing", SEVERITY_HIGH,
                                 "SOAP record has no plan; the product cannot be resolved."))
        else:
            try:
                product_code = resolve_product_code(plan)
                context = policies.get(product_code)
                if context is None:
                    issues.append(_issue("policy_record_missing", SEVERITY_HIGH,
                                         f"No ingested policy wording/rules for {product_code}."))
            except ValueError as exc:
                issues.append(_issue("plan_unsupported", SEVERITY_HIGH, str(exc)))

    diagnosis_obs = first_observation(evidence, "diagnosis")
    procedure_obs = first_observation(evidence, "procedure")
    narrative_obs = first_observation(evidence, "course_in_hospital")

    inputs = AdjudicationInputs(
        claim_number=claim_number,
        bill=evidence["bill"],
        issues=issues,
        member=soap_policy,
        product_code=context.product_code if context else None,
        rules=context.rules if context else None,
        policy_wording=context.wording if context else None,
        admission_date=admission,
        discharge_date=discharge,
        diagnosis=diagnosis_obs["value"] if diagnosis_obs else None,
        procedure=procedure_obs["value"] if procedure_obs else None,
        narrative=narrative_obs["value"] if narrative_obs else None,
        prior_utilisation=prior_utilisation,
        network_declared=network_declared,
    )

    result: AdjudicationResult = adjudicate(inputs, config)

    # Field-level traceability for the facts the decision rests on.
    for field in ("patient_name", "admission_date", "discharge_date", "diagnosis", "procedure"):
        obs = first_observation(evidence, field)
        if obs:
            result.evidence.append(EvidenceRef(
                document_id=obs["document_id"], filename=obs["filename"],
                document_type=obs["document_type"], field=field,
                value=str(obs["value"]), snippet=obs["snippet"]))

    # Explicit flags first (they carry the richer evidence); derived flags
    # that describe the same condition are dropped.
    flags = list(extra_flags or [])
    seen = {(f["flag_type"], f["description"]) for f in flags}
    for flag in flags_from_issues(issues) + ocr_quality_flags(evidence["documents"]):
        if (flag["flag_type"], flag["description"]) not in seen:
            seen.add((flag["flag_type"], flag["description"]))
            flags.append(flag)

    return {
        "result": result,
        "evidence": evidence,
        "issues": issues,
        "flags": flags,
        "facts": {
            "patient_name": (first_observation(evidence, "patient_name") or {}).get("value"),
            "admission_date": admission.isoformat() if admission else None,
            "discharge_date": discharge.isoformat() if discharge else None,
            "diagnosis": inputs.diagnosis,
            "procedure": inputs.procedure,
            "plan": plan,
            "product_code": inputs.product_code,
        },
    }
