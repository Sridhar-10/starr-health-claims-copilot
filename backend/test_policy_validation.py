from app.core.database import SessionLocal
from app.models.claim import Claim
from app.services.soap_client import StarrSOAPClient
from app.services.policy_validation_service import validate_claim_policy
import asyncio


async def main():
    db = SessionLocal()
    soap = StarrSOAPClient()

    try:
        claim = (
            db.query(Claim)
            .filter(Claim.claim_number == "CLM001")
            .first()
        )

        if not claim:
            raise ValueError("CLM001 not found")

        policy_number = claim.policy_number

        await soap.login()
        soap_policy = await soap.get_policy(policy_number)

        result = validate_claim_policy(
            claim=claim,
            soap_policy=soap_policy,
            db=db,
        )

        print("\n--- POLICY VALIDATION RESULT ---")
        print("Status:", result["status"])
        print("Issues:", result["issues"])
        print("Evidence:", result["evidence"])
        print("SOAP Policy:", result["soap_policy"])
        print("Resolved Product:", result["resolved_product_code"])
        print("Policy Record ID:", result["policy_record_id"])

    finally:
        await soap.close()
        db.close()


if __name__ == "__main__":
    asyncio.run(main())
