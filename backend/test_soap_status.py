
import asyncio

from app.services.soap_client import StarrSOAPClient


async def main():
    client = StarrSOAPClient()

    try:
        result = await client.get_claim_status(
            claim_id="CLM-SOAP-TEST-001"
        )

        print("SOAP claim status retrieved successfully")
        print("Claim status:", result)

    except Exception as exc:
        print("SOAP status check failed:", str(exc))

    finally:
        await client.close()


if __name__ == "__main__":
    asyncio.run(main())
