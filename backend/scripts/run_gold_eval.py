"""End-to-end evaluation against the assignment claims and the 20-claim gold set.

    cd backend
    python scripts/eval_db.py create
    export DATABASE_URL=<url of the eval database>   # see README
    STORAGE_DIR=../storage/eval_claims python scripts/run_gold_eval.py \
        --soap-cache /path/to/cache.json

What it does
------------
Runs every claim in ``claims_index.json`` through the *production* path:
store file -> OCR -> structured extraction -> SOAP member lookup -> engine ->
persistence, then scores the 20 gold-set claims.  The gold set is read here
only, to score; the engine never sees it.

Safety
------
* refuses to run unless the database name ends in ``_eval`` or ``_test``;
* never submits a decision to the SOAP service (read-only ``GetPolicy`` only);
* writes the report with claim ids and amounts only (no patient names).
"""

import argparse
import asyncio
import json
import os
import sys
import time
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

# Make ``app`` importable when run as ``python scripts/run_gold_eval.py``.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def parse_args():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", default=str(ROOT / "data" / "assignment"))
    parser.add_argument("--soap-cache", help="JSON cache of GetPolicy results (read; written if missing)")
    parser.add_argument("--report", default=str(ROOT / "docs" / "EVALUATION.md"))
    parser.add_argument("--json-out", help="optional machine-readable results file")
    parser.add_argument("--claims", nargs="*", help="limit to these claim ids")
    parser.add_argument("--strict-approve", action="store_true",
                        help="label APPROVE only when paid in full (no 5.1 tolerance)")
    return parser.parse_args()


class CachedSOAP:
    """Read-through cache around the real SOAP client (GetPolicy only)."""

    def __init__(self, path: str | None, live):
        self.path, self.live = path, live
        self.cache = json.loads(Path(path).read_text()) if path and Path(path).exists() else {}

    async def get_policy(self, policy_number: str):
        entry = self.cache.get(policy_number)
        if entry is not None:
            if entry["ok"]:
                return entry["policy"]
            from app.services.soap_client import SOAPFaultError
            raise SOAPFaultError("POLICY_NOT_FOUND", entry.get("error", ""))

        policy = await self.live.get_policy(policy_number)
        self.cache[policy_number] = {"ok": True, "policy": policy}
        if self.path:
            Path(self.path).write_text(json.dumps(self.cache, indent=1))
        return policy

    async def close(self):
        await self.live.close()


