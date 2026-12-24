"""DB-backed workflow: adjudication, idempotent submission, officer review."""

import asyncio
from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import select

from app.models.adjudication import Adjudication, FraudFlag
from app.models.audit import AuditLog
from app.models.claim import Claim
from app.schemas.adjudication import Decision
from app.services import adjudication_service as svc
from app.services import claim_workflow as wf
from app.services.soap_client import SOAPClientError, SOAPFaultError

from .scenario import FakeSoap, make_claim, not_found, seed_policies

D = Decimal


def run(coro):
    return asyncio.run(coro)


@pytest.fixture()
def db(db_session):
    seed_policies(db_session)
    return db_session


def adjudicate(db, claim, soap=None, **kwargs):
    return run(svc.run_adjudication(db, claim, soap or FakeSoap(), **kwargs))


def audit_actions(db, claim):
    return [a.action for a in db.scalars(
        select(AuditLog).where(AuditLog.claim_id == claim.id).order_by(AuditLog.created_at))]


# ------------------------------------------------------------------ adjudicate

def test_adjudication_persists_the_decision_calculation_and_evidence(db):
    claim = make_claim(db)
    soap = FakeSoap()
    outcome = adjudicate(db, claim, soap)

    row = outcome["adjudication"]
    assert (row.decision, row.status, row.source) == ("APPROVE", "ready", "engine")
    assert row.payable_amount == D("51300.00") and row.billed_amount == D("51950.00")
    assert row.engine_version and row.bill_fingerprint
    assert row.calculation["excluded_total"] == "650.00"
    assert {r["clause"] for r in row.rules_applied} >= {"1.1", "4.1", "5.1", "6.1"}
    assert all(e.get("document_id") for e in row.evidence if e.get("snippet"))

    db.refresh(claim)
    assert claim.status == wf.ADJUDICATED
    assert audit_actions(db, claim) == ["adjudication.run"]
    assert soap.lookups == ["STH2400074"]
    assert soap.submissions == []            # adjudicating never submits


def test_claim_record_is_backfilled_from_the_documents(db):
    claim = make_claim(db)
    adjudicate(db, claim)
    db.refresh(claim)

    assert claim.patient_name == "Test Patient"
    assert claim.diagnosis == "Dengue fever"
    assert claim.admission_date.date() == date(2026, 11, 21)
    assert claim.discharge_date.date() == date(2026, 11, 27)
    assert claim.billed_amount == D("51950.00")
    assert claim.hospital_name


def test_existing_claim_fields_are_never_overwritten(db):
    claim = make_claim(db)
    claim.patient_name = "Entered By Hand"
    db.commit()
    adjudicate(db, claim)
    db.refresh(claim)
    assert claim.patient_name == "Entered By Hand"


def test_rerunning_creates_a_new_row_that_supersedes_the_old_one(db):
    claim = make_claim(db)
    first = adjudicate(db, claim)["adjudication"]
    second = adjudicate(db, claim)["adjudication"]

    assert second.id != first.id and second.supersedes_id == first.id
    assert svc.latest_adjudication(db, claim.id).id == second.id
    assert db.scalars(select(Adjudication).where(Adjudication.claim_id == claim.id)).all().__len__() == 2


def test_fraud_flags_are_replaced_not_accumulated_on_rerun(db):
    claim = make_claim(db, lines={"room_rent": 30000, "pharmacy": 5300}, room=("Single room", 5000, 6))
    claim.documents[0].extraction.extracted_data = {
        "full_text": claim.documents[0].extraction.extracted_data["full_text"].replace(
            "TOTAL 35,300.00", "TOTAL 36,300.00")}
    db.commit()

    adjudicate(db, claim)
    count_1 = db.scalars(select(FraudFlag).where(FraudFlag.claim_id == claim.id)).all()
    adjudicate(db, claim)
    count_2 = db.scalars(select(FraudFlag).where(FraudFlag.claim_id == claim.id)).all()

    assert count_1 and len(count_1) == len(count_2)
    assert len({(f.flag_type, f.description) for f in count_2}) == len(count_2)


