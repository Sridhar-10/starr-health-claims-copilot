"""Builders for synthetic wording, bills and engine inputs (no real claim data)."""

from datetime import date
from decimal import Decimal

from app.services.adjudication_engine import AdjudicationInputs, EngineConfig, adjudicate
from app.services.bill_parser import extract_bill_line_items
from app.services.policy_rules_service import build_policy_rules

SMART, FAMILY, SENIOR = "STARR-SMART-HEALTH", "STARR-FAMILY-FLOATER", "STARR-SENIOR-CARE"

_ROOM = {
    SMART: "up to 1% of the sum insured per day for a normal room and 2% of the sum insured per day for ICU",
    FAMILY: "up to INR 6,000 per day for a normal room and INR 12,000 per day for ICU",
    SENIOR: "up to INR 5,000 per day for a normal room and INR 10,000 per day for ICU",
}
_CATARACT = {SMART: "40,000", FAMILY: "35,000", SENIOR: "30,000"}
_COPAY = {
    SMART: "6.1 A co-payment of 10% applies when the insured person is aged 61 or above at admission, after all other deductions and sub-limits.",
    FAMILY: "6.1 No co-payment applies.",
    SENIOR: "6.1 A co-payment of 20% applies to every admissible claim, after all other deductions and sub-limits.",
}


def wording(product: str) -> str:
    """Synthetic policy wording with the same clause structure as the real one."""
    return f"""Policy Wording
1. Definitions
1.1 Hospitalisation means admission for at least 24 consecutive hours, except day care procedures
listed in Annexure II. 1.2 Network hospital means a hospital empanelled with Starr Health. 1.3 Sum
insured is the maximum amount payable in a policy year.
2. Coverage
2.1 In-patient treatment: room rent, nursing, doctor and surgeon fees, OT charges, medicines,
implants, consumables and diagnostics incurred during hospitalisation, subject to the limits in
Section 4.
3. Waiting periods
3.1 Initial waiting period. Expenses for any illness contracted within 30 days of the first policy start
date are not payable. This does not apply to accidents.
3.2 Specific waiting period. Treatment of cataract, inguinal hernia, knee replacement, hysterectomy
and kidney stones is payable only after 24 months of continuous coverage from the first policy start
date.
4. Limits
4.1 Room rent limit. Room rent is payable {_ROOM[product]}.
4.2 Proportionate deduction. If the insured stays in a room with rent above the limit in 4.1, room rent
is paid up to the limit, and nursing charges, doctor visit charges, surgeon fees, anaesthetist fees
and OT charges are paid in the same proportion as the room rent limit bears to the room rent
actually charged. Pharmacy, implants, consumables and diagnostics are not reduced.
4.3 Cataract sub-limit. Cataract surgery is paid up to INR {_CATARACT[product]} per eye, inclusive of all charges,
after other deductions.
5. Exclusions
5.1 Non-payable items. The following are not payable: admission kit, toiletries, attendant charges,
documentation charges, gloves, diet charges for attendant, telephone charges, cosmetic charges.
5.2 Cosmetic treatment, self-inflicted injury and treatment outside India are excluded.
6. Cost sharing
{_COPAY[product]}
7. Claims
7.1 Submit the final bill, discharge summary, prescriptions, investigation reports and the member ID
within 30 days of discharge. 7.2 The company may seek further documents. 7.3 Payment is made
within 30 days of the last document.
7.4 Fraud and misrepresentation. Claims supported by duplicate, altered or inconsistent documents
will be investigated and may be denied.
"""


LABELS = {
    "room_rent": "Room rent", "nursing_charges": "Nursing charges",
    "doctor_visit_charges": "Doctor visit charges", "surgeon_fees": "Surgeon fees",
    "anaesthetist_fees": "Anaesthetist fees", "ot_charges": "OT charges",
    "implants": "Implants", "pharmacy": "Pharmacy", "diagnostics": "Diagnostics",
    "consumables": "Consumables", "admission_kit": "Admission kit",
    "toiletries": "Toiletries", "attendant_charges": "Attendant charges",
    "documentation_charges": "Documentation charges", "gloves": "Gloves",
    "attendant_diet": "Diet charges for attendant",
    "telephone_charges": "Telephone charges", "cosmetic_charges": "Cosmetic charges",
}


def fmt(amount) -> str:
    return f"{Decimal(amount):,.2f}"


def bill_text(lines: dict, *, room=("Single room", 5000, 1), total=None, extra_rows="") -> str:
    """OCR-style bill text (single line, as Tesseract flattens it)."""
    label, rate, days = room
    rows = " ".join(f"{LABELS[k]} {fmt(v)}" for k, v in lines.items())
    printed = sum(Decimal(v) for v in lines.values()) if total is None else Decimal(total)
    return (
        "Apollo Lite Clinic Chennai | GSTIN 27AAACS9234Q1Z5 FINAL BILL / INVOICE "
        "Bill No: APO/2026/17113 Bill Date: 2026-11-27 Patient: Test Patient Age / Sex: 52/F "
        "Policy No: STH2400074 Admitted: 2026-11-21 Discharged: 2026-11-27 "
        f"Room: {label} @ Rs {rate:,}/day x {days} Particulars Amount (Rs) {rows} {extra_rows} "
        f"TOTAL {fmt(printed)} Authorised signatory"
    )


def make_bill(lines: dict, **kwargs) -> dict:
    return {
        "document_id": "doc-bill-1",
        "filename": "bill.pdf",
        "header": {},
        "parsed": extract_bill_line_items(bill_text(lines, **kwargs)),
    }


MEMBER = {
    "PolicyNumber": "STH2400074", "Plan": "SMART", "MemberName": "Test Patient",
    "Age": "52", "Gender": "F", "DateOfBirth": "1974-03-09",
    "SumInsured": "500000", "FirstPolicyStartDate": "2024-01-20",
}


def run(
    lines: dict,
    *,
    product: str = SMART,
    member: dict | None = None,
    room=("Single room", 5000, 1),
    admission=date(2026, 11, 21),
    discharge=date(2026, 11, 27),
    diagnosis="Dengue fever",
    procedure="Medical management",
    narrative=None,
    prior=None,
    issues=None,
    config: EngineConfig | None = None,
    bill_total=None,
    network=None,
    wording_text: str | None = None,
    rules: dict | None = None,
    extra_rows="",
):
    member = dict(MEMBER, **(member or {}))
    inputs = AdjudicationInputs(
        claim_number="TEST-001",
        bill=make_bill(lines, room=room, total=bill_total, extra_rows=extra_rows),
        issues=issues or [],
        member=member,
        product_code=product,
        rules=rules if rules is not None else build_policy_rules(product),
        policy_wording=wording_text if wording_text is not None else wording(product),
        admission_date=admission,
        discharge_date=discharge,
        diagnosis=diagnosis,
        procedure=procedure,
        narrative=narrative,
        prior_utilisation=prior,
        network_declared=network,
    )
    return adjudicate(inputs, config)


def codes(result) -> set[str]:
    return {r.code for r in result.review_reasons}
