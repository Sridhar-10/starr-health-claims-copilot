"""Database scenarios built from synthetic documents (no real claim data)."""

import uuid
from decimal import Decimal

from app.models.claim import Claim
from app.models.document import ClaimDocument, Extraction
from app.models.policy import Policy
from app.services.policy_rules_service import build_policy_rules
from app.services.soap_client import SOAPClientError, SOAPFaultError

from .helpers import FAMILY, MEMBER, SENIOR, SMART, bill_text, wording

DISCHARGE = (
    "City General Hospital DISCHARGE SUMMARY Name: Test Patient Age: 52 years Sex: F "
    "Date of admission: 2026-11-21 Date of discharge: 2026-11-27 "
    "Diagnosis: Dengue fever (A90) Procedure: Medical management "
    "Treating doctor: Dr A Course in hospital: Recovered well."
)
CARD = (
    "STARR HEALTH INSURANCE Member: Test Patient Policy No: STH2400074 "
    "Plan: Smart Health Sum insured: Rs 500,000 DOB: 1974-03-09"
)

# CLM001-like: payable 51,300 (gloves 250 and attendant diet 400 are not payable).
STANDARD_LINES = {
    "room_rent": 30000, "nursing_charges": 4800, "doctor_visit_charges": 7200,
    "pharmacy": 5300, "diagnostics": 2800, "consumables": 1200,
    "attendant_diet": 400, "gloves": 250,
}


def seed_policies(db) -> None:
    for product in (SMART, FAMILY, SENIOR):
        db.add(Policy(
            policy_number=product, uin=f"UIN-{product}", version=1, policy_name=product,
            rules={"full_text": wording(product), "structured_rules": build_policy_rules(product),
                   "source": "synthetic"},
        ))
    db.commit()


def add_document(db, claim, filename, text, *, sha=None, confidence=95.0):
    doc = ClaimDocument(
        claim_id=claim.id, filename=filename, file_path=f"/nonexistent/{filename}",
        mime_type="application/pdf", sha256=sha or uuid.uuid4().hex + uuid.uuid4().hex[:32],
        processing_status="completed",
    )
    db.add(doc)
    db.flush()
    db.add(Extraction(document_id=doc.id, extracted_data={"full_text": text},
                      extraction_method="test", confidence_score=confidence))
    db.commit()
    return doc


def make_claim(db, number="CLM-T1", *, lines=None, bill_no=None, room=("Single room", 5000, 6),
               policy_number="STH2400074", sum_insured=500000):
    claim = Claim(claim_number=number, policy_number=policy_number)
    db.add(claim)
    db.commit()

    bill = bill_text(lines or STANDARD_LINES, room=room)
    if bill_no:
        bill = bill.replace("APO/2026/17113", bill_no)

    add_document(db, claim, "bill.pdf", bill)
    add_document(db, claim, "discharge.pdf", DISCHARGE)
    add_document(db, claim, "card.pdf", CARD.replace("500,000", f"{sum_insured:,}"))
    db.refresh(claim)
    return claim


class FakeSoap:
    """Stands in for StarrSOAPClient: scriptable member lookup and submission."""

    def __init__(self, member=None, *, lookup_error=None, submit_failures=0):
        self.member = dict(MEMBER, **(member or {}))
        self.lookup_error = lookup_error
        self.submit_failures = submit_failures
        self.lookups = []
        self.submissions = []

    async def get_policy(self, policy_number):
        self.lookups.append(policy_number)
        if self.lookup_error:
            raise self.lookup_error
        return self.member

    async def submit_claim_decision(self, claim_id, decision, payable_amount, remarks, request_id):
        self.submissions.append({
            "claim_id": claim_id, "decision": decision, "payable_amount": payable_amount,
            "remarks": remarks, "request_id": request_id,
        })
        if self.submit_failures:
            self.submit_failures -= 1
            raise SOAPClientError("SOAP HTTP request failed: timeout")
        return {"claim_id": claim_id, "decision": decision,
                "payable_amount": str(payable_amount), "request_id": request_id,
                "reference_number": f"REF-{len(self.submissions)}", "status": "ACCEPTED"}


def not_found() -> SOAPFaultError:
    return SOAPFaultError("POLICY_NOT_FOUND", "no such policy")


ZERO = Decimal("0")


def pdf_with_text(text: str) -> bytes:
    """A real PDF with a text layer (the extractor reads it without OCR)."""
    import pymupdf

    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_textbox(pymupdf.Rect(36, 36, 559, 806), text, fontsize=8)
    data = doc.tobytes()
    doc.close()
    return data


def png_bytes() -> bytes:
    import io

    from PIL import Image

    buffer = io.BytesIO()
    Image.new("RGB", (4, 4), "white").save(buffer, format="PNG")
    return buffer.getvalue()
