"""Engine behaviour.  Every expected figure is derived by hand from the policy
wording (see the arithmetic in each docstring), not from the engine itself."""

from datetime import date
from decimal import Decimal

import pytest

from app.schemas.adjudication import Decision
from app.services.adjudication_engine import EngineConfig
from app.services.policy_rules_service import build_policy_rules

from .helpers import FAMILY, SENIOR, SMART, codes, run

D = Decimal


def clm001_lines():
    return {
        "room_rent": 30000, "nursing_charges": 4800, "doctor_visit_charges": 7200,
        "pharmacy": 5300, "diagnostics": 2800, "consumables": 1200,
        "attendant_diet": 400, "gloves": 250,
    }


# --------------------------------------------------------------------------
# clause 5.1 exclusions, 2.1 coverage
# --------------------------------------------------------------------------

def test_only_5_1_items_removed_when_room_is_within_limit():
    """Billed 51,950 - gloves 250 - attendant diet 400 = 51,300."""
    result = run(clm001_lines(), room=("Single room", 5000, 6))

    assert result.payable_amount == D("51300.00")
    assert result.billed_amount == D("51950.00")
    assert result.decision == Decision.APPROVE
    assert [e["item"] for e in result.calculation["excluded_items"]] == [
        "diet charges for attendant", "gloves",
    ] or {e["item"] for e in result.calculation["excluded_items"]} == {
        "diet charges for attendant", "gloves"}
    assert result.calculation["room_rent"]["applied"] is False


def test_strict_labelling_makes_the_same_claim_partial():
    result = run(
        clm001_lines(), room=("Single room", 5000, 6),
        config=EngineConfig(approve_deduction_tolerance_pct=D(0)),
    )
    assert result.payable_amount == D("51300.00")
    assert result.decision == Decision.PARTIAL


def test_all_eight_non_payable_categories_are_excluded_but_consumables_are_not():
    lines = {
        "room_rent": 5000, "consumables": 1000,
        "admission_kit": 100, "toiletries": 100, "attendant_charges": 100,
        "documentation_charges": 100, "gloves": 100, "attendant_diet": 100,
        "telephone_charges": 100, "cosmetic_charges": 100,
    }
    result = run(lines, product=FAMILY, member={"Plan": "FAMILY", "SumInsured": "300000"})

    assert result.calculation["excluded_total"] == "800.00"
    assert result.payable_amount == D("6000.00")  # room 5,000 + consumables 1,000


def test_every_excluded_item_cites_clause_and_source_line():
    result = run(clm001_lines(), room=("Single room", 5000, 6))

    for item in result.calculation["excluded_items"]:
        assert item["clause"] == "5.1"
        assert item["evidence"]["document_id"] == "doc-bill-1"
        assert item["evidence"]["filename"] == "bill.pdf"
        assert item["evidence"]["snippet"]


def test_everything_non_payable_is_rejected_with_a_reason():
    result = run({"gloves": 250, "toiletries": 100}, room=("Single room", 5000, 1))
    # No room row: nothing payable.
    assert result.decision == Decision.REJECT
    assert result.payable_amount == D("0.00")
    assert "no_payable_expenses" in codes(result)


# --------------------------------------------------------------------------
# clause 4.1 / 4.2 room rent
# --------------------------------------------------------------------------

def test_proportionate_deduction_reduces_only_the_listed_expenses():
    """Family normal limit 6,000; room 9,000 x 2 -> ratio 2/3.

    room 6,000x2=12,000
    reduced: nursing 3,000->2,000, doctor 6,000->4,000, surgeon 30,000->20,000,
             anaesthetist 6,000->4,000, OT 12,000->8,000  (= 38,000)
    unchanged: implants 20,000 + pharmacy 10,000 + consumables 3,000 + diagnostics 5,000 (= 38,000)
    total 88,000
    """
    lines = {
        "room_rent": 18000, "nursing_charges": 3000, "doctor_visit_charges": 6000,
        "surgeon_fees": 30000, "anaesthetist_fees": 6000, "ot_charges": 12000,
        "implants": 20000, "pharmacy": 10000, "consumables": 3000, "diagnostics": 5000,
    }
    result = run(
        lines, product=FAMILY, member={"Plan": "FAMILY", "SumInsured": "300000"},
        room=("Single room", 9000, 2),
        admission=date(2026, 11, 21), discharge=date(2026, 11, 23),
    )

    assert result.payable_amount == D("88000.00")
    assert result.decision == Decision.PARTIAL
    reduced = {r["item"]: r["payable"] for r in result.calculation["proportionate_reductions"]}
    assert reduced == {
        "nursing": "2000.00", "doctor_visit_charges": "4000.00",
        "surgeon_fees": "20000.00", "anaesthetist_fees": "4000.00", "ot_charges": "8000.00",
    }
    # pharmacy / implants / consumables / diagnostics must not appear
    assert not {"medicines", "implants", "consumables", "diagnostics"} & set(reduced)
    assert result.calculation["room_rent"]["room_rent_payable"] == "12000.00"


