"""Hospital bill parser.

Turns the OCR text of a final bill into typed, traceable line items.

Design rules
------------
* Every priced row between the ``Amount (Rs)`` header and the ``TOTAL`` row
  becomes a line.  A row whose label is not recognised is kept as an
  *unclassified* line (it still counts towards the arithmetic) and forces
  review; nothing is silently dropped.
* OCR noise in amounts (``139, 300.00``, ``35,000. 00``) is tolerated when
  *reading* a number, never when *deciding* something.  Fractions other than
  ``.00`` are recorded as ``paise_anomalies`` so a reviewer can see them.
* Arithmetic reconciliation (lines vs printed total) is reported separately
  from classification completeness.
"""

import re
import unicodedata
from decimal import Decimal, InvalidOperation
from difflib import SequenceMatcher

# A printed total that differs from the line sum by less than this is treated
# as OCR fraction noise (e.g. ``97,000.60`` read for ``97,000.00``) rather than
# as an altered bill.  Anything at or above one rupee is a real mismatch.
RECONCILIATION_TOLERANCE = Decimal("1.00")

FUZZY_LABEL_CUTOFF = 0.88

# category -> accepted normalised labels (matched in full, after cleaning).
LABEL_ALIASES: dict[str, tuple[str, ...]] = {
    "room_rent": ("room rent", "room charges", "room"),
    "nursing_charges": ("nursing charges", "nursing"),
    "doctor_visit_charges": (
        "doctor visit charges",
        "doctor visit",
        "doctor visits",
        "doctor visit fees",
    ),
    "surgeon_fees": ("surgeon fees", "surgeon charges", "surgeon fee"),
    "anaesthetist_fees": (
        "anaesthetist fees",
        "anesthetist fees",
        "anaesthetist charges",
        "anaesthesia charges",
    ),
    "ot_charges": ("ot charges", "operation theatre charges", "ot"),
    "implants": ("implants", "implant", "implant charges"),
    "pharmacy": ("pharmacy", "pharmacy charges", "medicines"),
    "diagnostics": ("diagnostics", "diagnostic charges", "investigations"),
    "consumables": ("consumables", "consumable charges"),
    # --- clause 5.1 non-payable items ---
    "admission_kit": ("admission kit",),
    "toiletries": ("toiletries",),
    "attendant_charges": ("attendant charges", "attendant"),
    "documentation_charges": ("documentation charges", "documentation"),
    "gloves": ("gloves", "glove"),
    "attendant_diet": (
        "diet charges for attendant",
        "attendant diet",
        "attendant diet charges",
    ),
    "telephone_charges": ("telephone charges", "telephone"),
    "cosmetic_charges": ("cosmetic charges", "cosmetic"),
}

BILL_ITEM_PATTERNS = {  # kept for backwards compatibility with callers
    category: aliases[0] for category, aliases in LABEL_ALIASES.items()
}

_ALIAS_TO_CATEGORY = {
    alias: category
    for category, aliases in LABEL_ALIASES.items()
    for alias in aliases
}

# Room labels that the bill itself uses; anything else stays unknown.
NORMAL_ROOM_LABELS = {
    "single room",
    "private room",
    "semi private room",
    "semi-private room",
    "twin sharing room",
    "double room",
    "shared room",
    "general ward",
    "standard room",
}
ICU_ROOM_LABELS = {"icu", "iccu", "ccu", "nicu", "picu", "intensive care unit"}

# 12,345.00 | 139, 300.00 | 35,000. 00 | 107 , 400.90 | 450 (no fraction)
# | 3,400,00 (a comma OCR'd in place of the decimal point; only ``,00`` is
# accepted that way, any other ``,dd`` is left alone and goes to review).
AMOUNT_RE = re.compile(
    r"(?<![\d.,])"
    r"(?P<int>\d{1,3}(?:\s?,\s?\d{3})+|\d{3,})"
    r"(?:\s?\.\s?(?P<frac>\d{2})|,(?=00(?!\d))(?P<frac_comma>00))?"
    r"(?!\d)"
)

TABLE_HEADER_RE = re.compile(r"Amount\s*\(\s*Rs\.?\s*\)", re.IGNORECASE)
TOTAL_RE = re.compile(r"\bTOTAL\b", re.IGNORECASE)

ROOM_RE = re.compile(
    r"Room\s*:\s*(?P<label>[A-Za-z][A-Za-z \-]*?)\s*@\s*"
    r"(?:Rs\.?|₹|INR)?\s*:?\s*"
    r"(?P<rate>\d{1,3}(?:\s?,\s?\d{3})*|\d+)(?:\s?\.\s?(?P<frac>\d{1,2}))?"
    r"\s*/\s*day\s*[x×X]\s*(?P<days>\d+)",
    re.IGNORECASE,
)


def parse_amount(value: str) -> Decimal:
    """Parse ``'139, 300.00'`` style text into a Decimal."""
    cleaned = re.sub(r"[\s,]", "", value)
    try:
        return Decimal(cleaned)
    except InvalidOperation as exc:
        raise ValueError(f"Invalid bill amount: {value}") from exc


def amount_from_match(match: re.Match) -> Decimal:
    """The value of an ``AMOUNT_RE`` match (integer part + optional fraction)."""
    fraction = match.group("frac") or match.group("frac_comma")
    digits = re.sub(r"[\s,]", "", match.group("int"))
    return Decimal(f"{digits}.{fraction}" if fraction else digits)


def _strip_accents(value: str) -> str:
    decomposed = unicodedata.normalize("NFKD", value)
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch))


