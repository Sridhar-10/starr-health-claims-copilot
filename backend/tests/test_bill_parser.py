from decimal import Decimal

import pytest

from app.services.bill_parser import (
    classify_label,
    clean_label,
    classify_room_label,
    extract_bill_line_items,
    parse_amount,
    parse_room_header,
)

from .helpers import bill_text

D = Decimal


@pytest.mark.parametrize("raw,expected", [
    ("1,200.00", "1200.00"),
    ("139, 300.00", "139300.00"),       # OCR space inside a thousands group
    ("5,000", "5000.00"),
    ("108,450.00", "108450.00"),
])
def test_parse_amount_tolerates_ocr_spacing(raw, expected):
    assert parse_amount(raw) == D(expected)


@pytest.mark.parametrize("label,category", [
    ("Room rent", "room_rent"),
    ("Nursing charges", "nursing_charges"),
    ("Pharmacy", "pharmacy"),
    ("Diet charges for attendant", "attendant_diet"),
    ("Gloves", "gloves"),
    ("Anaesthetist fees", "anaesthetist_fees"),
    ("Anesthetist fees", "anaesthetist_fees"),   # spelling variant
])
def test_known_labels_are_classified(label, category):
    assert classify_label(clean_label(label))[0] == category


def test_ocr_punctuation_and_stray_characters_are_cleaned():
    assert clean_label("| OT charges f") == "ot charges"
    assert clean_label("Nursing   charges:") == "nursing charges"


def test_unknown_label_is_left_unclassified_not_guessed():
    assert classify_label(clean_label("Mystery fee"))[0] is None


def test_one_character_ocr_slip_in_a_label_is_still_recognised():
    category, kind = classify_label(clean_label("Pharmcy"))
    assert category == "pharmacy"
    assert kind != "exact"


@pytest.mark.parametrize("label,expected", [
    ("Single room", "normal"), ("Semi-private", None), ("ICU", "icu"),
    ("Intensive Care Unit", "icu"), ("Presidential suite", None), (None, None),
])
def test_room_labels(label, expected):
    assert classify_room_label(label) == expected


def test_room_header_is_parsed():
    room = parse_room_header("... Room: Single room @ Rs 5,000/day x 6 Particulars ...")
    assert room["daily_rate"] == D("5000.00") and room["days"] == 6
    assert room["room_class"] == "normal"


def test_clean_bill_reconciles_exactly():
    parsed = extract_bill_line_items(bill_text({"room_rent": 30000, "pharmacy": 5300}))

    assert parsed["total"] == D("35300.00")
    assert parsed["subtotal"] == D("35300.00")
    assert parsed["exact_match"] is True
    assert parsed["complete"] is True
    assert parsed["reconciliation_status"] == "reconciled"
    assert parsed["items"] == {"room_rent": D("30000.00"), "pharmacy": D("5300.00")}
    assert "Pharmacy 5,300.00" in parsed["evidence"]["pharmacy"]


def test_total_that_disagrees_with_the_lines_is_not_reconciled():
    parsed = extract_bill_line_items(
        bill_text({"room_rent": 30000, "pharmacy": 5300}, total=36300)
    )
    assert parsed["difference"] == D("1000.00")
    assert parsed["arithmetic_reconciled"] is False
    assert parsed["reconciliation_status"] == "review_required"


def test_sub_rupee_ocr_noise_is_tolerated_but_recorded():
    parsed = extract_bill_line_items(
        bill_text({"room_rent": 30000}, total=30000).replace("30,000.00", "30,000.90", 1)
    )
    assert parsed["arithmetic_reconciled"] is True      # < Rs 1
    assert parsed["exact_match"] is False
    assert parsed["paise_anomalies"][0]["printed"].endswith("30,000.90")


def test_comma_read_for_the_decimal_point_is_tolerated_and_reconciles():
    """Seen with another Tesseract build: ``3,400.00`` came back as ``3,400,00``."""
    text = bill_text({"room_rent": 30000, "consumables": 3400, "toiletries": 400}, total=33800)
    noisy = text.replace("3,400.00", "3,400,00", 1)
    assert "3,400,00" in noisy

    parsed = extract_bill_line_items(noisy)

    assert {line["label"]: line["amount"] for line in parsed["lines"]}["consumables"] == D("3400.00")
    assert parsed["unclassified"] == []
    assert parsed["arithmetic_reconciled"] is True
    assert parsed["complete"] is True


def test_only_a_comma_followed_by_00_is_read_as_a_decimal_point():
    """``3,400,50`` is not repaired: the stray ``,50`` ends up as an unrecognised
    row that forces review instead of being guessed at."""
    text = bill_text({"room_rent": 30000, "consumables": 3400, "toiletries": 400}, total=33800)
    parsed = extract_bill_line_items(text.replace("3,400.00", "3,400,50", 1))

    assert parsed["unclassified"] != []
    assert parsed["complete"] is False


def test_rupee_difference_is_not_noise():
    parsed = extract_bill_line_items(
        bill_text({"room_rent": 30000}, total=30002)
    )
    assert parsed["arithmetic_reconciled"] is False


def test_unrecognised_row_is_reported():
    parsed = extract_bill_line_items(
        bill_text({"room_rent": 5000}, extra_rows="Mystery fee 500.00", total=5500)
    )
    assert [u["label"] for u in parsed["unclassified"]] == ["mystery fee"]
    assert parsed["all_lines_classified"] is False
    assert parsed["complete"] is False
    assert parsed["arithmetic_reconciled"] is True      # money adds up, but a row is unknown


def test_repeated_category_is_flagged_and_summed():
    parsed = extract_bill_line_items(
        bill_text({"room_rent": 5000}, extra_rows="Pharmacy 100.00 Pharmacy 100.00", total=5200)
    )
    assert parsed["duplicate_categories"] == ["pharmacy"]
    assert parsed["items"]["pharmacy"] == D("200.00")
    assert parsed["complete"] is False


def test_second_total_is_flagged():
    text = bill_text({"room_rent": 5000}) + " TOTAL 5,000.00"
    assert extract_bill_line_items(text)["multiple_totals"] is True


def test_text_without_a_table_yields_no_lines_and_no_total():
    parsed = extract_bill_line_items("Just some words with no table at all")
    assert parsed["lines"] == [] and parsed["total"] is None
    assert parsed["complete"] is False
    assert extract_bill_line_items(None)["lines"] == []