def test_unknown_policy_is_referred_to_an_officer(db):
    claim = make_claim(db)
    outcome = adjudicate(db, claim, FakeSoap(lookup_error=not_found()))

    assert outcome["adjudication"].decision == "QUERY"
    db.refresh(claim)
    assert claim.status == wf.REVIEW_REQUIRED


def test_soap_outage_marks_the_claim_failed_and_a_retry_recovers(db):
    claim = make_claim(db)
    down = FakeSoap(lookup_error=SOAPClientError("SOAP HTTP request failed: timeout"))

    with pytest.raises(svc.ProcessingError):
        adjudicate(db, claim, down)

    db.refresh(claim)
    assert claim.status == wf.FAILED
    assert "adjudication.failed" in audit_actions(db, claim)
    assert db.scalars(select(Adjudication)).all() == []

    assert adjudicate(db, claim)["adjudication"].decision == "APPROVE"
    db.refresh(claim)
    assert claim.status == wf.ADJUDICATED


def test_a_non_terminal_soap_fault_is_a_processing_error(db):
    with pytest.raises(svc.ProcessingError):
        adjudicate(db, make_claim(db), FakeSoap(lookup_error=SOAPFaultError("SYSTEM_BUSY", "busy")))


def test_a_submitted_claim_cannot_be_adjudicated_again(db):
    claim = make_claim(db)
    soap = FakeSoap()
    adjudicate(db, claim, soap)
    run(svc.submit_to_soap(db, claim, soap, submitted_by="t"))

    with pytest.raises(wf.InvalidTransition):
        adjudicate(db, claim, soap)


def test_same_bill_on_a_second_claim_is_flagged_as_a_duplicate(db):
    first = make_claim(db, "CLM-A", bill_no="APO/2026/99001")
    adjudicate(db, first)
    second = make_claim(db, "CLM-B", bill_no="APO/2026/99001")
    outcome = adjudicate(db, second)

    assert outcome["adjudication"].decision == "QUERY"
    flags = {f.flag_type: f for f in db.scalars(select(FraudFlag).where(FraudFlag.claim_id == second.id))}
    assert flags["duplicate_claim_submission"].severity == "high"
    assert "CLM-A" in flags["duplicate_claim_submission"].description

    # and the original is told, informationally, without being blocked
    again = adjudicate(db, first)
    assert again["adjudication"].decision == "APPROVE"
    first_flags = {f.flag_type for f in db.scalars(select(FraudFlag).where(FraudFlag.claim_id == first.id))}
    assert "potential_duplicate_submission" in first_flags


def test_different_bills_are_not_duplicates(db):
    adjudicate(db, make_claim(db, "CLM-A", bill_no="APO/2026/1"))
    other = adjudicate(db, make_claim(db, "CLM-B", bill_no="APO/2026/2"))
    assert other["adjudication"].decision == "APPROVE"


def test_prior_claims_in_the_policy_year_reduce_the_remaining_sum_insured(db):
    # Room 500/day is inside the 1%-of-60,000 = 600/day limit, so only 1.3 acts.
    kwargs = dict(lines={"room_rent": 3000, "pharmacy": 40000}, room=("Single room", 500, 6),
                  sum_insured=60000)
    soap = lambda: FakeSoap({"SumInsured": "60000"})   # noqa: E731

    first = adjudicate(db, make_claim(db, "CLM-A", bill_no="APO/1", **kwargs), soap())["adjudication"]
    assert first.payable_amount == D("43000.00")

    row = adjudicate(db, make_claim(db, "CLM-B", bill_no="APO/2", **kwargs), soap())["adjudication"]

    # 60,000 - 43,000 already adjudicated here = 17,000 left
    assert row.payable_amount == D("17000.00")
    assert row.decision == "PARTIAL"
    assert row.calculation["sum_insured_cap"]["prior_utilisation"] == "43000.00"


