import re

from sqlalchemy.orm import Session

from app.models.policy import Policy


COMMON_RULES = {
    "hospitalisation": {
        "clause": "1.1",
        "minimum_hours": 24,
        "day_care_exception": "Annexure II",
    },
    "coverage": {
        "clause": "2.1",
        "covered_expenses": [
            "room_rent",
            "nursing",
            "doctor_fees",
            "surgeon_fees",
            "ot_charges",
            "medicines",
            "implants",
            "consumables",
            "diagnostics",
        ],
    },
    "waiting_periods": {
        "initial": {
            "clause": "3.1",
            "days": 30,
            "accident_exception": True,
        },
        "specific": {
            "clause": "3.2",
            "months": 24,
            "conditions": [
                "cataract",
                "inguinal hernia",
                "knee replacement",
                "hysterectomy",
                "kidney stones",
            ],
        },
    },
    "proportionate_deduction": {
        "clause": "4.2",
        "affected_expenses": [
            "room_rent",
            "nursing",
            "doctor_visit_charges",
            "surgeon_fees",
            "anaesthetist_fees",
            "ot_charges",
        ],
        "excluded_from_reduction": [
            "pharmacy",
            "implants",
            "consumables",
            "diagnostics",
        ],
    },
    "exclusions": {
        "clause": "5.1",
        "non_payable_items": [
            "admission kit",
            "toiletries",
            "attendant charges",
            "documentation charges",
            "gloves",
            "diet charges for attendant",
            "telephone charges",
            "cosmetic charges",
        ],
        "other_exclusions_clause": "5.2",
    },
    "claims": {
        "submission_clause": "7.1",
        "submission_days_after_discharge": 30,
        "further_documents_clause": "7.2",
        "payment_clause": "7.3",
        "payment_days_after_last_document": 30,
        "fraud_clause": "7.4",
        "investigate_duplicate_altered_or_inconsistent_documents": True,
    },
}


PRODUCT_RULES = {
    "STARR-SMART-HEALTH": {
        "room_rent": {
            "clause": "4.1",
            "normal_room_percent_of_sum_insured": 1,
            "icu_percent_of_sum_insured": 2,
        },
        "cataract": {
            "clause": "4.3",
            "limit_per_eye": 40000,
        },
        "copayment": {
            "clause": "6.1",
            "percentage": 10,
            "minimum_age": 61,
        },
    },
    "STARR-FAMILY-FLOATER": {
        "room_rent": {
            "clause": "4.1",
            "normal_room_daily_limit": 6000,
            "icu_daily_limit": 12000,
        },
        "cataract": {
            "clause": "4.3",
            "limit_per_eye": 35000,
        },
        "copayment": {
            "clause": "6.1",
            "percentage": 0,
        },
    },
    "STARR-SENIOR-CARE": {
        "room_rent": {
            "clause": "4.1",
            "normal_room_daily_limit": 5000,
            "icu_daily_limit": 10000,
        },
        "cataract": {
            "clause": "4.3",
            "limit_per_eye": 30000,
        },
        "copayment": {
            "clause": "6.1",
            "percentage": 20,
        },
    },
}



PLAN_TO_PRODUCT = {
    "SMART": "STARR-SMART-HEALTH",
    "FAMILY": "STARR-FAMILY-FLOATER",
    "SENIOR": "STARR-SENIOR-CARE",
}



def build_policy_rules(policy_number: str) -> dict:
    if policy_number not in PRODUCT_RULES:
        raise ValueError(f"Unsupported policy product: {policy_number}")

    return {
        **COMMON_RULES,
        **PRODUCT_RULES[policy_number],
    }


def structure_policy_rules(db: Session, policy: Policy) -> Policy:
    rules = build_policy_rules(policy.policy_number)

    policy.rules = {
        **policy.rules,
        "structured_rules": rules,
    }

    db.commit()
    db.refresh(policy)

    return policy


def structure_all_policies(db: Session) -> list[Policy]:
    policies = db.query(Policy).all()

    for policy in policies:
        structure_policy_rules(db, policy)

    return policies


def resolve_product_code(plan: str) -> str:
    product_code = PLAN_TO_PRODUCT.get(plan.strip().upper())

    if not product_code:
        raise ValueError(f"Unsupported SOAP policy plan: {plan}")

    return product_code

# ---------------------------------------------------------------------------
# Bill category -> policy expense class
# ---------------------------------------------------------------------------
#
# The bill parser and the structured rules use different vocabularies
# (``nursing_charges`` vs ``nursing``; ``doctor_visit_charges`` vs
# ``doctor_fees``; ``pharmacy`` vs ``medicines``).  This table is the single,
# explicit bridge; ``classify_expense`` never silently drops a category.

