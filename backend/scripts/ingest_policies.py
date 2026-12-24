"""Load the three supplied policy wordings into the configured database.

    cd backend
    python scripts/ingest_policies.py [--policy-dir ../data/assignment/policies]

Idempotent: a product that is already stored is left untouched (nothing is
overwritten or dropped); the structured rules are (re)built for all products
and checked against the wording text by the engine at run time.
"""

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))  # make ``app`` importable

CATALOGUE = [
    ("STARR-SMART-HEALTH", "STHHLIP26001V05", "Starr Smart Health", "smart_policy_wording.pdf"),
    ("STARR-FAMILY-FLOATER", "STHHLIP26001V06", "Starr Family Floater", "family_policy_wording.pdf"),
    ("STARR-SENIOR-CARE", "STHHLIP26001V06", "Starr Senior Care", "senior_policy_wording.pdf"),
]

DEFAULT_POLICY_DIR = Path(__file__).resolve().parents[2] / "data" / "assignment" / "policies"


class PolicyFilesMissing(RuntimeError):
    """A product still to be loaded has no wording PDF in the policy directory."""


def ensure_policies(db, policy_dir: Path) -> list[str]:
    """Ingest missing products, then structure all.  Returns what was added."""
    from app.models.policy import Policy
    from app.schemas.policy import PolicyCreate
    from app.services.policy_ingestion_service import ingest_policy
    from app.services.policy_rules_service import structure_all_policies

    existing = {p.policy_number for p in db.query(Policy).filter(Policy.version == 1).all()}

    # Check first, so a missing file cannot leave a half-loaded catalogue.
    missing = [filename for code, _, _, filename in CATALOGUE
               if code not in existing and not (Path(policy_dir) / filename).is_file()]
    if missing:
        raise PolicyFilesMissing(
            f"Policy wording not found in {policy_dir}: {', '.join(missing)}. "
            "Put the wording PDFs in that folder (setting POLICY_DIR); see docs/DEPLOYMENT.md."
        )

    added = []

    for code, uin, name, filename in CATALOGUE:
        if code in existing:
            continue
        ingest_policy(db, PolicyCreate(
            policy_number=code, uin=uin, version=1, policy_name=name,
            policy_wording_file=str(Path(policy_dir) / filename)))
        added.append(code)

    structure_all_policies(db)
    return added


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--policy-dir", default=str(DEFAULT_POLICY_DIR))
    args = parser.parse_args()

    from app.core.database import SessionLocal

    db = SessionLocal()
    try:
        added = ensure_policies(db, Path(args.policy_dir))
    except PolicyFilesMissing as exc:
        raise SystemExit(f"error: {exc}")
    finally:
        db.close()

    print(f"added: {', '.join(added) if added else 'nothing (all products already stored)'}")
    print("structured rules are up to date")


if __name__ == "__main__":
    main()