def test_smart_room_limit_is_a_percentage_of_the_sum_insured():
    """Smart SI 300,000 -> normal 1% = 3,000/day, ICU 2% = 6,000/day."""
    lines = {"room_rent": 9000, "nursing_charges": 3000, "pharmacy": 1000}
    normal = run(
        lines, member={"SumInsured": "300000"}, room=("Single room", 4500, 2),
        admission=date(2026, 11, 21), discharge=date(2026, 11, 23),
    )
    # ratio 3000/4500 = 2/3: room 6,000 + nursing 2,000 + pharmacy 1,000
    assert normal.payable_amount == D("9000.00")
    assert normal.calculation["room_rent"]["daily_limit"] == "3000.00"

    icu = run(
        lines, member={"SumInsured": "300000"}, room=("ICU", 4500, 2),
        admission=date(2026, 11, 21), discharge=date(2026, 11, 23),
    )
    # ICU limit 6,000 > 4,500: nothing reduced
    assert icu.payable_amount == D("13000.00")
    assert icu.calculation["room_rent"]["daily_limit"] == "6000.00"
    assert icu.calculation["room_rent"]["applied"] is False


@pytest.mark.parametrize("product,plan,normal,icu", [
    (FAMILY, "FAMILY", "6000.00", "12000.00"),
    (SENIOR, "SENIOR", "5000.00", "10000.00"),
])
def test_fixed_room_limits_for_family_and_senior(product, plan, normal, icu):
    lines = {"room_rent": 4000, "pharmacy": 100}
    a = run(lines, product=product, member={"Plan": plan}, room=("Single room", 4000, 1))
    b = run(lines, product=product, member={"Plan": plan}, room=("ICU", 4000, 1))
    assert a.calculation["room_rent"]["daily_limit"] == normal
    assert b.calculation["room_rent"]["daily_limit"] == icu


def test_unknown_room_type_goes_to_review_and_is_not_guessed():
    result = run(
        {"room_rent": 5000, "pharmacy": 100}, room=("Presidential suite", 5000, 1),
    )
    assert result.decision == Decision.QUERY
    assert "room_category_unknown" in codes(result)
    assert result.payable_computable is False
    assert result.payable_amount == D("0.00")


def test_room_rent_must_equal_rate_times_days():
    result = run({"room_rent": 5900, "pharmacy": 100}, room=("Single room", 5000, 1))
    assert "room_rent_arithmetic" in codes(result)
    assert result.decision == Decision.QUERY


def test_room_days_cannot_exceed_length_of_stay():
    result = run(
        {"room_rent": 10000, "pharmacy": 100}, room=("Single room", 5000, 2),
        admission=date(2026, 11, 21), discharge=date(2026, 11, 22),
    )
    assert "room_days_exceed_stay" in codes(result)


# --------------------------------------------------------------------------
# rounding
# --------------------------------------------------------------------------

def _rounding_lines():
    return {"room_rent": 43200, "nursing_charges": 3200, "doctor_visit_charges": 4800,
            "pharmacy": 7000, "diagnostics": 4600, "consumables": 4100}


def test_reduced_lines_are_settled_in_whole_rupees_by_default():
    """Ratio 6000/10800. nursing 1,777.78->1,778, doctor 2,666.67->2,667.
    24,000 + 1,778 + 2,667 + 15,700 = 44,145."""
    result = run(
        _rounding_lines(), product=FAMILY, member={"Plan": "FAMILY", "SumInsured": "300000"},
        room=("Single room", 10800, 4),
        admission=date(2026, 11, 20), discharge=date(2026, 11, 24),
    )
    assert result.payable_amount == D("44145.00")


def test_exact_arithmetic_is_available_when_line_rounding_is_off():
    """Exact 24,000 + 1,777.78 + 2,666.67 + 15,700 = 44,144.44 -> 44,144."""
    result = run(
        _rounding_lines(), product=FAMILY, member={"Plan": "FAMILY", "SumInsured": "300000"},
        room=("Single room", 10800, 4),
        admission=date(2026, 11, 20), discharge=date(2026, 11, 24),
        config=EngineConfig(round_reduced_lines_to_rupee=False),
    )
    assert result.payable_amount == D("44144.00")


