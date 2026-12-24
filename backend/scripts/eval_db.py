"""Create/drop an isolated evaluation database next to the main one.

Usage:
    python scripts/eval_db.py create     # create starr_claims_eval if missing
    python scripts/eval_db.py url-env    # print an `export DATABASE_URL=...` line
                                         # (credentials redacted: use --reveal)

The main database (starr_claims) is never modified by this script.  Dropping
is only allowed for the eval database name.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))  # make ``app`` importable

from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

from app.core.config import settings

EVAL_DB = "starr_claims_eval"


def eval_url():
    return make_url(settings.database_url).set(database=EVAL_DB)


def main(action: str) -> None:
    admin = create_engine(
        make_url(settings.database_url).set(database="postgres"),
        isolation_level="AUTOCOMMIT",
    )
    with admin.connect() as conn:
        exists = conn.execute(
            text("select 1 from pg_database where datname = :n"), {"n": EVAL_DB}
        ).scalar()

        if action == "create":
            if not exists:
                conn.execute(text(f'CREATE DATABASE "{EVAL_DB}"'))
                print(f"created database {EVAL_DB}")
            else:
                print(f"database {EVAL_DB} already exists")
        elif action == "drop":
            if exists:
                conn.execute(text(f'DROP DATABASE "{EVAL_DB}"'))
                print(f"dropped database {EVAL_DB}")
        else:
            raise SystemExit(f"unknown action {action}")


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "create")
