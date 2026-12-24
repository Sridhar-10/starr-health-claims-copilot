"""Document classification and typed field extraction.

Works on OCR text only (no DB, no network) so it is deterministic and easy to
test.  Every extracted value is an *observation*::

    {"value": ..., "raw": "...", "valid": bool, "snippet": "..."}

``valid`` is False when OCR damaged the value (``2026-11-97``): the raw text
is kept for the reviewer but the value is never repaired or guessed.
"""

import re
import unicodedata
from datetime import date
from difflib import SequenceMatcher

DOC_BILL = "bill"
DOC_DISCHARGE = "discharge_summary"
DOC_CARD = "member_card"
DOC_PRESCRIPTION = "prescription"
DOC_LAB = "lab_report"
DOC_UNKNOWN = "unknown"

PLAN_LABELS = {
    "smart health": "SMART",
    "family floater": "FAMILY",
    "senior care": "SENIOR",
}

NAME_MATCH_THRESHOLD = 0.85
LOW_CONFIDENCE_NAME_THRESHOLD = 0.70

# Only the 3-letter alphabetic prefix of a policy number is repaired for
# look-alike glyphs; the digits are compared exactly.
_PREFIX_FIX = str.maketrans({"$": "S", "5": "S", "7": "T", "1": "I", "0": "O"})
POLICY_NUMBER_RE = re.compile(r"(?<![A-Za-z0-9])([A-Z$5][A-Z7][A-Z]\s?\d{7})(?!\d)")


def _flat(text: str | None) -> str:
    return re.sub(r"\s+", " ", text or "").strip()


def _strip_accents(value: str) -> str:
    return "".join(
        ch for ch in unicodedata.normalize("NFKD", value)
        if not unicodedata.combining(ch)
    )


def normalize_name(value: str | None) -> str:
    """Comparison key for person names (case, accents, OCR look-alikes)."""
    if not value:
        return ""
    text = _strip_accents(value).casefold()
    text = text.translate(str.maketrans({"l": "i", "1": "i", "|": "i", "0": "o"}))
    text = re.sub(r"[^a-z ]", "", text)
    return re.sub(r"\s+", "", text)


def name_similarity(a: str | None, b: str | None) -> float:
    na, nb = normalize_name(a), normalize_name(b)
    if not na or not nb:
        return 0.0
    return SequenceMatcher(None, na, nb).ratio()


def normalize_policy_number(value: str | None) -> str:
    """Upper-case, strip spaces, repair look-alikes in the alpha prefix only."""
    if not value:
        return ""
    compact = re.sub(r"\s+", "", value).upper()
    if len(compact) < 3:
        return compact
    return compact[:3].translate(_PREFIX_FIX) + compact[3:]


def edit_distance_at_most_one(a: str, b: str) -> bool:
    """True when ``a`` and ``b`` differ by at most one inserted/deleted/changed char."""
    if a == b:
        return True
    if abs(len(a) - len(b)) > 1:
        return False
    if len(a) == len(b):
        return sum(x != y for x, y in zip(a, b)) <= 1
    short, long_ = sorted((a, b), key=len)
    return any(long_[:i] + long_[i + 1:] == short for i in range(len(long_)))


def _obs(value, raw, snippet, valid=True) -> dict:
    return {"value": value, "raw": raw, "valid": valid, "snippet": snippet}


POLICY_NUMBER_FORMAT = re.compile(r"[A-Z]{3}\d{7}")


def _policy_obs(raw: str, snippet: str) -> dict:
    """Policy-number observation; malformed OCR tokens are marked invalid."""
    normalized = normalize_policy_number(raw)
    ok = bool(POLICY_NUMBER_FORMAT.fullmatch(normalized))
    return _obs(normalized if ok else None, raw, snippet, valid=ok)


def _date_obs(raw: str | None, snippet: str) -> dict | None:
    if raw is None:
        return None
    token = raw.strip(" :;|.,~-_")
    punctuation_repaired = re.fullmatch(r"(\d{4})[-._/](\d{2})[-._/](\d{2})", token)
    if punctuation_repaired:
        token = "-".join(punctuation_repaired.groups())
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", token):
        try:
            return _obs(date.fromisoformat(token).isoformat(), token, snippet)
        except ValueError:
            pass
    return _obs(None, token, snippet, valid=False)