# --------------------------------------------------------------------------
# clause 6.1 co-payment and 4.3 sub-limit ordering
# --------------------------------------------------------------------------

def test_senior_copay_is_20_percent_of_the_admissible_amount():
    """(room 8,000 + pharmacy 12,000) x 80% = 16,000."""
    result = run(
        {"room_rent": 8000, "pharmacy": 12000}, product=SENIOR,
        member={"Plan": "SENIOR", "DateOfBirth": "1950-01-01"},
        room=("Single room", 4000, 2),
        admission=date(2026, 11, 21), discharge=date(2026, 11, 23),
    )
    assert result.payable_amount == D("16000.00")
    assert result.calculation["copayment"]["percentage"] == "20"
    assert result.decision == Decision.PARTIAL


def test_family_has_no_copay():
    result = run(
        {"room_rent": 8000, "pharmacy": 12000}, product=FAMILY,
        member={"Plan": "FAMILY"}, room=("Single room", 4000, 2),
        admission=date(2026, 11, 21), discharge=date(2026, 11, 23),
    )
    assert result.payable_amount == D("20000.00")
    assert result.calculation["copayment"]["percentage"] == "0"


@pytest.mark.parametrize("dob,expected_age,payable", [
    ("1965-11-21", 61, "18000.00"),   # 61st birthday on the admission date -> 10%
    ("1965-11-22", 60, "20000.00"),   # still 60 -> no co-payment
])
def test_smart_copay_starts_at_age_61_on_admission(dob, expected_age, payable):
    result = run(
        {"room_rent": 8000, "pharmacy": 12000}, member={"DateOfBirth": dob},
        room=("Single room", 4000, 2),
        admission=date(2026, 11, 21), discharge=date(2026, 11, 23),
    )
    assert result.calculation["copayment"]["age_at_admission"] == expected_age
    assert result.payable_amount == D(payable)


def test_cataract_cap_is_applied_before_the_copayment():
    """Senior: admissible 65,000 -> cap 30,000 -> 20% copay -> 24,000.
    (Copay first would give 52,000 then cap 30,000.)"""
    lines = {"room_rent": 3000, "surgeon_fees": 25000, "ot_charges": 12000,
             "implants": 20000, "pharmacy": 5000}
    result = run(
        lines, product=SENIOR,
        member={"Plan": "SENIOR", "DateOfBirth": "1951-02-22", "FirstPolicyStartDate": "2020-01-01"},
        room=("Single room", 3000, 1),
        admission=date(2026, 11, 15), discharge=date(2026, 11, 16),
        diagnosis="Cataract", procedure="Phacoemulsification with IOL",
    )
    assert result.payable_amount == D("24000.00")
    assert result.calculation["sub_limit"]["cap"] == "30000.00"
    assert any("which eye" in a for a in result.assumptions)


def test_cataract_cap_doubles_for_both_eyes():
    lines = {"room_rent": 3000, "surgeon_fees": 25000, "ot_charges": 12000,
             "implants": 20000, "pharmacy": 5000}
    result = run(
        lines, product=SENIOR,
        member={"Plan": "SENIOR", "DateOfBirth": "1951-02-22", "FirstPolicyStartDate": "2020-01-01"},
        room=("Single room", 3000, 1),
        admission=date(2026, 11, 15), discharge=date(2026, 11, 16),
        diagnosis="Cataract", narrative="Phacoemulsification of both eyes done",
    )
    # min(65,000, 60,000) x 80%
    assert result.payable_amount == D("48000.00")


# --------------------------------------------------------------------------
# clause 3.x waiting periods
# --------------------------------------------------------------------------

@pytest.mark.parametrize("admission,expected", [
    (date(2026, 10, 30), Decision.REJECT),   # 29 days after start: inside 30-day wait
    (date(2026, 10, 31), Decision.APPROVE),  # 30 days: wait is over
])
def test_initial_waiting_period_boundary(admission, expected):
    result = run(
        {"room_rent": 5000, "pharmacy": 1000}, room=("Single room", 2500, 2),
        member={"FirstPolicyStartDate": "2026-10-01"},
        admission=admission, discharge=date(2026, 11, 3),
    )
    assert result.decision == expected
    if expected == Decision.REJECT:
        assert result.payable_amount == D("0.00")
        assert result.review_reasons[0].clause == "3.1"


