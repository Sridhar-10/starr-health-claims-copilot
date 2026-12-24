import pathlib

import pytest

from app.services.bill_parser import _ALIAS_TO_CATEGORY
from app.services.policy_rules_service import (
    BILL_CATEGORY_TO_NON_PAYABLE_ITEM,
    BILL_CATEGORY_TO_POLICY_CLASS,
    build_policy_rules,
    classify_expense,
    get_clause_text,
    resolve_product_code,
    verify_rules_against_wording,
)

from .helpers import FAMILY, SENIOR, SMART, wording

PRODUCTS = [SMART, FAMILY, SENIOR]


@pytest.mark.parametrize("product", PRODUCTS)
def test_synthetic_wording_agrees_with_the_structured_rules(product):
    assert verify_rules_against_wording(build_policy_rules(product), wording(product)) == []


def test_a_wrong_rule_value_is_detected():
    rules = build_policy_rules(FAMILY)
    rules["copayment"] = {**rules["copayment"], "percentage": 20}
    assert any("co-pay" in m.lower() or "6.1" in m for m in
               verify_rules_against_wording(rules, wording(FAMILY)))


def test_a_changed_wording_is_detected():
    changed = wording(SENIOR).replace("INR 5,000 per day", "INR 4,500 per day")
    assert verify_rules_against_wording(build_policy_rules(SENIOR), changed)


def test_empty_wording_cannot_verify():
    assert verify_rules_against_wording(build_policy_rules(SMART), "")


@pytest.mark.parametrize("category", sorted(set(_ALIAS_TO_CATEGORY.values())))
def test_every_category_the_bill_parser_can_emit_is_mapped(category):
    """A new parser category without a policy mapping would silently drop money."""
    known = set(BILL_CATEGORY_TO_POLICY_CLASS) | set(BILL_CATEGORY_TO_NON_PAYABLE_ITEM)
    assert category in known


@pytest.mark.parametrize("product", PRODUCTS)
def test_all_payable_categories_are_covered_in_every_product(product):
    rules = build_policy_rules(product)
    for category in BILL_CATEGORY_TO_POLICY_CLASS:
        info = classify_expense(category, rules)
        assert info["mapped"] and info["covered"], category


@pytest.mark.parametrize("product", PRODUCTS)
def test_all_excluded_categories_are_listed_in_clause_5_1(product):
    rules = build_policy_rules(product)
    for category in BILL_CATEGORY_TO_NON_PAYABLE_ITEM:
        info = classify_expense(category, rules)
        assert info["excluded"] and info["exclusion_clause"] == "5.1", category


def test_anaesthetist_fees_are_covered_via_clause_4_2():
    rules = build_policy_rules(SMART)
    assert "anaesthetist_fees" not in rules["coverage"]["covered_expenses"]
    info = classify_expense("anaesthetist_fees", rules)
    assert info["covered"] and info["proportionate"]


def test_pharmacy_consumables_implants_diagnostics_are_never_proportionate():
    rules = build_policy_rules(SMART)
    for category in ("pharmacy", "consumables", "implants", "diagnostics", "room_rent"):
        assert classify_expense(category, rules)["proportionate"] is False


def test_unknown_category_is_unmapped():
    assert classify_expense("mystery", build_policy_rules(SMART)) == {
        "mapped": False, "policy_class": None,
    }


def test_clause_text_is_verbatim_and_bounded():
    text = wording(SMART)
    assert get_clause_text(text, "6.1").startswith("6.1 A co-payment of 10%")
    assert "7.1" not in get_clause_text(text, "6.1")
    assert get_clause_text(text, "4.3").endswith("after other deductions.")
    assert get_clause_text(text, "9.9") is None
    assert get_clause_text("", "1.1") is None


@pytest.mark.parametrize("plan,product", [
    ("SMART", SMART), ("FAMILY", FAMILY), ("SENIOR", SENIOR),
])
def test_plan_codes_resolve_to_products(plan, product):
    assert resolve_product_code(plan) == product


def test_unknown_plan_is_an_error_not_a_default():
    with pytest.raises(Exception):
        resolve_product_code("PLATINUM")


POLICY_DIR = pathlib.Path(__file__).resolve().parents[2] / "data" / "assignment" / "policies"
REAL = {
    SMART: POLICY_DIR / "smart_policy_wording.pdf",
    FAMILY: POLICY_DIR / "family_policy_wording.pdf",
    SENIOR: POLICY_DIR / "senior_policy_wording.pdf",
}


@pytest.mark.skipif(
    not all(path.exists() for path in REAL.values()),
    reason="supplied policy PDFs (data/, git-ignored) are not in this checkout",
)
@pytest.mark.parametrize("product", PRODUCTS)
def test_real_policy_wordings_agree_with_the_rules(product):
    """Integration: the supplied wordings must verify clean against the rules."""
    from app.services.policy_ingestion_service import extract_policy_text

    text = extract_policy_text(str(REAL[product]))
    assert verify_rules_against_wording(build_policy_rules(product), text) == []
    assert get_clause_text(text, "5.1")
    assert get_clause_text(text, "6.1")