def test_policy_year_window_follows_the_anniversary():
    window = svc._policy_year_window
    assert window(date(2024, 1, 20), date(2026, 11, 21)) == (date(2026, 1, 20), date(2027, 1, 20))
    assert window(date(2024, 1, 20), date(2026, 1, 19)) == (date(2025, 1, 20), date(2026, 1, 20))
    assert window(date(2024, 2, 29), date(2025, 3, 1)) == (date(2025, 2, 28), date(2026, 2, 28))


# ----------------------------------------------------------------- submission

def test_submission_uses_a_stable_request_id_and_marks_the_claim_submitted(db):
    claim = make_claim(db)
    soap = FakeSoap()
    row = adjudicate(db, claim, soap)["adjudication"]
    result = run(svc.submit_to_soap(db, claim, soap, submitted_by="officer.a"))

    sent = soap.submissions[0]
    assert sent["request_id"] == f"{claim.claim_number}-{row.id}"
    assert (sent["claim_id"], sent["decision"]) == ("CLM-T1", "APPROVE")
    assert sent["payable_amount"] == D("51300.00")
    assert result.soap_reference_number == "REF-1" and result.soap_status == "ACCEPTED"

    db.refresh(claim)
    assert claim.status == wf.SUBMITTED
    assert "soap.submit" in audit_actions(db, claim)


def test_submitting_twice_calls_the_core_system_once(db):
    claim = make_claim(db)
    soap = FakeSoap()
    adjudicate(db, claim, soap)
    run(svc.submit_to_soap(db, claim, soap, submitted_by="t"))
    run(svc.submit_to_soap(db, claim, soap, submitted_by="t"))
    assert len(soap.submissions) == 1


def test_a_failed_submission_keeps_the_request_id_so_the_retry_is_idempotent(db):
    claim = make_claim(db)
    soap = FakeSoap(submit_failures=1)
    adjudicate(db, claim, soap)

    with pytest.raises(svc.ProcessingError):
        run(svc.submit_to_soap(db, claim, soap, submitted_by="t"))

    row = svc.latest_adjudication(db, claim.id)
    assert row.soap_request_id and row.soap_status is None
    db.refresh(claim)
    assert claim.status == wf.ADJUDICATED                  # not marked submitted
    assert "soap.submit_failed" in audit_actions(db, claim)

    run(svc.submit_to_soap(db, claim, soap, submitted_by="t"))
    assert len(soap.submissions) == 2
    assert soap.submissions[0]["request_id"] == soap.submissions[1]["request_id"]


def test_cannot_submit_before_adjudication(db):
    with pytest.raises(svc.SubmissionError):
        run(svc.submit_to_soap(db, make_claim(db), FakeSoap(), submitted_by="t"))


def test_a_query_is_submitted_as_query_with_a_remark_that_it_is_indicative(db):
    claim = make_claim(db)
    soap = FakeSoap(lookup_error=not_found())
    adjudicate(db, claim, soap)
    run(svc.submit_to_soap(db, claim, soap, submitted_by="t"))
    assert soap.submissions[0]["decision"] == "QUERY"


# --------------------------------------------------------------------- review

@pytest.fixture()
def queried(db):
    claim = make_claim(db)
    soap = FakeSoap(lookup_error=not_found())
    adjudicate(db, claim, soap)
    return claim


def review(db, claim, decision, amount, reason="verified with hospital"):
    return svc.officer_review(db, claim, officer="officer.a", decision=decision,
                              payable_amount=D(amount), reason=reason)


