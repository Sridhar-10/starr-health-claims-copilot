from pathlib import Path

from app.core.database import SessionLocal
from app.schemas.policy import PolicyCreate
from app.services.policy_ingestion_service import ingest_policy


POLICIES = [
    {
        "policy_number": "STARR-SMART-HEALTH",
        "uin": "STHHLIP26001V05",
        "policy_name": "Starr Smart Health",
        "filename": "smart_policy_wording.pdf",
    },
    {
        "policy_number": "STARR-FAMILY-FLOATER",
        "uin": "STHHLIP26001V06",
        "policy_name": "Starr Family Floater",
        "filename": "family_policy_wording.pdf",
    },
    {
        "policy_number": "STARR-SENIOR-CARE",
        "uin": "STHHLIP26001V06",
        "policy_name": "Starr Senior Care",
        "filename": "senior_policy_wording.pdf",
    },
]


def main():
    db = SessionLocal()

    try:
        policy_dir = (
            Path(__file__).resolve().parents[1]
            / "data"
            / "assignment"
            / "policies"
        )

        for item in POLICIES:
            pdf_path = policy_dir / item["filename"]

            policy_data = PolicyCreate(
                policy_number=item["policy_number"],
                uin=item["uin"],
                version=1,
                policy_name=item["policy_name"],
                policy_wording_file=str(pdf_path),
            )

            policy = ingest_policy(db, policy_data)

            print(
                f"Successfully ingested: "
                f"{policy.policy_name} | "
                f"UIN: {policy.uin} | "
                f"ID: {policy.id}"
            )

    finally:
        db.close()


if __name__ == "__main__":
    main()