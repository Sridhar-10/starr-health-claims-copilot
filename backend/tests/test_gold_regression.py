"""Opt-in regression guard over the supplied gold set.

Runs ``scripts/run_gold_eval.py`` (the full production path: OCR ->
extraction -> SOAP lookup -> engine -> database) against an isolated
evaluation database.  Skipped unless you opt in:

    STARR_GOLD_EVAL_DATABASE_URL=postgresql+psycopg://.../starr_claims_eval \
    [STARR_GOLD_SOAP_CACHE=/path/to/policies.json] pytest tests/test_gold_regression.py

The thresholds below are the figures the engine achieves today.  They guard
against regressions; they are not an independent measure of accuracy (the
gold set informed three of the engine's documented conventions, see
docs/EVALUATION.md).
"""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from sqlalchemy.engine import make_url

BACKEND = Path(__file__).resolve().parents[1]
DATA = BACKEND.parent / "data" / "assignment"
EVAL_URL = os.environ.get("STARR_GOLD_EVAL_DATABASE_URL")

pytestmark = pytest.mark.skipif(
    not EVAL_URL or not (DATA / "gold_set_20.json").exists(),
    reason="set STARR_GOLD_EVAL_DATABASE_URL (an *_eval database) and provide data/assignment",
)


def test_gold_set_regression(tmp_path):
    assert make_url(EVAL_URL).database.endswith(("_eval", "_test")), "refusing a non-evaluation database"

    out, report = tmp_path / "gold.json", tmp_path / "report.md"
    command = [sys.executable, "scripts/run_gold_eval.py",
               "--json-out", str(out), "--report", str(report)]
    if os.environ.get("STARR_GOLD_SOAP_CACHE"):
        command += ["--soap-cache", os.environ["STARR_GOLD_SOAP_CACHE"]]

    env = {**os.environ, "DATABASE_URL": EVAL_URL, "STORAGE_DIR": str(tmp_path / "files")}
    result = subprocess.run(command, cwd=BACKEND, env=env, capture_output=True, text=True, timeout=1800)
    assert result.returncode == 0, result.stdout[-2000:] + result.stderr[-2000:]

    summary = json.loads(out.read_text())["summary"]
    assert summary["errors"] == []
    assert summary["decision_match"] == "20/20"
    assert summary["amount_exact"] == "20/20"
    assert summary["clauses_exact"] == "20/20"
