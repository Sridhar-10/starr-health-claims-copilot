"""Deterministic adjudication engine.

Pure function of its inputs: no database, no network, no clock, and no
knowledge of any claim id or expected outcome.  Given the evidence, the SOAP
member record and the structured policy rules it returns an
:class:`AdjudicationResult` with every calculation step, the clause that
justifies it, the evidence line it came from and the reasons (if any) why an
officer must look at the claim.

Guiding rules (from the project handoff)
----------------------------------------
* Missing, ambiguous or inconsistent evidence -> ``QUERY``; never an invented
  assumption.  The few assumptions the engine does make are listed in
  ``result.assumptions`` and each is switchable in :class:`EngineConfig`.
* Order of calculation follows the wording: non-payable items (5.1) and room
  rent proportionate deduction (4.1/4.2) first, then sub-limits (4.3), then
  co-payment (6.1) "after all other deductions and sub-limits", then the sum
  insured ceiling (1.3).
"""

import re
from dataclasses import dataclass, field
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from app.schemas.adjudication import (
    AdjudicationResult,
    Decision,
    EvidenceRef,
    ReviewReason,
    RuleApplied,
)
from app.services.policy_rules_service import (
    classify_expense,
    get_clause_text,
    verify_rules_against_wording,
)

ENGINE_VERSION = "1.0.0"

ZERO = Decimal("0")
CENT = Decimal("0.01")
ROOM_ARITHMETIC_TOLERANCE = Decimal("1.00")

# Terms the wording itself uses (clause 3.2): a hit within the waiting period
# is a rejection.  Synonyms are interpretation, so a hit only routes to review.
CONDITION_EXACT_TERMS = {
    "cataract": ("cataract",),
    "inguinal hernia": ("inguinal hernia",),
    "knee replacement": ("knee replacement",),
    "hysterectomy": ("hysterectomy",),
    "kidney stones": ("kidney stone",),
}
CONDITION_SYNONYMS = {
    "cataract": ("phacoemulsification",),
    "inguinal hernia": ("herniorrhaphy", "hernioplasty"),
    "knee replacement": ("knee arthroplasty", "tkr"),
    "hysterectomy": (),
    "kidney stones": (
        "renal calcul",
        "nephrolithiasis",
        "urolithiasis",
        "lithotripsy",
        "n20.0",
    ),
}

ACCIDENT_TERMS = (
    "accident", "road traffic", "rta", "trauma", "injur", "fracture",
    "burn", "fall from", "assault",
)
EXCLUSION_5_2_TERMS = (
    "cosmetic", "aesthetic", "self-inflicted", "self inflicted",
    "self harm", "attempted suicide", "suicide",
)


@dataclass(frozen=True)
class EngineConfig:
    # Whole-rupee settlement, half-up.  The wording is silent on rounding.
    round_to_whole_rupee: bool = True
    # A one-night stay cannot be proven to be 24 hours from date-only
    # documents.  When True the engine accepts it if the bill charges at least
    # one full room-day and records an explicit assumption; when False it
    # routes the claim to review instead.
    accept_billed_room_day_for_one_night_stay: bool = True
    # Settle each proportionately reduced line in whole rupees (half-up) before
    # summing, as line-item bills are settled.  The wording is silent on
    # rounding; False keeps exact fractions until the final total.
    round_reduced_lines_to_rupee: bool = True
    # Label convention (not policy wording): when the *only* deductions are
    # clause 5.1 non-payable items and they are at most this percentage of the
    # bill, the claim is labelled APPROVE rather than PARTIAL.  0 = strict
    # "approve only if paid in full".
    approve_deduction_tolerance_pct: Decimal = Decimal("5")


@dataclass
class AdjudicationInputs:
    claim_number: str | None
    bill: dict | None                     # {"document_id","filename","parsed"}
    issues: list[dict] = field(default_factory=list)
    member: dict | None = None            # SOAP GetPolicy fields
    product_code: str | None = None
    rules: dict | None = None             # structured_rules
    policy_wording: str | None = None
    admission_date: date | None = None
    discharge_date: date | None = None
    diagnosis: str | None = None
    procedure: str | None = None
    narrative: str | None = None
    # Sum insured already consumed in this policy year, or None if unknown.
    prior_utilisation: Decimal | None = None
    network_declared: bool | None = None


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------

def q2(value: Decimal) -> Decimal:
    return value.quantize(CENT, rounding=ROUND_HALF_UP)