def test_injury_in_initial_waiting_period_goes_to_review_for_accident_exception():
    result = run(
        {"room_rent": 5000, "pharmacy": 1000}, room=("Single room", 2500, 2),
        member={"FirstPolicyStartDate": "2026-10-20"},
        admission=date(2026, 11, 1), discharge=date(2026, 11, 3),
        diagnosis="Fracture of radius", narrative="road traffic accident",
    )
    assert result.decision == Decision.QUERY
    assert "initial_waiting_accident_unverified" in codes(result)


@pytest.mark.parametrize("admission,expected", [
    (date(2026, 11, 30), Decision.REJECT),   # one day short of 24 months
    (date(2026, 12, 1), Decision.PARTIAL),   # 24 months reached
])
def test_specific_waiting_period_boundary(admission, expected):
    result = run(
        {"room_rent": 3000, "surgeon_fees": 60000, "pharmacy": 1000}, product=FAMILY,
        member={"Plan": "FAMILY", "FirstPolicyStartDate": "2024-12-01"},
        room=("Single room", 3000, 1),
        admission=admission, discharge=date(2026, 12, 3) if admission.month == 12 else date(2026, 12, 1),
        diagnosis="Cataract",
    )
    assert result.decision == expected


def test_a_listed_condition_by_synonym_is_referred_not_rejected():
    result = run(
        {"room_rent": 5000, "pharmacy": 1000}, room=("Single room", 2500, 2),
        member={"FirstPolicyStartDate": "2025-06-01"},
        diagnosis="Renal calculus", procedure="Ureteroscopic lithotripsy",
    )
    assert result.decision == Decision.QUERY
    assert "specific_waiting_possible" in codes(result)


def test_listed_condition_by_the_wordings_own_term_is_rejected():
    result = run(
        {"room_rent": 5000, "pharmacy": 1000}, room=("Single room", 2500, 2),
        member={"FirstPolicyStartDate": "2025-06-01"}, diagnosis="Kidney stones (N20.0)",
    )
    assert result.decision == Decision.REJECT
    assert result.review_reasons[0].clause == "3.2"


def test_both_waiting_period_breaches_are_reported():
    result = run(
        {"room_rent": 5000, "pharmacy": 1000}, room=("Single room", 2500, 2),
        member={"FirstPolicyStartDate": "2026-11-01"}, diagnosis="Inguinal hernia",
    )
    assert {r.clause for r in result.review_reasons} == {"3.1", "3.2"}


# --------------------------------------------------------------------------
# clause 1.1 hospitalisation
# --------------------------------------------------------------------------

LINES_1N = {"room_rent": 5000, "pharmacy": 1000}


def test_same_day_stay_is_referred_because_annexure_ii_is_unavailable():
    result = run(LINES_1N, room=("Single room", 5000, 1),
                 admission=date(2026, 11, 21), discharge=date(2026, 11, 21))
    assert result.decision == Decision.QUERY
    assert "hospitalisation_24h_unverified" in codes(result)


def test_one_night_stay_is_accepted_with_a_recorded_assumption():
    result = run(LINES_1N, room=("Single room", 5000, 1),
                 admission=date(2026, 11, 21), discharge=date(2026, 11, 22))
    assert result.decision != Decision.QUERY
    assert any("dates only" in a for a in result.assumptions)


def test_one_night_stay_can_be_made_strict():
    result = run(LINES_1N, room=("Single room", 5000, 1),
                 admission=date(2026, 11, 21), discharge=date(2026, 11, 22),
                 config=EngineConfig(accept_billed_room_day_for_one_night_stay=False))
    assert result.decision == Decision.QUERY
    assert "hospitalisation_24h_unverified" in codes(result)


def test_two_calendar_days_prove_24_hours_without_an_assumption():
    result = run(LINES_1N, room=("Single room", 2500, 2),
                 admission=date(2026, 11, 21), discharge=date(2026, 11, 23))
    assert not any("dates only" in a for a in result.assumptions)
    assert "hospitalisation_24h_unverified" not in codes(result)


def test_unusable_stay_dates_are_referred():
    result = run(LINES_1N, admission=None, discharge=None)
    assert result.decision == Decision.QUERY
    assert "stay_dates_unavailable" in codes(result)


# --------------------------------------------------------------------------
# clause 1.3 sum insured
# --------------------------------------------------------------------------