BILL_CATEGORY_TO_POLICY_CLASS = {
    "room_rent": "room_rent",
    "nursing_charges": "nursing",
    "doctor_visit_charges": "doctor_visit_charges",
    "surgeon_fees": "surgeon_fees",
    "anaesthetist_fees": "anaesthetist_fees",
    "ot_charges": "ot_charges",
    "implants": "implants",
    "pharmacy": "medicines",
    "diagnostics": "diagnostics",
    "consumables": "consumables",
}

# Clause 2.1 lists "doctor and surgeon fees"; the structured rules name the
# visit charge both ``doctor_fees`` (2.1) and ``doctor_visit_charges`` (4.2).
COVERAGE_ALIASES = {"doctor_visit_charges": ("doctor_visit_charges", "doctor_fees")}

# bill category -> the exact wording of the clause 5.1 list entry.
BILL_CATEGORY_TO_NON_PAYABLE_ITEM = {
    "admission_kit": "admission kit",
    "toiletries": "toiletries",
    "attendant_charges": "attendant charges",
    "documentation_charges": "documentation charges",
    "gloves": "gloves",
    "attendant_diet": "diet charges for attendant",
    "telephone_charges": "telephone charges",
    "cosmetic_charges": "cosmetic charges",
}


def classify_expense(category: str, rules: dict) -> dict:
    """Describe how policy ``rules`` treat one bill ``category``.

    Returns ``{"mapped": False}`` for a category the policy has no entry
    for, so the caller can route the claim to review instead of guessing.
    """
    non_payable_item = BILL_CATEGORY_TO_NON_PAYABLE_ITEM.get(category)

    if non_payable_item is not None:
        listed = rules["exclusions"]["non_payable_items"]
        return {
            "mapped": non_payable_item in listed,
            "policy_class": non_payable_item,
            "covered": False,
            "excluded": non_payable_item in listed,
            "exclusion_clause": rules["exclusions"]["clause"],
            "proportionate": False,
        }

    policy_class = BILL_CATEGORY_TO_POLICY_CLASS.get(category)

    if policy_class is None:
        return {"mapped": False, "policy_class": None}

    # Clause 2.1 lists the covered expenses; clause 4.2 additionally names
    # anaesthetist fees as expenses "paid in the same proportion", i.e. as
    # payable.  Coverage is therefore 2.1's list plus the expenses 4.2 names.
    coverage = set(rules["coverage"]["covered_expenses"]) | set(
        rules["proportionate_deduction"]["affected_expenses"]
    )
    covered = any(
        name in coverage
        for name in COVERAGE_ALIASES.get(category, (policy_class,))
    )
    proportionate = (
        policy_class in rules["proportionate_deduction"]["affected_expenses"]
        and policy_class != "room_rent"
    )

    return {
        "mapped": covered,
        "policy_class": policy_class,
        "covered": covered,
        "excluded": False,
        "exclusion_clause": None,
        "proportionate": proportionate,
        "proportionate_clause": rules["proportionate_deduction"]["clause"],
    }


# ---------------------------------------------------------------------------
# Verbatim clause text
# ---------------------------------------------------------------------------

_CLAUSE_START_RE = re.compile(r"(?<![\d.])(\d)\.(\d)\s+(?=[A-Z])")
_SECTION_TAIL_RE = re.compile(r"\s+\d\.\s+[A-Z][A-Za-z ]*$")


def get_clause_text(full_text: str, clause: str) -> str | None:
    """Return the verbatim wording of clause ``clause`` (e.g. ``"4.2"``)."""
    flat = re.sub(r"\s+", " ", full_text or "")
    starts = [
        (f"{m.group(1)}.{m.group(2)}", m.start())
        for m in _CLAUSE_START_RE.finditer(flat)
    ]

    for index, (label, start) in enumerate(starts):
        if label != clause:
            continue

        end = starts[index + 1][1] if index + 1 < len(starts) else len(flat)
        text = flat[start:end].strip()
        return _SECTION_TAIL_RE.sub("", text).strip()

    return None


# ---------------------------------------------------------------------------
# Rules must trace to the wording
# ---------------------------------------------------------------------------

def _inr(value: str) -> int:
    return int(value.replace(",", ""))