def money(value: Decimal) -> str:
    return format(q2(value), "f")


def add_months(start: date, months: int) -> date:
    index = start.month - 1 + months
    year, month = start.year + index // 12, index % 12 + 1
    # Clamp 29/30/31 to the end of a shorter month.
    for day in (start.day, 30, 29, 28):
        try:
            return date(year, month, day)
        except ValueError:
            continue
    raise ValueError("unreachable")


def age_on(dob: date, on: date) -> int:
    return on.year - dob.year - ((on.month, on.day) < (dob.month, dob.day))


def _parse_date(value: Any) -> date | None:
    if not value:
        return None
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        return None


def _parse_decimal(value: Any) -> Decimal | None:
    try:
        return Decimal(str(value))
    except Exception:
        return None


def _contains_any(text: str, terms: tuple[str, ...]) -> list[str]:
    lowered = text.casefold()
    return [t for t in terms if t in lowered]


def _ref(bill: dict | None, line: dict | None, clause: str | None = None) -> EvidenceRef:
    return EvidenceRef(
        document_id=bill["document_id"] if bill else None,
        filename=bill["filename"] if bill else None,
        document_type="bill",
        field=(line["category"] or line["label"]) if line else None,
        value=money(line["amount"]) if line else None,
        snippet=line["evidence"] if line else None,
        clause=clause,
    )


def _issue_reason(issue: dict) -> ReviewReason:
    return ReviewReason(
        code=issue["code"],
        message=issue["message"],
        severity=issue["severity"],
        clause=issue.get("clause"),
        evidence=[EvidenceRef(**{k: v for k, v in e.items()
                                 if k in EvidenceRef.model_fields})
                  for e in issue.get("evidence", [])],
    )


# ---------------------------------------------------------------------------
# rule limits
# ---------------------------------------------------------------------------

def room_daily_limit(rules: dict, room_class: str, sum_insured: Decimal) -> tuple[Decimal, str]:
    """Return ``(limit_per_day, basis)`` for ``'normal'`` or ``'icu'``."""
    room = rules["room_rent"]

    if "normal_room_percent_of_sum_insured" in room:
        pct = Decimal(room[
            "normal_room_percent_of_sum_insured" if room_class == "normal"
            else "icu_percent_of_sum_insured"
        ])
        return sum_insured * pct / Decimal(100), (
            f"{pct}% of sum insured {money(sum_insured)} per day"
        )

    limit = Decimal(room[
        "normal_room_daily_limit" if room_class == "normal" else "icu_daily_limit"
    ])
    return limit, f"fixed INR {money(limit)} per day"


def copay_percentage(rules: dict, age: int | None) -> tuple[Decimal, bool]:
    """Return ``(percentage, needs_age)``; needs_age is True when unknown age blocks."""
    copay = rules["copayment"]
    pct = Decimal(copay["percentage"])
    minimum_age = copay.get("minimum_age")

    if minimum_age is None:
        return pct, False
    if age is None:
        return ZERO, True
    return (pct if age >= minimum_age else ZERO), False


# ---------------------------------------------------------------------------
# engine
# ---------------------------------------------------------------------------

