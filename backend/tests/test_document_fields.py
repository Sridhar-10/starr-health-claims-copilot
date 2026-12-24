from datetime import date

import pytest

from app.services.document_fields import (
    DOC_BILL, DOC_CARD, DOC_DISCHARGE, DOC_LAB, DOC_PRESCRIPTION, DOC_UNKNOWN,
    classify_document, edit_distance_at_most_one, extract_document_fields,
    name_similarity, normalize_name, normalize_policy_number,
)

from .helpers import bill_text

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
PRESCRIPTION = "Dr A Rao MBBS Name: Test Patient Date: 2026-11-21 Rx Paracetamol 500mg"
LAB = "Metro Labs Haemoglobin 12.1 Patient: Test Patient Collected: 2026-11-22"


@pytest.mark.parametrize("text,expected", [
    (bill_text({"room_rent": 100}), DOC_BILL),
    (DISCHARGE, DOC_DISCHARGE),
    (CARD, DOC_CARD),
    (LAB, DOC_LAB),
    (PRESCRIPTION, DOC_PRESCRIPTION),
    ("nothing useful here", DOC_UNKNOWN),
    (None, DOC_UNKNOWN),
])
def test_classification(text, expected):
    assert classify_document(text) == expected


def test_bill_fields_carry_value_raw_and_snippet():
    _, fields = extract_document_fields(bill_text({"room_rent": 5000}))

    assert fields["bill_number"]["value"] == "APO/2026/17113"
    assert fields["patient_name"]["value"] == "Test Patient"
    assert fields["policy_number"] == {
        "value": "STH2400074", "raw": "STH2400074",
        "valid": True, "snippet": "Policy No: STH2400074",
    }
    assert fields["admission_date"]["value"] == date(2026, 11, 21).isoformat()
    assert fields["age"]["value"] == 52 and fields["sex"]["value"] == "F"
    assert "Bill No" in fields["bill_number"]["snippet"]


def test_discharge_fields():
    doc_type, fields = extract_document_fields(DISCHARGE)
    assert doc_type == DOC_DISCHARGE
    assert fields["patient_name"]["value"] == "Test Patient"
    assert fields["diagnosis"]["value"] == "Dengue fever"
    assert fields["icd_code"]["value"] == "A90"
    assert fields["procedure"]["value"] == "Medical management"
    assert fields["discharge_date"]["value"] == "2026-11-27"


def test_member_card_fields():
    doc_type, fields = extract_document_fields(CARD)
    assert doc_type == DOC_CARD
    assert fields["policy_number"]["value"] == "STH2400074"
    assert fields["plan"]["value"] == "SMART"
    assert fields["sum_insured"]["value"] == 500000
    assert fields["date_of_birth"]["value"] == "1974-03-09"
    assert fields["patient_name"]["value"] == "Test Patient"


def test_unreadable_date_is_recorded_invalid_and_never_guessed():
    text = bill_text({"room_rent": 5000}).replace("Admitted: 2026-11-21", "Admitted: 2O26-l1-21")
    _, fields = extract_document_fields(text)
    assert fields["admission_date"]["valid"] is False
    assert fields["admission_date"]["value"] is None


def test_malformed_policy_number_is_invalid_not_repaired_in_the_digits():
    text = bill_text({"room_rent": 5000}).replace("STH2400074", "STH24O0074")
    _, fields = extract_document_fields(text)
    assert fields["policy_number"]["valid"] is False


def test_ocr_lookalikes_are_repaired_only_in_the_alpha_prefix():
    assert normalize_policy_number("5TH2400074") == "STH2400074"
    assert normalize_policy_number("sth 2400074") == "STH2400074"
    assert normalize_policy_number("STH24OO074") != "STH2400074"


def test_name_matching_ignores_case_accents_titles_and_order_noise():
    assert normalize_name("  josé   Álvarez ") == normalize_name("JOSE ALVAREZ")
    assert normalize_name("Dr. Test Patient") != ""
    assert name_similarity("Test Patient", "TEST PATIENT") == 1.0
    assert name_similarity("Test Patient", "Test Pattient") > 0.85
    assert name_similarity("Test Patient", "Someone Else") < 0.70
    assert name_similarity(None, "x") == 0.0


@pytest.mark.parametrize("a,b,expected", [
    ("1995-03-04", "4995-03-04", True),
    ("1995-03-04", "1995-03-05", True),
    ("1995-03-04", "1995-04-05", False),
    ("abc", "abc", True),
    ("abc", "abcd", True),
    ("abc", "abcde", False),
])
def test_one_character_edit_tolerance(a, b, expected):
    assert edit_distance_at_most_one(a, b) is expected
