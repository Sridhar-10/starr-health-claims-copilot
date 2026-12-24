"""Evidence layer: cross-document checks, SOAP cross-checks, fraud signals."""

from datetime import date

import pytest

from app.services.claim_evidence_service import DocumentView, build_claim_evidence
from app.services.fraud_service import (
    bill_fingerprint, duplicate_submission_flags, flags_from_issues, issues_from_flags,
    ocr_quality_flags,
)
from app.services.policy_validation_service import validate_evidence_against_soap

from .helpers import MEMBER, bill_text
from .scenario import CARD, DISCHARGE, STANDARD_LINES

BILL = bill_text(STANDARD_LINES, room=("Single room", 5000, 6))
OPTIONAL = {"missing_lab_report", "missing_prescription"}


def views(bill=BILL, discharge=DISCHARGE, card=CARD, extra=()):
    docs = []
    for ident, name, text in (("d1", "bill.pdf", bill), ("d2", "discharge.pdf", discharge),
                              ("d3", "card.pdf", card)):
        if text:
            docs.append(DocumentView(ident, name, text, f"hash-{ident}", 95.0))
    return docs + list(extra)


def issues(policy_number="STH2400074", **kwargs):
    evidence = build_claim_evidence(views(**kwargs), policy_number)
    return {(i["code"], i["severity"]) for i in evidence["issues"]} - {(c, "low") for c in OPTIONAL}


def test_a_consistent_claim_has_no_issues_beyond_optional_documents():
    assert issues() == set()


def test_fields_keep_their_sources():
    evidence = build_claim_evidence(views(), "STH2400074")
    name = evidence["fields"]["patient_name"]

    assert {o["filename"] for o in name} == {"bill.pdf", "discharge.pdf", "card.pdf"}
    assert all(o["value"] == "Test Patient" and o["snippet"] and o["document_id"] for o in name)
    assert evidence["bill"]["parsed"]["reconciliation_status"] == "reconciled"


@pytest.mark.parametrize("change,expected", [
    (dict(discharge=None), {("missing_discharge_summary", "high"), ("diagnosis_missing", "high")}),
    (dict(card=None), {("missing_member_card", "low")}),
    (dict(discharge=DISCHARGE.replace("Test Patient", "Someone Entirely")), {("patient_name_conflict", "high")}),
    (dict(discharge=DISCHARGE.replace("Test Patient", "Test Patiant")), {("patient_name_ocr_variance", "low")}),
    (dict(discharge=DISCHARGE.replace("2026-11-21", "2026-11-19")), {("admission_date_conflict", "high")}),
    (dict(discharge=DISCHARGE.replace("Age: 52", "Age: 31")), {("age_conflict", "medium")}),
    (dict(discharge=DISCHARGE.replace("Diagnosis: Dengue fever (A90) ", "")), {("diagnosis_missing", "high")}),
    (dict(bill=bill_text(STANDARD_LINES, room=("Single room", 5000, 6), total=60000)),
     {("bill_total_mismatch", "high")}),
    (dict(bill=BILL.replace("STH2400074", "STH2400075")), {("policy_number_ocr_variance", "low")}),
])
def test_defects_are_detected_with_the_right_severity(change, expected):
    assert issues(**change) == expected


def test_no_bill_is_a_blocking_issue():
    assert {("no_bill", "high"), ("missing_bill", "high")} <= issues(bill=None)


def test_discharge_before_admission_is_blocking():
    bill = BILL.replace("Discharged: 2026-11-27", "Discharged: 2026-11-10")
    discharge = DISCHARGE.replace("2026-11-27", "2026-11-10")
    assert ("discharge_before_admission", "high") in issues(bill=bill, discharge=discharge)


def test_a_policy_number_different_from_the_claims_is_blocking():
    assert ("policy_number_conflict", "high") in issues(policy_number="STH2400099")


def test_the_same_file_uploaded_twice_and_a_repeated_bill_page_are_noted_not_blocking():
    twice = DocumentView("d4", "copy.pdf", DISCHARGE, "hash-d2", 95.0)
    assert issues(extra=[twice]) == {("duplicate_document", "low")}

    page = DocumentView("d5", "bill-again.pdf", BILL, "hash-other", 95.0)
    assert issues(extra=[page]) == {("duplicate_bill_page", "low")}


def test_unrecognised_documents_do_not_invent_fields():
    evidence = build_claim_evidence(views(extra=[DocumentView("d9", "x.pdf", "random words", "h9", 90.0)]), "STH2400074")
    assert {d["document_type"] for d in evidence["documents"]} >= {"unknown"}
    assert issues(extra=[DocumentView("d9", "x.pdf", "random words", "h9", 90.0)]) == set()


# ----------------------------------------------------------- SOAP cross-checks

