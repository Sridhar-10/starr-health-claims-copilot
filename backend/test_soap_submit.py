
import asyncio
from decimal import Decimal

from app.services.soap_client import StarrSOAPClient


async def main():
    client = StarrSOAPClient()

    try:
        result = await client.submit_claim_decision(
            claim_id="CLM-SOAP-TEST-001",
            decision="QUERY",
            payable_amount=Decimal("0.00"),
            remarks="SOAP integration test submission",
            request_id="starr-soap-integration-test-001",
        )

        print("SOAP submission successful")
        print("Submission result:", result)

    except Exception as exc:
        print("SOAP submission failed:", str(exc))

    finally:
        await client.close()


if __name__ == "__main__":
    asyncio.run(main())