def main():
    args = parse_args()

    from sqlalchemy.engine import make_url
    from app.core.config import settings

    db_name = make_url(settings.database_url).database or ""
    if not db_name.endswith(("_eval", "_test")):
        sys.exit(f"Refusing to run against database '{db_name}': use an *_eval or *_test database.")

    if not os.environ.get("STORAGE_DIR"):
        sys.exit("Set STORAGE_DIR to a directory outside storage/claims for evaluation files.")

    from app.core.database import SessionLocal
    from app.models.claim import Claim
    from app.services import adjudication_service as svc
    from app.services.adjudication_engine import EngineConfig
    from app.services.document_storage import store_document
    from app.services.eval_service import deciding_clauses
    from app.services.soap_client import StarrSOAPClient
    from ingest_policies import ensure_policies   # same directory

    data_dir = Path(args.data_dir)
    index = json.loads((data_dir / "claims_index.json").read_text())
    gold = {g["claim_id"]: g for g in json.loads((data_dir / "gold_set_20.json").read_text())}
    if args.claims:
        index = [e for e in index if e["claim_id"] in args.claims]

    config = EngineConfig(approve_deduction_tolerance_pct=Decimal(0)) if args.strict_approve else EngineConfig()

    async def run():
        db = SessionLocal()
        ensure_policies(db, data_dir / "policies")
        soap = CachedSOAP(args.soap_cache, StarrSOAPClient())
        rows = []
        started = time.time()

        try:
            for entry in index:
                number = entry["claim_id"]
                claim = db.query(Claim).filter(Claim.claim_number == number).first()
                if claim is None:
                    claim = Claim(claim_number=number, policy_number=entry["policy_number"])
                    db.add(claim)
                    db.commit()
                    db.refresh(claim)
                    for filename in entry["files"]:
                        path = data_dir / "claims" / number / filename
                        store_document(db, claim, filename, path.read_bytes())
                    db.refresh(claim)

                await asyncio.to_thread(svc.ensure_extractions, db, claim)
                try:
                    outcome = await svc.run_adjudication(db, claim, soap, actor="gold-eval", config=config)
                except Exception as exc:  # noqa: BLE001
                    rows.append({"claim_id": number, "error": f"{type(exc).__name__}: {exc}"})
                    print(f"{number}: ERROR {type(exc).__name__}", flush=True)
                    continue

                adj = outcome["adjudication"]
                rows.append({
                    "claim_id": number,
                    "decision": adj.decision.lower(),
                    "payable_amount": float(adj.payable_amount),
                    "billed_amount": float(adj.billed_amount),
                    "clauses": deciding_clauses(adj),
                    "review_codes": [r["code"] for r in (adj.review_reasons or [])],
                    "flags": sorted({f.flag_type for f in claim.fraud_flags if f.severity != "low"}),
                })
                print(f"{number}: {adj.decision} {adj.payable_amount}", flush=True)
        finally:
            await soap.close()
            db.close()

        return rows, time.time() - started

    rows, seconds = asyncio.run(run())

    # ----------------------------------------------------------------- score
    scored = []
    for row in rows:
        g = gold.get(row["claim_id"])
        if not g or "error" in row:
            continue
        amount_exact = abs(row["payable_amount"] - g["payable_amount"]) < 0.005
        amount_close = abs(row["payable_amount"] - g["payable_amount"]) <= 1
        decision_ok = row["decision"] == g["decision"]
        engine_calc = {c for c in row["clauses"] if not c.startswith("7.")}
        gold_calc = set(g["policy_clauses"])
        scored.append({
            "claim_id": row["claim_id"], "decision_ok": decision_ok,
            "amount_exact": amount_exact, "amount_close": amount_close,
            "clauses_exact": engine_calc == gold_calc,
            "clauses_cover_gold": gold_calc <= engine_calc,
            "engine": (row["decision"], row["payable_amount"], sorted(engine_calc)),
            "gold": (g["decision"], g["payable_amount"], sorted(gold_calc)),
        })

    def pct(key):
        return f"{sum(s[key] for s in scored)}/{len(scored)}"

    summary = {
        "claims_run": len(rows), "errors": [r for r in rows if "error" in r],
        "gold_scored": len(scored),
        "decision_match": pct("decision_ok"), "amount_exact": pct("amount_exact"),
        "amount_within_1": pct("amount_close"),
        "clauses_exact": pct("clauses_exact"), "clauses_cover_gold": pct("clauses_cover_gold"),
        "seconds": round(seconds),
    }
    print(json.dumps(summary, indent=1, default=str))

    by_decision = {}
    for row in rows:
        if "error" not in row:
            by_decision[row["decision"]] = by_decision.get(row["decision"], 0) + 1

    if args.json_out:
        Path(args.json_out).write_text(json.dumps({"summary": summary, "rows": rows, "scored": scored}, indent=1, default=str))

    lines = [
        "# Gold-set evaluation", "",
        f"Run through the production pipeline (OCR -> extraction -> SOAP lookup -> engine -> DB) on an "
        f"isolated database; {len(rows)} claims processed, "
        f"{'strict' if args.strict_approve else 'default'} APPROVE labelling. "
        f"(Stored OCR text is reused when a claim was already processed in that database.)", "",
        "| Metric | Result |", "|---|---|",
        f"| Decision match (20 gold) | {summary['decision_match']} |",
        f"| Payable amount exact | {summary['amount_exact']} |",
        f"| Payable amount within INR 1 | {summary['amount_within_1']} |",
        f"| Calculation clauses exactly equal | {summary['clauses_exact']} |",
        f"| Gold clauses all cited | {summary['clauses_cover_gold']} |",
        f"| Processing errors | {len(summary['errors'])} |", "",
        "Decisions across all processed claims: " + ", ".join(f"{k} {v}" for k, v in sorted(by_decision.items())) + ".", "",
        "## Gold-set claims", "",
        "| Claim | Engine | Gold | Decision | Amount | Clauses |", "|---|---|---|---|---|---|",
    ]
    for s in scored:
        e, g = s["engine"], s["gold"]
        lines.append(
            f"| {s['claim_id']} | {e[0]} {e[1]:,.0f} {','.join(e[2])} | {g[0]} {g[1]:,.0f} {','.join(g[2])} | "
            f"{'OK' if s['decision_ok'] else 'MISS'} | {'OK' if s['amount_exact'] else ('±1' if s['amount_close'] else 'MISS')} | "
            f"{'OK' if s['clauses_exact'] else ('superset' if s['clauses_cover_gold'] else 'MISS')} |")
    lines += [
        "", "## How to read these numbers", "",
        "The gold set was used while building the engine, so this is an **in-sample** result, not an "
        "independent accuracy estimate. Four conventions were chosen or calibrated against it because "
        "the policy wording does not settle them:", "",
        "1. **Per-line rounding.** Each proportionately reduced line is rounded half-up to a whole rupee "
        "before summing. CLM010 (44,145) and CLM015 (59,845) only match this way; exact arithmetic is off by INR 1. "
        "Switch: `EngineConfig.round_reduced_lines_to_rupee`.",
        "2. **APPROVE vs PARTIAL label.** The assignment README (data/assignment/README.md) says approve means pay in full, yet gold labels some claims "
        "APPROVE when only clause 5.1 items (<= 5% of the bill) were removed. The engine does the same; "
        "`--strict-approve` (tolerance 0) relabels those PARTIAL (14/20 decisions, amounts unchanged). "
        "Switch: `EngineConfig.approve_deduction_tolerance_pct`.",
        "3. **One-night stays.** Clause 1.1 needs 24 consecutive hours but the documents carry dates only. A stay "
        "that spans two dates with at least one room-day billed is accepted, with the assumption recorded; "
        "same-day stays go to QUERY because Annexure II (day-care list) is not in the supplied wordings. "
        "Switch: `EngineConfig.accept_billed_room_day_for_one_night_stay`.",
        "4. **QUERY carries an indicative amount**, as the gold set does. It is flagged `indicative` and is not "
        "an authorisation to pay.", "",
        "Other limits: the network flag has no payout effect (the wording attaches none); SOAP does not expose "
        "prior utilisation, so clause 1.3 uses sum insured less claims adjudicated in this system and says so; "
        "claim timeliness (7.1) is not evaluated because no submission date exists in the data.", "",
        "Regression guard: `STARR_GOLD_EVAL_DATABASE_URL=... pytest backend/tests/test_gold_regression.py`.",
    ]
    Path(args.report).write_text("\n".join(lines) + "\n")
    print(f"report written to {args.report}")


if __name__ == "__main__":
    main()
