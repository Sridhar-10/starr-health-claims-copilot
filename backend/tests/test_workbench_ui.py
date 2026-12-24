"""Officer workbench (static files in ../frontend).

* structural checks on index.html / app.js (always run);
* a behavioural check that runs app.js under Node against a DOM stub, fed with
  JSON produced by the real API, including hostile strings that must only ever
  be rendered as text (skipped if ``node`` is not installed).
"""

import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.core.database import get_db
from app.core.deps import get_soap_client
from app.main import app

from .scenario import FakeSoap, add_document, make_claim, not_found, seed_policies

FRONTEND = Path(__file__).resolve().parents[2] / "frontend"
SMOKE = Path(__file__).parent / "ui" / "smoke.mjs"
HOSTILE = "<img src=x onerror=alert(1)>"


def test_every_element_id_used_by_the_script_exists_in_the_page():
    html = (FRONTEND / "index.html").read_text()
    script = (FRONTEND / "app.js").read_text()

    defined = set(re.findall(r'\bid="([^"]+)"', html))
    used = set(re.findall(r"\$\('([^']+)'\)", script))
    assert used and used <= defined, used - defined


def test_the_page_has_no_inline_script_style_or_handlers_and_a_strict_csp():
    html = (FRONTEND / "index.html").read_text()

    assert re.findall(r"<script(?![^>]*\bsrc=)", html) == []     # no inline scripts
    assert "<style" not in html
    assert not re.search(r"\son[a-z]+\s*=", html)               # no inline event handlers
    assert not re.search(r'\sstyle\s*=', html)

    csp = re.search(r'Content-Security-Policy"\s+content="([^"]+)"', html).group(1)
    assert "default-src 'none'" in csp and "'unsafe-inline'" not in csp and "'unsafe-eval'" not in csp
    assert "script-src 'self'" in csp


def test_the_script_never_writes_server_data_as_markup():
    script = (FRONTEND / "app.js").read_text()
    for forbidden in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval(", "new Function"):
        assert forbidden not in script, forbidden


def test_the_workbench_is_served_by_the_application():
    response = TestClient(app).get("/workbench/")
    assert response.status_code == 200 and "Claims Officer Workbench" in response.text
    assert TestClient(app).get("/workbench/app.js").status_code == 200


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
def test_the_workbench_renders_real_api_output_and_keeps_hostile_text_inert(db_session, tmp_path):
    seed_policies(db_session)
    soap = FakeSoap()

    def override_db():
        yield db_session

    app.dependency_overrides[get_db] = override_db
    app.dependency_overrides[get_soap_client] = lambda: soap
    try:
        client = TestClient(app)
        good = make_claim(db_session, "CLM-OK")
        hostile = make_claim(db_session, "CLM-QUERY", bill_no="APO/9")
        hostile.patient_name = HOSTILE
        hostile.hospital_name = "<script>alert('h')</script>"
        db_session.commit()
        add_document(db_session, hostile, "x<b>.pdf", "Random " + HOSTILE)

        assert client.post(f"/api/v1/claims/{good.id}/adjudicate").status_code == 200
        soap.lookup_error = not_found()
        assert client.post(f"/api/v1/claims/{hostile.id}/adjudicate").status_code == 200
        assert client.post(f"/api/v1/claims/{hostile.id}/review", json={
            "officer": HOSTILE, "decision": "PARTIAL", "payable_amount": "40000",
            "reason": "<script>alert(2)</script> checked"}).status_code == 200

        fixtures = {"/claims?skip=0&limit=25": client.get("/api/v1/claims?skip=0&limit=25").json()}
        for claim in (good, hostile):
            for sub in ("", "/adjudication", "/evidence", "/fraud-flags", "/audit-log"):
                fixtures[f"/claims/{claim.id}{sub}"] = client.get(f"/api/v1/claims/{claim.id}{sub}").json()
        fixtures["_ids"] = {"ok": str(good.id), "query": str(hostile.id)}
    finally:
        app.dependency_overrides.clear()

    path = tmp_path / "fixtures.json"
    path.write_text(json.dumps(fixtures))

    # once with the API open, once behind the access token (unlock form, wrong/right token, lock)
    # the third run opens the page through a shared link that carries the token
    for required_token, initial_hash in (("", ""), ("s3cret-token", ""), ("s3cret-token", "#token=s3cret-token")):
        result = subprocess.run(
            ["node", str(SMOKE), str(FRONTEND / "app.js"), str(path)],
            capture_output=True, text=True, timeout=60,
            env={**os.environ, "REQUIRE_TOKEN": required_token, "INITIAL_HASH": initial_hash},
        )
        assert result.returncode == 0, (required_token, initial_hash, result.stdout + result.stderr)
        assert "all checks passed" in result.stdout