def adjudicate(
    inputs: AdjudicationInputs,
    config: EngineConfig | None = None,
) -> AdjudicationResult:
    config = config or EngineConfig()

    reasons: list[ReviewReason] = []
    rules_applied: list[RuleApplied] = []
    assumptions: list[str] = []
    steps: list[dict] = []
    evidence: list[EvidenceRef] = []
    calc: dict[str, Any] = {}

    rules = inputs.rules
    wording = inputs.policy_wording or ""
    member = inputs.member
    bill = inputs.bill
    parsed = bill["parsed"] if bill else None

    def clause_text(clause: str) -> str | None:
        return get_clause_text(wording, clause) if wording else None

    def rule(clause, title, status, detail):
        rules_applied.append(
            RuleApplied(clause=clause, title=title, status=status,
                        detail=detail, clause_text=clause_text(clause))
        )

    def block(code, message, clause=None, evidence_refs=None):
        # The same condition may already be reported by the evidence stage.
        if any(r.code == code and r.message == message for r in reasons):
            return
        reasons.append(ReviewReason(code=code, message=message, severity="high",
                                    clause=clause, evidence=evidence_refs or []))

    # Evidence-stage blockers (tampering, missing documents, conflicts...).
    for issue in inputs.issues:
        if issue["severity"] == "high":
            reasons.append(_issue_reason(issue))

    computable = True
    reject_bases: list[tuple[str, str, str]] = []  # (clause, code, message)

    # ------------------------------------------------------------------ prerequisites
    if rules is None or not wording:
        block("policy_rules_unavailable",
              "Structured policy rules or the policy wording are not available.")
        computable = False
    else:
        for problem in verify_rules_against_wording(rules, wording):
            block("policy_rules_mismatch", problem)
            computable = False

    if member is None:
        if not any(r.code == "member_record_unavailable" for r in reasons):
            block("member_record_unavailable",
                  "The SOAP member/policy record could not be retrieved.")
        computable = False

    sum_insured = _parse_decimal(member.get("SumInsured")) if member else None
    first_start = _parse_date(member.get("FirstPolicyStartDate")) if member else None
    dob = _parse_date(member.get("DateOfBirth")) if member else None

    if member is not None and (sum_insured is None or sum_insured <= 0):
        block("sum_insured_unavailable", "Sum insured is missing or invalid in the SOAP record.")
        computable = False
    if member is not None and first_start is None:
        block("first_policy_start_unavailable",
              "First policy start date is missing or invalid in the SOAP record.")

    if parsed is None:
        computable = False  # the 'no_bill' issue already explains why
        billed = ZERO
        lines: list[dict] = []
    else:
        lines = parsed["lines"]
        billed = sum((l["amount"] for l in lines), ZERO)
        if parsed["unclassified"]:
            computable = False

    if parsed is not None and parsed["paise_anomalies"]:
        assumptions.append(
            "Bill amounts with a non-zero paise fraction ("
            + ", ".join(f"{a['label']} {a['printed']}" for a in parsed["paise_anomalies"])
            + ") look like OCR noise; they were used as printed, so the payable amount may "
            "differ by under one rupee."
        )

    calc["gross_bill"] = money(billed)
    calc["printed_total"] = money(parsed["total"]) if parsed and parsed["total"] is not None else None

    # ------------------------------------------------------------------ 1.1 hospitalisation
    adm, dis = inputs.admission_date, inputs.discharge_date
    room_header = parsed["room"] if parsed else None

    if adm and dis and dis >= adm:
        nights = (dis - adm).days
        calc["length_of_stay_nights"] = nights
        if nights >= 2:
            rule("1.1", "Hospitalisation (24 consecutive hours)", "passed",
                 f"Admission {adm} to discharge {dis}: {nights} calendar days apart, "
                 "so the stay necessarily exceeded 24 hours.")
        elif nights == 1:
            billed_days = room_header["days"] if room_header else 0
            if config.accept_billed_room_day_for_one_night_stay and billed_days >= 1:
                rule("1.1", "Hospitalisation (24 consecutive hours)", "passed",
                     f"Admission {adm} and discharge {dis} are one calendar day apart; the "
                     f"bill charges {billed_days} room-day(s). Admission/discharge times are "
                     "not stated in the documents.")
                assumptions.append(
                    "Clause 1.1: documents carry dates only. A one-night stay was accepted as "
                    "24 hours because the bill charges at least one full room-day. An officer "
                    "can verify the admission/discharge times."
                )
            else:
                rule("1.1", "Hospitalisation (24 consecutive hours)", "needs_review",
                     "One calendar day between admission and discharge and no times on the "
                     "documents: 24 consecutive hours cannot be verified.")
                block("hospitalisation_24h_unverified",
                      "Admission and discharge are one calendar day apart and the documents "
                      "carry no times, so the 24-hour requirement cannot be verified.", "1.1")
        else:
            rule("1.1", "Hospitalisation (24 consecutive hours)", "needs_review",
                 "Admission and discharge fall on the same date; the day-care exception needs "
                 "Annexure II, which is not part of the supplied policy wording.")
            block("hospitalisation_24h_unverified",
                  "Admission and discharge are on the same date. The stay is under 24 hours "
                  "unless the procedure is a day-care procedure listed in Annexure II, which "
                  "is not available.", "1.1")
    else:
        rule("1.1", "Hospitalisation (24 consecutive hours)", "needs_review",
             "Admission/discharge dates are missing or inconsistent.")
        date_codes = {"admission_date_missing", "discharge_date_missing",
                      "admission_date_conflict", "discharge_date_conflict",
                      "discharge_before_admission"}
        if not any(r.code in date_codes for r in reasons):
            block("stay_dates_unavailable",
                  "Admission and discharge dates are missing or inconsistent, so the length "
                  "of stay cannot be established.", "1.1")

    # ------------------------------------------------------------------ 3.x waiting periods
    clinical_text = " ".join(t for t in (inputs.diagnosis, inputs.procedure, inputs.narrative) if t)

    if rules and first_start and adm:
        initial = rules["waiting_periods"]["initial"]
        days_since_start = (adm - first_start).days
        calc["days_since_first_policy_start"] = days_since_start

        if days_since_start < initial["days"]:
            accident_hits = _contains_any(clinical_text, ACCIDENT_TERMS)
            if accident_hits and initial.get("accident_exception"):
                rule("3.1", "Initial waiting period", "needs_review",
                     f"Admission is {days_since_start} days after the first policy start "
                     f"(< {initial['days']}); the documents mention {accident_hits}, so the "
                     "accident exception may apply.")
                block("initial_waiting_accident_unverified",
                      "Admission falls within the 30-day initial waiting period, but the "
                      "documents suggest an injury. Confirm whether it was an accident (3.1).",
                      "3.1")
            else:
                rule("3.1", "Initial waiting period", "failed",
                     f"Admission {adm} is {days_since_start} days after the first policy start "
                     f"{first_start}, inside the {initial['days']}-day initial waiting period "
                     "and no accident is documented.")
                reject_bases.append(("3.1", "initial_waiting_period",
                                     f"Admitted {days_since_start} days after the first policy "
                                     f"start date ({first_start}); expenses within "
                                     f"{initial['days']} days are not payable."))
        else:
            rule("3.1", "Initial waiting period", "passed",
                 f"Admission is {days_since_start} days after the first policy start "
                 f"({first_start}); the {initial['days']}-day waiting period had ended.")

        specific = rules["waiting_periods"]["specific"]
        eligible_from = add_months(first_start, specific["months"])
        matched_exact, matched_syn = [], []
        for condition in specific["conditions"]:
            if _contains_any(clinical_text, CONDITION_EXACT_TERMS.get(condition, (condition,))):
                matched_exact.append(condition)
            elif _contains_any(clinical_text, CONDITION_SYNONYMS.get(condition, ())):
                matched_syn.append(condition)

        calc["specific_waiting_eligible_from"] = eligible_from.isoformat()

        if not (matched_exact or matched_syn):
            rule("3.2", "Specific waiting period", "not_applicable",
                 "The diagnosis/procedure is not one of the listed conditions "
                 f"({', '.join(specific['conditions'])}).")
        elif adm >= eligible_from:
            rule("3.2", "Specific waiting period", "passed",
                 f"{', '.join(matched_exact + matched_syn)}: admission {adm} is on/after "
                 f"{eligible_from} ({specific['months']} months from the first policy start).")
        elif matched_exact:
            rule("3.2", "Specific waiting period", "failed",
                 f"{', '.join(matched_exact)}: admission {adm} is before {eligible_from} "
                 f"({specific['months']} months from the first policy start {first_start}).")
            reject_bases.append(("3.2", "specific_waiting_period",
                                 f"{', '.join(matched_exact)} is payable only after "
                                 f"{specific['months']} months of coverage (from {first_start}); "
                                 f"admission {adm} is before {eligible_from}."))
        else:
            rule("3.2", "Specific waiting period", "needs_review",
                 f"{', '.join(matched_syn)} may be a listed condition and admission is before "
                 f"{eligible_from}.")
            block("specific_waiting_possible",
                  f"The treatment ({', '.join(matched_syn)}) appears to be a listed "
                  "specific-waiting condition and admission is inside the waiting period; "
                  "an officer must confirm the condition.", "3.2")
    else:
        rule("3.1", "Initial waiting period", "needs_review",
             "First policy start date or admission date unavailable.")
        rule("3.2", "Specific waiting period", "needs_review",
             "First policy start date or admission date unavailable.")

    # ------------------------------------------------------------------ 5.2 exclusions
    hits_52 = _contains_any(clinical_text, EXCLUSION_5_2_TERMS)
    if hits_52:
        rule("5.2", "General exclusions", "needs_review",
             f"The clinical text mentions {hits_52}.")
        block("possible_exclusion_5_2",
              f"The documents mention {hits_52}, which may fall under clause 5.2.", "5.2")
    else:
        rule("5.2", "General exclusions", "not_applicable",
             "No cosmetic, self-inflicted or similar treatment is indicated.")

    # ------------------------------------------------------------------ line classification (2.1 / 5.1)
    line_results: list[dict] = []
    excluded_items: list[dict] = []

    if parsed is not None and rules is not None:
        for line in lines:
            info = classify_expense(line["category"], rules) if line["category"] else {"mapped": False}
            if not info["mapped"]:
                block("expense_not_mapped",
                      f"Bill row {line['label']!r} ({money(line['amount'])}) has no policy mapping.",
                      "2.1", [_ref(bill, line)])
                computable = False
                continue

            entry = {"line": line, "info": info,
                     "billed": line["amount"], "excluded": info["excluded"],
                     "amount_after": ZERO if info["excluded"] else line["amount"],
                     "ratio": Decimal(1)}
            line_results.append(entry)

            if info["excluded"]:
                excluded_items.append({
                    "item": info["policy_class"], "category": line["category"],
                    "amount": money(line["amount"]), "clause": info["exclusion_clause"],
                    "evidence": _ref(bill, line, info["exclusion_clause"]).model_dump(),
                })
                evidence.append(_ref(bill, line, info["exclusion_clause"]))
                steps.append({
                    "step": "exclusion", "clause": info["exclusion_clause"],
                    "description": f"{info['policy_class']} is non-payable",
                    "amount": money(-line["amount"]),
                })

    excluded_total = sum((Decimal(e["amount"]) for e in excluded_items), ZERO)
    after_exclusions = sum((e["amount_after"] for e in line_results), ZERO)

    calc["excluded_items"] = excluded_items
    calc["excluded_total"] = money(excluded_total)
    calc["admissible_after_exclusions"] = money(after_exclusions)

    rule("2.1", "Covered in-patient expenses", "applied" if line_results else "needs_review",
         f"{len(line_results)} bill row(s) mapped to covered expense classes or 5.1 exclusions.")
    rule("5.1", "Non-payable items", "applied" if excluded_items else "not_applicable",
         "Excluded: " + ", ".join(f"{e['item']} {e['amount']}" for e in excluded_items)
         if excluded_items else "No non-payable items on the bill.")

    # ------------------------------------------------------------------ 4.1 / 4.2 room rent
    room_calc: dict[str, Any] = {"applied": False}
    room_entries = [e for e in line_results if e["line"]["category"] == "room_rent"]

    if rules and parsed is not None and room_entries:
        room_entry = room_entries[0]
        room_line = room_entry["line"]

        if room_header is None:
            block("room_header_missing",
                  "The bill has a room-rent row but no 'Room: <type> @ rate/day x days' line, "
                  "so the room category and daily rate are unknown.", "4.1",
                  [_ref(bill, room_line)])
            computable = False
        elif room_header["room_class"] is None:
            block("room_category_unknown",
                  f"Room type {room_header['label']!r} is neither a recognised normal room nor "
                  "ICU; the applicable limit cannot be determined.", "4.1",
                  [EvidenceRef(document_id=bill["document_id"], filename=bill["filename"],
                               document_type="bill", field="room",
                               snippet=room_header["evidence"], clause="4.1")])
            computable = False
        elif sum_insured is not None:
            rate, days = room_header["daily_rate"], room_header["days"]
            room_class = room_header["room_class"]
            limit, basis = room_daily_limit(rules, room_class, sum_insured)
            room_ref = EvidenceRef(document_id=bill["document_id"], filename=bill["filename"],
                                   document_type="bill", field="room",
                                   snippet=room_header["evidence"], clause="4.1")
            evidence.append(room_ref)

            if abs(rate * days - room_line["amount"]) >= ROOM_ARITHMETIC_TOLERANCE:
                block("room_rent_arithmetic",
                      f"Room rent {money(room_line['amount'])} is not rate "
                      f"{money(rate)} x {days} days = {money(rate * days)}.",
                      "7.4", [room_ref, _ref(bill, room_line)])

            if adm and dis and dis >= adm and days > (dis - adm).days:
                block("room_days_exceed_stay",
                      f"The bill charges {days} room-days but admission to discharge is "
                      f"{(dis - adm).days} day(s).", "7.4", [room_ref])

            ratio = Decimal(1)
            room_payable = room_line["amount"]
            if rate > limit:
                ratio = limit / rate
                room_payable = min(room_line["amount"], limit * days)
                room_entry["amount_after"] = room_payable

                for entry in line_results:
                    if entry["info"].get("proportionate") and not entry["excluded"]:
                        entry["ratio"] = ratio
                        reduced = entry["billed"] * ratio
                        if config.round_reduced_lines_to_rupee:
                            reduced = reduced.quantize(Decimal("1"), rounding=ROUND_HALF_UP)
                        entry["amount_after"] = reduced
                        steps.append({
                            "step": "proportionate_deduction", "clause": "4.2",
                            "description": f"{entry['info']['policy_class']} x {ratio:.6f}",
                            "amount": money(entry["amount_after"] - entry["billed"]),
                        })

                steps.append({
                    "step": "room_rent_limit", "clause": "4.1",
                    "description": f"room rent capped at {money(limit)}/day x {days} days",
                    "amount": money(room_payable - room_line["amount"]),
                })

            room_calc = {
                "applied": rate > limit,
                "room_class": room_class,
                "room_label": room_header["label"],
                "daily_rate": money(rate),
                "days": days,
                "daily_limit": money(limit),
                "limit_basis": basis,
                "ratio": f"{ratio:.10f}".rstrip("0").rstrip("."),
                "room_rent_billed": money(room_line["amount"]),
                "room_rent_payable": money(room_payable),
            }

            rule("4.1", "Room rent limit", "applied" if rate > limit else "passed",
                 f"{room_header['label']} charged {money(rate)}/day; {room_class} limit "
                 f"{money(limit)}/day ({basis}).")
            rule("4.2", "Proportionate deduction",
                 "applied" if rate > limit else "not_applicable",
                 f"Ratio {limit / rate:.6f} applied to nursing, doctor visit, surgeon, "
                 "anaesthetist and OT charges; pharmacy, implants, consumables and "
                 "diagnostics unchanged." if rate > limit
                 else "Room rent is within the limit, so no proportionate deduction.")
    else:
        rule("4.1", "Room rent limit", "not_applicable",
             "No room-rent row on the bill." if parsed is not None else "No bill available.")
        rule("4.2", "Proportionate deduction", "not_applicable", "Room rent limit not engaged.")

    calc["room_rent"] = room_calc
    after_room = sum((e["amount_after"] for e in line_results), ZERO)
    calc["after_room_adjustments"] = money(after_room)
    calc["proportionate_reductions"] = [
        {"item": e["info"]["policy_class"], "billed": money(e["billed"]),
         "ratio": f"{e['ratio']:.10f}".rstrip("0").rstrip("."),
         "payable": money(e["amount_after"]),
         "reduction": money(e["billed"] - e["amount_after"]),
         "evidence": _ref(bill, e["line"], "4.2").model_dump()}
        for e in line_results if e["ratio"] != 1 and e["line"]["category"] != "room_rent"
    ]

    # ------------------------------------------------------------------ 4.3 cataract sub-limit
    running = after_room
    sub_limit: dict[str, Any] | None = None

    if rules and "cataract" in clinical_text.casefold():
        per_eye = Decimal(rules["cataract"]["limit_per_eye"])
        both = re.search(r"\b(both eyes|bilateral|b/l)\b", clinical_text, re.I)
        eyes = 2 if both else 1
        cap = per_eye * eyes
        if not both and not re.search(r"\b(right|left)\s+eye\b|\b(RE|LE|OD|OS)\b", clinical_text):
            assumptions.append(
                "Clause 4.3: the documents do not state which eye was operated on; one "
                "procedure is documented, so the per-eye cap was applied once."
            )
        applied = running > cap
        sub_limit = {"name": "cataract", "limit_per_eye": money(per_eye), "eyes": eyes,
                     "cap": money(cap), "applied": applied,
                     "reduction": money(running - cap) if applied else "0.00"}
        if applied:
            steps.append({"step": "sub_limit", "clause": "4.3",
                          "description": f"cataract capped at {money(cap)} ({eyes} eye)",
                          "amount": money(cap - running)})
            running = cap
        rule("4.3", "Cataract sub-limit", "applied" if applied else "passed",
             f"Cataract is paid up to {money(per_eye)} per eye, inclusive of all charges, after "
             f"other deductions; cap {money(cap)} for {eyes} eye(s).")
    else:
        rule("4.3", "Cataract sub-limit", "not_applicable", "The treatment is not cataract surgery.")

    calc["sub_limit"] = sub_limit
    calc["after_sub_limits"] = money(running)

    # ------------------------------------------------------------------ 6.1 co-payment
    age = None
    age_source = None
    if member is not None and rules is not None:
        if dob and adm:
            age, age_source = age_on(dob, adm), "SOAP date of birth at admission"
        elif member.get("Age") not in (None, ""):
            try:
                age, age_source = int(member["Age"]), "SOAP age field"
                assumptions.append(
                    "Clause 6.1: age at admission was taken from the SOAP age field because "
                    "no date of birth/admission date was available to compute it."
                )
            except ValueError:
                pass

    copay_pct, needs_age = (ZERO, False)
    if rules is not None:
        copay_pct, needs_age = copay_percentage(rules, age)

    if needs_age:
        block("age_unavailable",
              "Co-payment depends on age at admission, which could not be determined.", "6.1")
        computable = False

    copay_amount = running * copay_pct / Decimal(100)
    after_copay = running - copay_amount
    calc["copayment"] = {
        "percentage": str(copay_pct), "age_at_admission": age, "age_source": age_source,
        "amount": money(copay_amount),
    }
    if copay_pct > 0:
        steps.append({"step": "copayment", "clause": "6.1",
                      "description": f"{copay_pct}% co-payment on {money(running)}",
                      "amount": money(-copay_amount)})
    if rules is not None:
        rule("6.1", "Co-payment", "applied" if copay_pct > 0 else "not_applicable",
             f"{copay_pct}% co-payment on the amount after all other deductions and sub-limits."
             if copay_pct > 0 else
             "No co-payment applies" + (f" (age {age} is below the threshold)." if age is not None
                                        and rules["copayment"].get("minimum_age") else "."))

    calc["payable_before_sum_insured_cap"] = money(after_copay)

    # ------------------------------------------------------------------ 1.3 sum insured
    payable = after_copay
    si_calc: dict[str, Any] = {"applied": False}
    if sum_insured is not None:
        prior = inputs.prior_utilisation
        remaining = sum_insured - (prior or ZERO)
        si_calc = {
            "sum_insured": money(sum_insured),
            "prior_utilisation": money(prior) if prior is not None else None,
            "remaining": money(remaining),
            "balance_basis": (
                "sum insured less claims already adjudicated in this system"
                if prior is not None else
                "sum insured only"
            ),
            "applied": payable > remaining,
        }
        if payable > remaining:
            steps.append({"step": "sum_insured_cap", "clause": "1.3",
                          "description": f"capped at remaining sum insured {money(remaining)}",
                          "amount": money(remaining - payable)})
            payable = max(remaining, ZERO)
        assumptions.append(
            "Clause 1.3: the SOAP service returns the sum insured but not what has already "
            "been paid this policy year. The ceiling used is the sum insured less claims "
            "adjudicated in this system; claims paid elsewhere are not visible."
        )
        rule("1.3", "Sum insured ceiling", "applied" if payable < after_copay else "passed",
             f"Payable {money(after_copay)} against remaining sum insured {money(remaining)}.")
    calc["sum_insured_cap"] = si_calc

    # ------------------------------------------------------------------ rounding
    exact = payable
    if config.round_to_whole_rupee:
        payable_final = payable.quantize(Decimal("1"), rounding=ROUND_HALF_UP)
        calc["rounding"] = "nearest whole rupee, half up"
    else:
        payable_final = q2(payable)
        calc["rounding"] = "nearest paisa, half up"
    calc["payable_exact"] = format(exact.quantize(Decimal("0.000001")), "f")
    calc["steps"] = steps

    # network flag (informational only: the wording attaches no payout rule to it)
    if inputs.network_declared is not None:
        rule("1.2", "Network hospital", "informational",
             f"Claim declares network={inputs.network_declared}. The wording defines the term "
             "but states no payout consequence, so it does not alter the amount.")
    else:
        rule("1.2", "Network hospital", "informational",
             "Network status was not supplied; the wording attaches no payout consequence.")
    rule("7.1", "Submission within 30 days of discharge", "not_evaluated",
         "No claim submission date is part of the claim data, so timeliness is not assessed.")
    rule("7.4", "Fraud and misrepresentation",
         "needs_review" if any(r.clause == "7.4" for r in reasons) else "passed",
         "Document consistency checks " + (
             "raised review reasons citing clause 7.4." if any(r.clause == "7.4" for r in reasons)
             else "found no duplicate, altered or inconsistent documents."))

    # ------------------------------------------------------------------ decision
    if not computable:
        payable_final = ZERO
    # True when the only deductions are clause 5.1 non-payable items (no room
    # limit, sub-limit, co-payment or sum-insured cap).
    deductions_only_5_1 = (
        not room_calc.get("applied")
        and not (sub_limit and sub_limit["applied"])
        and copay_pct == 0
        and not si_calc.get("applied")
    )
    deduction = billed - payable_final

    if reasons:
        decision = Decision.QUERY
    elif reject_bases:
        decision = Decision.REJECT
    elif payable_final <= 0:
        decision = Decision.REJECT
    elif deduction <= 0:
        decision = Decision.APPROVE
    elif (
        deductions_only_5_1 and billed > 0
        and deduction * 100 / billed <= config.approve_deduction_tolerance_pct
    ):
        decision = Decision.APPROVE
    else:
        decision = Decision.PARTIAL

    if (
        decision == Decision.REJECT and not reject_bases and not reasons and computable
    ):
        reject_bases.append((
            "5.1", "no_payable_expenses",
            "Every billed item is non-payable under the policy wording.",
        ))

    reject_reasons = [
        ReviewReason(code=code, message=message, severity="high", clause=clause)
        for clause, code, message in reject_bases
    ]
    if reject_bases and not reasons:
        payable_final = ZERO
        reasons_for_result = reject_reasons
    elif reject_bases:
        reasons_for_result = reasons + [
            ReviewReason(code=r.code + "_pending_review",
                         message="Would be rejected: " + r.message,
                         severity="high", clause=r.clause)
            for r in reject_reasons
        ]
    else:
        reasons_for_result = reasons

    result = AdjudicationResult(
        claim_number=inputs.claim_number,
        status="review_required" if decision == Decision.QUERY else "ready",
        decision=decision,
        billed_amount=q2(billed),
        payable_amount=q2(payable_final),
        payable_computable=computable,
        indicative=decision == Decision.QUERY and computable,
        calculation=calc,
        rules_applied=rules_applied,
        review_reasons=reasons_for_result,
        assumptions=assumptions,
        evidence=evidence,
        engine_version=ENGINE_VERSION,
    )
    result.explanation = build_explanation(result)
    return result