def _search(pattern: str, text: str, flags=re.IGNORECASE):
    return re.search(pattern, text, flags)


# --------------------------------------------------------------------------
# classification
# --------------------------------------------------------------------------

def classify_document(text: str | None) -> str:
    flat = _flat(text)

    if re.search(r"FINAL\s+BILL|INVOICE", flat, re.I) or re.search(
        r"Amount\s*\(\s*Rs", flat, re.I
    ):
        return DOC_BILL
    if re.search(r"DISCHARGE\s+SUMM", flat, re.I):
        return DOC_DISCHARGE
    if re.search(r"STARR\s+HEALTH\s+INSURAN", flat, re.I) and re.search(
        r"Member|Policy\s*No|Sum\s*insured", flat, re.I
    ):
        return DOC_CARD
    # OCR sometimes drops the card header but keeps the label block.
    if re.search(r"Member\s*[:;]", flat, re.I) and re.search(
        r"Sum\s*insured\s*[:;]", flat, re.I
    ):
        return DOC_CARD
    if re.search(r"Haemoglobin|Platelets|Collected\s*:", flat, re.I):
        return DOC_LAB
    if re.search(r"\bR[xX]\b|\bMBBS\b", flat):
        return DOC_PRESCRIPTION
    return DOC_UNKNOWN


# --------------------------------------------------------------------------
# per-type extraction
# --------------------------------------------------------------------------

_NAME = r"[A-Za-z][A-Za-z .'\-]*?"
_SEP = r"\s*[:;]\s*[:\-—~|._‘'\s]*"


def _split_diagnosis(raw: str) -> tuple[str, str | None]:
    """Split ``"Typhoid fever (A01.0)"`` into text and code.

    A trailing short parenthetical containing a digit is treated as the ICD
    code even when OCR damaged it (``($52.5)``); the damaged code is kept
    verbatim and never repaired.
    """
    raw = raw.strip(" .:;_|-")
    code = re.search(r"\(\s*([^()\s][^()]{0,7}?)\s*[)\]}]?\s*$", raw)
    if code and re.search(r"\d", code.group(1)):
        return raw[: code.start()].strip(" .:;_|-"), re.sub(r"\s", "", code.group(1))
    return raw, None


def extract_bill_fields(text: str) -> dict:
    flat = _flat(text)
    fields: dict = {}

    m = re.match(r"^(.+?)\s*(?:\|\s*GSTIN|\bFINAL\s+BILL)", flat, re.I)
    if m:
        fields["hospital_name"] = _obs(m.group(1).strip(" ‘'|-"), m.group(1), m.group(0))

    for key, pattern in (
        ("bill_number", rf"Bill\s*No{_SEP}(\S+)"),
        ("bill_date", rf"Bill\s*Date{_SEP}(\S+)"),
    ):
        m = _search(pattern, flat)
        if m:
            fields[key] = (
                _date_obs(m.group(1), m.group(0)) if key == "bill_date"
                else _obs(m.group(1).strip(), m.group(1), m.group(0))
            )

    m = _search(rf"Patient{_SEP}({_NAME})\s+Age\b", flat)
    if m:
        fields["patient_name"] = _obs(m.group(1).strip(), m.group(1), m.group(0))

    m = _search(r"Age\s*/\s*Sex\s*[:;]\s*(\d{1,3})\s*/\s*([MFmf])\b", flat)
    if m:
        fields["age"] = _obs(int(m.group(1)), m.group(1), m.group(0))
        fields["sex"] = _obs(m.group(2).upper(), m.group(2), m.group(0))

    m = _search(r"Policy\s*No\s*[:;]\s*(\S+)", flat)
    if m:
        fields["policy_number"] = _policy_obs(m.group(1), m.group(0))

    for key, label in (("admission_date", "Admitted"), ("discharge_date", "Discharged")):
        m = _search(rf"{label}{_SEP}(\S+)", flat)
        if m:
            fields[key] = _date_obs(m.group(1), m.group(0))

    return fields


