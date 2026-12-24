
import asyncio
import httpx
import xml.etree.ElementTree as ET

from app.core.config import settings

SOAP_NAMESPACE = "http://starrhealth.example/core/v1"
SOAP_ENV = "http://schemas.xmlsoap.org/soap/envelope/"


async def main():
    async with httpx.AsyncClient(timeout=30.0) as client:

        # Login
        login_xml = f"""<?xml version="1.0" encoding="UTF-8"?>
        <soap:Envelope xmlns:soap="{SOAP_ENV}" xmlns:core="{SOAP_NAMESPACE}">
            <soap:Header/>
            <soap:Body>
                <core:Login>
                    <core:Username>{settings.soap_username}</core:Username>
                    <core:Password>{settings.soap_password}</core:Password>
                </core:Login>
            </soap:Body>
        </soap:Envelope>"""

        response = await client.post(
            f"{settings.soap_base_url}/core",
            content=login_xml.encode(),
            headers={
                "Content-Type": "text/xml; charset=utf-8",
                "SOAPAction": f"{SOAP_NAMESPACE}/Login",
            },
        )
        response.raise_for_status()

        root = ET.fromstring(response.text)
        token = root.findtext(
            f".//{{{SOAP_NAMESPACE}}}SessionToken"
        )

        if not token:
            raise RuntimeError("SOAP login did not return a session token")

        # Get policy
        policy_xml = f"""<?xml version="1.0" encoding="UTF-8"?>
        <soap:Envelope xmlns:soap="{SOAP_ENV}" xmlns:core="{SOAP_NAMESPACE}">
            <soap:Header/>
            <soap:Body>
                <core:GetPolicy>
                    <core:SessionToken>{token}</core:SessionToken>
                    <core:PolicyNumber>STH2400074</core:PolicyNumber>
                </core:GetPolicy>
            </soap:Body>
        </soap:Envelope>"""

        response = await client.post(
            f"{settings.soap_base_url}/core",
            content=policy_xml.encode(),
            headers={
                "Content-Type": "text/xml; charset=utf-8",
                "SOAPAction": f"{SOAP_NAMESPACE}/GetPolicy",
            },
        )

        print("GetPolicy HTTP Status:", response.status_code)
        print("GetPolicy Response:")
        print(response.text)


if __name__ == "__main__":
    asyncio.run(main())