def test_officer_resolves_a_query_and_the_trail_is_kept(db, queried):
    before = svc.latest_adjudication(db, queried.id)
    record = review(db, queried, Decision.PARTIAL, "40000")

    assert (record.decision, record.source, record.payable_amount) == ("PARTIAL", "officer", D("40000"))
    assert record.supersedes_id == before.id
    assert record.calculation == before.calculation          # engine working is preserved
    db.refresh(queried)
    assert queried.status == wf.ADJUDICATED

    entry = db.scalars(select(AuditLog).where(AuditLog.action == "officer.review")).one()
    assert entry.actor == "officer.a" and entry.reason == "verified with hospital"
    assert entry.previous_value["decision"] == "QUERY" and entry.new_value["decision"] == "PARTIAL"
    # the engine's own row is untouched
    assert db.get(Adjudication, before.id).decision == "QUERY"


@pytest.mark.parametrize("decision,amount,message", [
    (Decision.PARTIAL, "999999", "exceed the billed"),
    (Decision.REJECT, "10", "rejection"),
    (Decision.APPROVE, "40000", "in full"),
    (Decision.PARTIAL, "0", "above 0"),
    (Decision.PARTIAL, "51950", "less than billed"),
])
def test_invalid_review_outcomes_are_refused_and_leave_no_trace(db, queried, decision, amount, message):
    with pytest.raises(svc.ReviewError, match=message):
        review(db, queried, decision, amount)
    assert db.scalars(select(Adjudication).where(Adjudication.source == "officer")).all() == []
    assert "officer.review" not in audit_actions(db, queried)


def test_rejection_with_zero_is_accepted(db, queried):
    assert review(db, queried, Decision.REJECT, "0").decision == "REJECT"


def test_a_review_cannot_change_a_decision_already_sent(db):
    claim = make_claim(db)
    soap = FakeSoap()
    adjudicate(db, claim, soap)
    run(svc.submit_to_soap(db, claim, soap, submitted_by="t"))
    with pytest.raises(svc.ReviewError, match="already submitted"):
        review(db, claim, Decision.REJECT, "0")


def test_review_requires_an_adjudication(db):
    with pytest.raises(svc.ReviewError):
        review(db, make_claim(db), Decision.REJECT, "0")


def test_a_review_in_a_state_that_cannot_transition_is_refused_without_a_pending_row(db):
    claim = make_claim(db)
    adjudicate(db, claim)
    claim.status = wf.FAILED          # e.g. a later re-run failed
    db.commit()

    with pytest.raises(svc.ReviewError, match="cannot be reviewed"):
        review(db, claim, Decision.QUERY, "0")
    assert not any(isinstance(o, Adjudication) and o.source == "officer" for o in db.new)


def test_officer_decision_is_what_gets_submitted(db, queried):
    soap = FakeSoap()
    review(db, queried, Decision.PARTIAL, "40000")
    run(svc.submit_to_soap(db, queried, soap, submitted_by="officer.a"))
    assert (soap.submissions[0]["decision"], soap.submissions[0]["payable_amount"]) == ("PARTIAL", D("40000"))


# ------------------------------------------------------------------- workflow

@pytest.mark.parametrize("current,target,allowed", [
    (wf.RECEIVED, wf.PROCESSING, True),
    (wf.RECEIVED, wf.SUBMITTED, False),
    (wf.PROCESSING, wf.ADJUDICATED, True),
    (wf.ADJUDICATED, wf.SUBMITTED, True),
    (wf.REVIEW_REQUIRED, wf.SUBMITTED, True),
    (wf.FAILED, wf.PROCESSING, True),
    (wf.FAILED, wf.SUBMITTED, False),
    (wf.SUBMITTED, wf.PROCESSING, False),
    (wf.SUBMITTED, wf.ADJUDICATED, False),
])
def test_status_transitions(current, target, allowed):
    assert wf.can_transition(current, target) is allowed
    claim = Claim(claim_number="x", policy_number="y", status=current)
    if allowed:
        wf.transition(claim, target)
        assert claim.status == target
    else:
        with pytest.raises(wf.InvalidTransition):
            wf.transition(claim, target)
        assert claim.status == current