def clean_label(raw: str) -> str:
    """Normalise an OCR'd row label.

    Removes table punctuation, accents and stray one-character tokens that
    OCR leaves around a label (``"OT charges f"`` -> ``"ot charges"``).
    """
    text = _strip_accents(raw)
    text = re.sub(r"[|:;.,‘’'\"`~_*¢=\-]+", " ", text)
    tokens = text.split()
    while tokens and len(tokens[-1]) == 1:
        tokens.pop()
    while tokens and len(tokens[0]) == 1:
        tokens.pop(0)
    return " ".join(tokens).casefold()


def classify_label(label: str) -> tuple[str | None, str]:
    """Return ``(category, match_kind)`` for a cleaned label."""
    if not label:
        return None, "unclassified"

    if label in _ALIAS_TO_CATEGORY:
        return _ALIAS_TO_CATEGORY[label], "exact"

    best_alias, best_score = None, 0.0
    for alias in _ALIAS_TO_CATEGORY:
        score = SequenceMatcher(None, label, alias).ratio()
        if score > best_score:
            best_alias, best_score = alias, score

    if best_alias and best_score >= FUZZY_LABEL_CUTOFF:
        return _ALIAS_TO_CATEGORY[best_alias], "fuzzy"

    return None, "unclassified"


def classify_room_label(label: str | None) -> str | None:
    """Map the bill's room label to ``'normal'`` / ``'icu'`` or ``None``."""
    if not label:
        return None

    normalized = re.sub(r"\s+", " ", label).strip().casefold()

    if normalized in ICU_ROOM_LABELS:
        return "icu"
    if normalized in NORMAL_ROOM_LABELS:
        return "normal"

    return None


def parse_room_header(text: str) -> dict | None:
    match = ROOM_RE.search(text)

    if not match:
        return None

    rate = parse_amount(match.group("rate"))

    return {
        "label": match.group("label").strip(),
        "room_class": classify_room_label(match.group("label")),
        "daily_rate": rate,
        "days": int(match.group("days")),
        "evidence": match.group(0).strip(),
    }


def _table_region(text: str) -> tuple[str, int | None]:
    """Return the text of the line-item table and the offset of its TOTAL."""
    header = TABLE_HEADER_RE.search(text)
    start = header.end() if header else 0

    totals = [m for m in TOTAL_RE.finditer(text, start)]

    if not totals:
        return text[start:], None

    return text[start: totals[0].start()], totals[0].start()


def extract_bill_line_items(text: str) -> dict:
    normalized_text = re.sub(r"\s+", " ", text or "")

    region, total_offset = _table_region(normalized_text)

    lines: list[dict] = []
    paise_anomalies: list[dict] = []
    cursor = 0

    for match in AMOUNT_RE.finditer(region):
        raw_label = region[cursor: match.start()]
        cursor = match.end()

        label = clean_label(raw_label)
        category, match_kind = classify_label(label)
        amount = amount_from_match(match)
        fraction = match.group("frac")
        anomaly = fraction is not None and fraction != "00"

        evidence = re.sub(
            r"\s+", " ", f"{raw_label.strip()} {match.group(0)}"
        ).strip(" |:;")

        line = {
            "label": label,
            "category": category,
            "amount": amount,
            "evidence": evidence,
            "match": match_kind,
            "paise_anomaly": anomaly,
        }
        lines.append(line)

        if anomaly:
            paise_anomalies.append(
                {"label": label, "printed": match.group(0).strip()}
            )

    # --- printed total -------------------------------------------------
    total = None
    total_evidence = None
    multiple_totals = False

    if total_offset is not None:
        tail = normalized_text[total_offset:]
        total_matches = [m for m in TOTAL_RE.finditer(tail)]
        multiple_totals = len(total_matches) > 1

        amount_after_total = AMOUNT_RE.search(
            tail, total_matches[0].end()
        )
        # The amount must follow TOTAL closely (``TOTAL ; 108,450.00``).
        if amount_after_total and (
            amount_after_total.start() - total_matches[0].end() <= 6
        ):
            total = amount_from_match(amount_after_total)
            total_evidence = tail[
                total_matches[0].start(): amount_after_total.end()
            ].strip()

    # --- aggregate by category (compat keys) ---------------------------
    items: dict[str, Decimal] = {}
    evidence: dict[str, str] = {}
    duplicate_categories: list[str] = []

    for line in lines:
        category = line["category"]
        if category is None:
            continue
        if category in items:
            duplicate_categories.append(category)
            items[category] += line["amount"]
        else:
            items[category] = line["amount"]
            evidence[category] = line["evidence"]

    unclassified = [line for line in lines if line["category"] is None]

    subtotal = sum((line["amount"] for line in lines), Decimal("0.00"))
    difference = total - subtotal if total is not None else None

    arithmetic_reconciled = (
        total is not None
        and bool(lines)
        and abs(difference) < RECONCILIATION_TOLERANCE
    )
    all_lines_classified = bool(lines) and not unclassified

    complete = (
        arithmetic_reconciled
        and all_lines_classified
        and not multiple_totals
        and not duplicate_categories
    )

    return {
        "lines": lines,
        "items": items,
        "evidence": evidence,
        "unclassified": unclassified,
        "duplicate_categories": sorted(set(duplicate_categories)),
        "paise_anomalies": paise_anomalies,
        "total": total,
        "total_evidence": total_evidence,
        "multiple_totals": multiple_totals,
        "subtotal": subtotal,
        "difference": difference,
        "room": parse_room_header(normalized_text),
        "arithmetic_reconciled": arithmetic_reconciled,
        "all_lines_classified": all_lines_classified,
        "exact_match": difference == Decimal("0") if difference is not None else False,
        # ``complete`` = arithmetic reconciles AND every row was recognised
        # AND there is one total and no repeated category.
        "complete": complete,
        "reconciliation_status": (
            "reconciled" if complete else "review_required"
        ),
    }