_DISCHARGE_COLUMNAR_RE = re.compile(
    r"Name\s*[:;]\s*Age\s*[:;]\s*Sex\s*[:;]\s*IP\s*No\s*[:;]\s*"
    r"Date\s+of\s+admission\s*[:;]\s*Date\s+of\s+discharge(?:\s*[:;])*\s*"
    r"Diagnosis\s*[:;]\s*Procedure\s*[:;]\s*Treat\w*\s+doctor\s*[:;]\s*"
    r"(?:Course\s+in\s+hos\w*\s*[:;]\s*)?(?P<rest>.+)$",
    re.IGNORECASE,
)

_DISCHARGE_VALUES_RE = re.compile(
    r"^(?P<name>[A-Za-z][A-Za-z .'\-]*?)\s+(?P<age>\d{1,3})\s*years\s+"
    r"(?P<sex>[MFmf])\s+(?P<ip>\S+)\s+(?P<adm>\S+)\s+(?P<dis>\S+)\s+"
    r"(?P<diag>.+?\(\s*[A-Z]\d{2}(?:\s?\.\s?\d)?\s*\))[.\s]*"
    r"(?P<proc>.+?)\s+(?P<doc>(?:Dr|pr|or)\b\.?\s.+)$",
    re.IGNORECASE,
)


def extract_discharge_fields(text: str) -> dict:
    flat = _flat(text)
    fields: dict = {}

    m = re.match(r"^(.+?)\s*DISCHARGE\s+SUMM", flat, re.I)
    if m:
        fields["hospital_name"] = _obs(m.group(1).strip(" ‘'|-"), m.group(1), m.group(0))

    columnar = _DISCHARGE_COLUMNAR_RE.search(flat)
    values = _DISCHARGE_VALUES_RE.match(columnar.group("rest")) if columnar else None

    if values:
        snippet = values.group(0)
        fields["patient_name"] = _obs(values.group("name").strip(), values.group("name"), snippet)
        fields["age"] = _obs(int(values.group("age")), values.group("age"), snippet)
        fields["sex"] = _obs(values.group("sex").upper(), values.group("sex"), snippet)
        fields["admission_date"] = _date_obs(values.group("adm"), snippet)
        fields["discharge_date"] = _date_obs(values.group("dis"), snippet)
        diag, icd = _split_diagnosis(values.group("diag"))
        fields["diagnosis"] = _obs(diag, values.group("diag"), snippet)
        if icd:
            fields["icd_code"] = _obs(icd, icd, snippet)
        fields["procedure"] = _obs(
            values.group("proc").strip(" .:;_|-"), values.group("proc"), snippet
        )
        return fields

    m = _search(rf"Name{_SEP}({_NAME})[)\]|~\s]*Age\s*[:;]", flat)
    if m:
        fields["patient_name"] = _obs(m.group(1).strip(), m.group(1), m.group(0))

    m = _search(r"Age\s*[:;]\s*[.|;:\s]*(\d{1,3})\s*\.?\s*years", flat)
    if m:
        fields["age"] = _obs(int(m.group(1)), m.group(1), m.group(0))

    m = _search(r"Sex\s*[:;]\s*[:\s]*([MFmf])\b", flat)
    if m:
        fields["sex"] = _obs(m.group(1).upper(), m.group(1), m.group(0))

    for key, label in (
        ("admission_date", r"Date\s+of\s+admission"),
        ("discharge_date", r"Date\s+of\s+discharge"),
    ):
        m = _search(rf"{label}{_SEP}(\S+)", flat)
        if m:
            fields[key] = _date_obs(m.group(1), m.group(0))

    m = _search(
        r"Diagnosis\s*[:;]\s*(.+?)\s*(?:Procedure|Treat\w*\s+doctor|Course\s+in\s+hos\w*)\s*[:;]",
        flat,
    )
    if m:
        diag, icd = _split_diagnosis(m.group(1))
        fields["diagnosis"] = _obs(diag, m.group(1), m.group(0))
        if icd:
            fields["icd_code"] = _obs(icd, icd, m.group(0))

    m = _search(
        r"Procedure\s*[:;]\s*[_.\s]*(.+?)\s*(?:Treat\w*\s+doctor|Course\s+in\s+hos\w*)\s*[:;]",
        flat,
    )
    if m:
        fields["procedure"] = _obs(m.group(1).strip(" .:;_|-"), m.group(1), m.group(0))

    m = _search(r"Course\s+in\s+hospital\s*[:;]\s*(.+)$", flat)
    if m:
        fields["course_in_hospital"] = _obs(m.group(1).strip(), m.group(1), m.group(0))

    return fields