def test_payable_is_capped_at_the_remaining_sum_insured():
    result = run(
        {"room_rent": 3000, "pharmacy": 100000}, member={"SumInsured": "300000"},
        room=("Single room", 1500, 2),
        admission=date(2026, 11, 21), discharge=date(2026, 11, 23),
        prior=D("270000"),
    )
    assert result.payable_amount == D("30000.00")
    assert result.calculation["sum_insured_cap"]["applied"] is True
    assert result.decision == Decision.PARTIAL


def test_sum_insured_caveat_is_always_disclosed():
    result = run({"room_rent": 3000, "pharmacy": 1000}, room=("Single room", 1500, 2),
                 admission=date(2026, 11, 21), discharge=date(2026, 11, 23))
    assert any("Clause 1.3" in a for a in result.assumptions)


# --------------------------------------------------------------------------
# review routing
# --------------------------------------------------------------------------

def test_evidence_blockers_route_to_query_with_an_indicative_amount():
    issue = {"code": "bill_total_mismatch", "severity": "high", "clause": "7.4",
             "message": "Bill total does not match its line items.", "evidence": []}
    result = run(clm001_lines(), room=("Single room", 5000, 6), issues=[issue])

    assert result.decision == Decision.QUERY
    assert result.status == "review_required"
    assert result.payable_computable is True
    assert result.indicative is True
    assert result.payable_amount == D("51300.00")
    assert "bill_total_mismatch" in codes(result)


def test_low_and_medium_issues_do_not_block():
    issues = [{"code": "x", "severity": "low", "message": "m", "evidence": []},
              {"code": "y", "severity": "medium", "message": "m", "evidence": []}]
    assert run(clm001_lines(), room=("Single room", 5000, 6), issues=issues).decision == Decision.APPROVE


def test_unrecognised_bill_row_is_never_silently_dropped():
    result = run(
        {"room_rent": 5000, "pharmacy": 1000}, room=("Single room", 5000, 1),
        extra_rows="Mystery fee 500.00", bill_total=6500,
    )
    assert result.decision == Decision.QUERY
    assert "expense_not_mapped" in codes(result)
    assert result.payable_computable is False


def test_missing_member_record_is_referred():
    from app.services.adjudication_engine import AdjudicationInputs, adjudicate
    from .helpers import make_bill, wording

    result = adjudicate(AdjudicationInputs(
        claim_number="X", bill=make_bill({"room_rent": 5000}), member=None,
        rules=build_policy_rules(SMART), policy_wording=wording(SMART),
        admission_date=date(2026, 11, 21), discharge_date=date(2026, 11, 23),
    ))
    assert result.decision == Decision.QUERY
    assert "member_record_unavailable" in codes(result)
    assert result.payable_computable is False


def test_rules_that_disagree_with_the_wording_are_not_used():
    rules = build_policy_rules(SMART)
    rules["room_rent"] = {**rules["room_rent"], "normal_room_percent_of_sum_insured": 3}
    result = run(clm001_lines(), room=("Single room", 5000, 6), rules=rules)

    assert result.decision == Decision.QUERY
    assert "policy_rules_mismatch" in codes(result)


def test_cosmetic_treatment_is_referred_under_5_2():
    result = run(LINES_1N, room=("Single room", 2500, 2), diagnosis="Cosmetic rhinoplasty")
    assert result.decision == Decision.QUERY
    assert "possible_exclusion_5_2" in codes(result)


# --------------------------------------------------------------------------
# properties
# --------------------------------------------------------------------------

def test_the_network_flag_does_not_change_the_amount():
    amounts = {
        run(clm001_lines(), room=("Single room", 5000, 6), network=flag).payable_amount
        for flag in (True, False, None)
    }
    assert amounts == {D("51300.00")}


def test_the_engine_is_deterministic():
    first = run(clm001_lines(), room=("Single room", 5000, 6)).model_dump(mode="json")
    second = run(clm001_lines(), room=("Single room", 5000, 6)).model_dump(mode="json")
    assert first == second


def test_result_cites_the_verbatim_clause_text():
    result = run(clm001_lines(), room=("Single room", 5000, 6))
    rule = {r.clause: r for r in result.rules_applied}
    assert rule["5.1"].clause_text.startswith("5.1 Non-payable items.")
    assert "24 consecutive hours" in rule["1.1"].clause_text


def test_payable_never_exceeds_billed():
    result = run(clm001_lines(), room=("Single room", 5000, 6))
    assert result.payable_amount <= result.billed_amount