def build_explanation(result: AdjudicationResult) -> str:
    calc = result.calculation
    parts = [f"{result.decision.value}: "]

    if result.decision == Decision.QUERY:
        parts.append("referred to an officer. ")
        if result.payable_computable:
            parts.append(f"Indicative payable INR {money(result.payable_amount)} of "
                         f"INR {money(result.billed_amount)} billed (not authorised). ")
        parts.append("Reasons: " + "; ".join(
            r.message.rstrip(".") + (f" (clause {r.clause})" if r.clause else "")
            for r in result.review_reasons) + ".")
        return "".join(parts)

    if result.decision == Decision.REJECT and result.review_reasons:
        parts.append("nothing is payable. " + " ".join(
            r.message.rstrip(".") + (f" (clause {r.clause})." if r.clause else ".")
            for r in result.review_reasons))
        return "".join(parts)

    parts.append(f"payable INR {money(result.payable_amount)} of INR "
                 f"{money(result.billed_amount)} billed.")
    if calc.get("excluded_items"):
        parts.append(" Non-payable under clause 5.1: " + ", ".join(
            f"{e['item']} INR {e['amount']}" for e in calc["excluded_items"]) + ".")
    room = calc.get("room_rent", {})
    if room.get("applied"):
        parts.append(f" Room rent INR {room['daily_rate']}/day exceeds the {room['room_class']} "
                     f"limit INR {room['daily_limit']}/day (clause 4.1); room rent and related "
                     f"charges reduced by ratio {room['ratio']} (clause 4.2).")
    if calc.get("sub_limit") and calc["sub_limit"]["applied"]:
        parts.append(f" Cataract sub-limit INR {calc['sub_limit']['cap']} applied (clause 4.3).")
    if Decimal(calc["copayment"]["percentage"]) > 0:
        parts.append(f" {calc['copayment']['percentage']}% co-payment deducted "
                     f"(INR {calc['copayment']['amount']}, clause 6.1).")
    if calc.get("sum_insured_cap", {}).get("applied"):
        parts.append(" Limited to the remaining sum insured (clause 1.3).")
    return "".join(parts)