def soap_issues(member, policy_number="STH2400074"):
    evidence = build_claim_evidence(views(), policy_number)
    found = validate_evidence_against_soap(evidence, member, policy_number, date(2026, 11, 21))
    return {(i["code"], i["severity"]) for i in found}


@pytest.mark.parametrize("member,expected", [
    (dict(MEMBER), set()),
    (None, {("member_record_unavailable", "high")}),
    ({k: v for k, v in MEMBER.items() if k != "SumInsured"}, {("soap_fields_missing", "high")}),
    (dict(MEMBER, PolicyNumber="STH9999999"), {("policy_number_soap_mismatch", "high")}),
    (dict(MEMBER, MemberName="Another Person"), {("patient_name_soap_mismatch", "high")}),
    (dict(MEMBER, MemberName="Test Patiant"), set()),                       # one-letter OCR slip
    (dict(MEMBER, Plan="SENIOR"), {("card_plan_mismatch", "high")}),
    (dict(MEMBER, SumInsured="300000"), {("card_sum_insured_mismatch", "high")}),
    (dict(MEMBER, DateOfBirth="1974-03-19"), {("card_dob_ocr_variance", "low")}),
    (dict(MEMBER, DateOfBirth="1980-01-01"), {("card_dob_mismatch", "high"), ("age_soap_mismatch", "medium")}),
    (dict(MEMBER, Gender="M"), {("sex_soap_mismatch", "medium")}),
])
def test_documents_are_checked_against_the_core_system_record(member, expected):
    assert soap_issues(member) == expected


# ---------------------------------------------------------------- fraud signals

def parsed_bill(text):
    from app.services.bill_parser import extract_bill_line_items
    from app.services.document_fields import extract_bill_fields
    return {"document_id": "d1", "filename": "bill.pdf",
            "header": extract_bill_fields(text), "parsed": extract_bill_line_items(text)}


def test_fingerprint_is_stable_for_the_same_bill_and_ignores_ocr_fraction_noise():
    a = bill_fingerprint(parsed_bill(BILL))
    assert a and a == bill_fingerprint(parsed_bill(BILL))
    assert a == bill_fingerprint(parsed_bill(BILL.replace("30,000.00", "30,000.90", 1)))


@pytest.mark.parametrize("change", [
    lambda t: t.replace("APO/2026/17113", "APO/2026/17114"),     # another bill number
    lambda t: t.replace("Pharmacy 5,300.00", "Pharmacy 5,400.00"),
])
def test_fingerprint_differs_for_a_different_bill(change):
    assert bill_fingerprint(parsed_bill(change(BILL))) != bill_fingerprint(parsed_bill(BILL))


def test_no_fingerprint_without_a_bill_number_or_total():
    assert bill_fingerprint(None) is None
    assert bill_fingerprint(parsed_bill("no table here")) is None


def test_duplicate_flag_severities():
    bill = parsed_bill(BILL)
    flags = duplicate_submission_flags("fp", ["CLM-1"], ["CLM-9"], bill)
    by_type = {f["flag_type"]: f for f in flags}

    assert by_type["duplicate_claim_submission"]["severity"] == "high"          # this claim is the copy
    assert by_type["potential_duplicate_submission"]["severity"] == "medium"    # this claim is the original
    assert by_type["duplicate_claim_submission"]["evidence"]["other_claims"] == ["CLM-1"]
    assert duplicate_submission_flags("fp", [], [], bill) == []

    # only the copy blocks adjudication
    assert [i["code"] for i in issues_from_flags(flags)] == ["duplicate_claim_submission"]


@pytest.mark.parametrize("confidence,expected", [
    (95.0, None), (80.0, None), (79.9, "low"), (60.0, "low"), (59.9, "medium"), (None, None),
])
def test_ocr_quality_thresholds(confidence, expected):
    flags = ocr_quality_flags([{"document_id": "d", "filename": "f.pdf", "ocr_confidence": confidence}])
    assert (flags[0]["severity"] if flags else None) == expected


def test_a_duplicate_upload_is_not_flagged_for_poor_ocr_twice():
    assert ocr_quality_flags([{"document_id": "d", "filename": "f", "ocr_confidence": 10.0,
                               "duplicate_of": "d0"}]) == []


def test_fraud_signals_are_derived_from_issues_without_losing_the_evidence():
    evidence = build_claim_evidence(views(bill=bill_text(STANDARD_LINES, room=("Single room", 5000, 6), total=60000)),
                                    "STH2400074")
    flags = flags_from_issues(evidence["issues"])
    mismatch = next(f for f in flags if f["flag_type"] == "bill_total_mismatch")
    assert mismatch["severity"] == "high" and mismatch["evidence"]["sources"]