def verify_rules_against_wording(rules: dict, full_text: str) -> list[str]:
    """Return human-readable mismatches between structured rules and wording.

    An empty list means every checked number/list in ``rules`` is stated in
    the policy text.  The adjudication engine routes a claim to review when
    this list is not empty rather than pay on rules the wording does not
    support.
    """
    flat = re.sub(r"\s+", " ", full_text or "")
    problems: list[str] = []

    def expect(label: str, ok: bool):
        if not ok:
            problems.append(f"{label} does not match the policy wording")

    # 1.1 hospitalisation
    m = re.search(r"at least (\d+) consecutive hours", flat)
    expect(
        "Clause 1.1 minimum hours",
        bool(m) and int(m.group(1)) == rules["hospitalisation"]["minimum_hours"],
    )

    # 3.1 / 3.2 waiting periods
    m = re.search(r"within (\d+) days of the first policy start", flat)
    expect(
        "Clause 3.1 initial waiting days",
        bool(m) and int(m.group(1)) == rules["waiting_periods"]["initial"]["days"],
    )
    m = re.search(r"after (\d+) months of continuous coverage", flat)
    expect(
        "Clause 3.2 specific waiting months",
        bool(m) and int(m.group(1)) == rules["waiting_periods"]["specific"]["months"],
    )
    spec = re.search(r"Treatment of (.+?) is payable only after", flat)
    if spec:
        wording_conditions = {
            c.strip()
            for c in re.split(r",\s*|\s+and\s+", spec.group(1))
            if c.strip()
        }
        expect(
            "Clause 3.2 condition list",
            wording_conditions == set(rules["waiting_periods"]["specific"]["conditions"]),
        )
    else:
        problems.append("Clause 3.2 condition list not found in the policy wording")

    # 4.1 room rent
    room = rules["room_rent"]
    pct = re.search(
        r"up to (\d+)% of the sum insured per day for a normal room and "
        r"(\d+)% of the sum insured per day for ICU",
        flat,
    )
    fixed = re.search(
        r"up to INR ([\d,]+) per day for a normal room and INR ([\d,]+) per day for ICU",
        flat,
    )
    if "normal_room_percent_of_sum_insured" in room:
        expect(
            "Clause 4.1 room rent percentages",
            bool(pct)
            and int(pct.group(1)) == room["normal_room_percent_of_sum_insured"]
            and int(pct.group(2)) == room["icu_percent_of_sum_insured"],
        )
    else:
        expect(
            "Clause 4.1 room rent daily limits",
            bool(fixed)
            and _inr(fixed.group(1)) == room["normal_room_daily_limit"]
            and _inr(fixed.group(2)) == room["icu_daily_limit"],
        )

    # 4.2 proportionate deduction
    m = re.search(
        r"room rent is paid up to the limit, and (.+?) are paid in the same proportion",
        flat,
    )
    wording_affected = set()
    if m:
        wording_affected = {
            c.strip().casefold().replace(" charges", "").replace(" fees", "")
            for c in re.split(r",\s*|\s+and\s+", m.group(1))
            if c.strip()
        }
    rule_affected = {
        e.replace("_charges", "").replace("_fees", "").replace("_", " ")
        for e in rules["proportionate_deduction"]["affected_expenses"]
        if e != "room_rent"
    }
    expect("Clause 4.2 affected expenses", wording_affected == rule_affected)

    # 4.3 cataract
    m = re.search(r"Cataract surgery is paid up to INR ([\d,]+) per eye", flat)
    expect(
        "Clause 4.3 cataract limit",
        bool(m) and _inr(m.group(1)) == rules["cataract"]["limit_per_eye"],
    )

    # 5.1 non-payable items
    m = re.search(r"The following are not payable: (.+?)\.", flat)
    wording_items = set()
    if m:
        wording_items = {
            c.strip()
            for c in re.split(r",\s*", m.group(1))
            if c.strip()
        }
    expect(
        "Clause 5.1 non-payable items",
        wording_items == set(rules["exclusions"]["non_payable_items"]),
    )

    # 6.1 co-payment
    copay = rules["copayment"]
    if re.search(r"No co-payment applies", flat):
        expect("Clause 6.1 co-payment", copay["percentage"] == 0)
    else:
        m = re.search(r"co-payment of (\d+)% applies", flat)
        age = re.search(r"aged (\d+) or above", flat)
        expect(
            "Clause 6.1 co-payment",
            bool(m)
            and int(m.group(1)) == copay["percentage"]
            and (
                (bool(age) and int(age.group(1)) == copay.get("minimum_age"))
                or (not age and "minimum_age" not in copay)
            ),
        )

    return problems
