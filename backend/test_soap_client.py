
import asyncio

from app.services.soap_client import StarrSOAPClient


async def main():
    client = StarrSOAPClient()

    try:
        policy = await client.get_policy("STH2400074")

        print("SOAP GetPolicy successful")
        print("Policy details:")

        for key, value in policy.items():
            print(f"{key}: {value}")

    except Exception as exc:
        print("SOAP test failed:", str(exc))

    finally:
        await client.close()


if __name__ == "__main__":
    asyncio.run(main())