def extract_card_fields(text: str) -> dict:
    flat = _flat(text)
    fields: dict = {}

    pn = POLICY_NUMBER_RE.search(flat)
    if pn:
        fields["policy_number"] = _policy_obs(pn.group(1), pn.group(0))

    m = re.search(r"(?:Star[rt]\s+)?(Smart\s+Health|Family\s+Floater|Senior\s+Care)", flat, re.I)
    if m:
        label = re.sub(r"\s+", " ", m.group(1)).casefold()
        fields["plan_label"] = _obs(m.group(0), m.group(0), m.group(0))
        fields["plan"] = _obs(PLAN_LABELS.get(label), m.group(0), m.group(0))

    m = re.search(r"\b(\d{4}[-._/]\d{2}[-._/]\d{2})\b", flat)
    if m:
        fields["date_of_birth"] = _date_obs(m.group(1), m.group(0))

    m = re.search(r"(?:Rs\.?|₹)\s*([\d,]+)", flat, re.I)
    if m:
        try:
            fields["sum_insured"] = _obs(
                int(m.group(1).replace(",", "")), m.group(1), m.group(0)
            )
        except ValueError:
            pass

    # Row layout:  Member: <name> Policy No: ...
    m = re.search(
        rf"Member\s*[:;]\s*[|~\s]*(?P<n>{_NAME})\s+Policy\s*No\s*[:;]", flat, re.I
    )
    if m and m.group("n").strip():
        fields["patient_name"] = _obs(m.group("n").strip(), m.group("n"), m.group(0))
    elif pn:
        # Column layout: labels first, values after ("... Sum insured: <name> STH...").
        before = flat[: pn.start()]
        labels = list(re.finditer(r"Sum\s*insured\s*[:;]", before, re.I))
        if labels:
            between = before[labels[-1].end():]
            name = re.sub(r"^[|~»\s]+|[|~»\s]+$", "", between)
            if name and re.fullmatch(_NAME, name):
                fields["patient_name"] = _obs(name, name, between.strip())

    return fields


def extract_prescription_fields(text: str) -> dict:
    flat = _flat(text)
    fields: dict = {}

    m = re.search(rf"Name\s*[:;]\s*(?P<n>{_NAME})\s*(?:~|Date\b|$)", flat, re.I)
    if m and m.group("n").strip():
        fields["patient_name"] = _obs(m.group("n").strip(), m.group("n"), m.group(0))

    m = re.search(r"Date\s*[:;]\s*(\S+)", flat, re.I)
    if m:
        fields["prescription_date"] = _date_obs(m.group(1), m.group(0))

    m = re.match(r"^(.+?)\s+MBBS", flat)
    if m:
        fields["doctor"] = _obs(m.group(1).strip(), m.group(1), m.group(0))

    return fields


def extract_lab_fields(text: str) -> dict:
    flat = _flat(text)
    fields: dict = {}

    m = re.search(rf"Patient\s*[:;]\s*(?P<n>{_NAME})[\s_|~]*Collected\s*[:;]", flat, re.I)
    if m:
        fields["patient_name"] = _obs(m.group("n").strip(), m.group("n"), m.group(0))

    m = re.search(r"Collected\s*[:;]\s*(\S+)", flat, re.I)
    if m:
        fields["collection_date"] = _date_obs(m.group(1), m.group(0))

    return fields


EXTRACTORS = {
    DOC_BILL: extract_bill_fields,
    DOC_DISCHARGE: extract_discharge_fields,
    DOC_CARD: extract_card_fields,
    DOC_PRESCRIPTION: extract_prescription_fields,
    DOC_LAB: extract_lab_fields,
}


def extract_document_fields(text: str | None) -> tuple[str, dict]:
    """Return ``(document_type, fields)`` for OCR text."""
    doc_type = classify_document(text)
    extractor = EXTRACTORS.get(doc_type)
    return doc_type, extractor(text or "") if extractor else {}
