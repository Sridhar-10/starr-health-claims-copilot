"""scripts/ingest_policies.py: a deployment without the wording PDFs fails clearly."""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import ingest_policies  # noqa: E402

from app.models.policy import Policy  # noqa: E402

from .scenario import seed_policies  # noqa: E402


def test_missing_wording_files_are_named_before_anything_is_loaded(db_session, tmp_path):
    with pytest.raises(ingest_policies.PolicyFilesMissing) as error:
        ingest_policies.ensure_policies(db_session, tmp_path)

    message = str(error.value)
    assert "smart_policy_wording.pdf" in message and "senior_policy_wording.pdf" in message
    assert "POLICY_DIR" in message
    assert db_session.query(Policy).count() == 0     # nothing half-loaded


def test_products_already_stored_need_no_files_so_redeploys_are_safe(db_session, tmp_path):
    seed_policies(db_session)

    assert ingest_policies.ensure_policies(db_session, tmp_path) == []
    assert db_session.query(Policy).count() == 3


def test_the_command_exits_with_a_short_message_not_a_traceback(db_session, tmp_path, monkeypatch):
    monkeypatch.setattr("app.core.database.SessionLocal", lambda: db_session)
    monkeypatch.setattr(sys, "argv", ["ingest_policies.py", "--policy-dir", str(tmp_path)])

    with pytest.raises(SystemExit) as exit_:
        ingest_policies.main()

    assert str(exit_.value).startswith("error: Policy wording not found")
