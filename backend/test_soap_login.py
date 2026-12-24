
import asyncio
import httpx

from app.core.config import settings


SOAP_NAMESPACE = "http://starrhealth.example/core/v1"

SOAP_ENVELOPE = f"""<?xml version="1.0" encoding="UTF-8"?>
<soap:Envelope
    xmlns:soap="http://schemas.xmlsoap.org/soap/envelope/"
    xmlns:core="{SOAP_NAMESPACE}">
    <soap:Header/>
    <soap:Body>
        <core:Login>
            <core:Username>{settings.soap_username}</core:Username>
            <core:Password>{settings.soap_password}</core:Password>
        </core:Login>
    </soap:Body>
</soap:Envelope>"""


async def main():
    async with httpx.AsyncClient(timeout=30.0) as client:
        response = await client.post(
            f"{settings.soap_base_url}/core",
            content=SOAP_ENVELOPE.encode("utf-8"),
            headers={
                "Content-Type": "text/xml; charset=utf-8",
                "SOAPAction": f"{SOAP_NAMESPACE}/Login",
            },
        )

        print("HTTP Status:", response.status_code)
        print("Response:")
        print(response.text)


if __name__ == "__main__":
    asyncio.run(main())
