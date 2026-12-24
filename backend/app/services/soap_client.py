
import asyncio
import time
import xml.etree.ElementTree as ET
from decimal import Decimal, InvalidOperation

import httpx

from app.core.config import settings


SOAP_NAMESPACE = "http://starrhealth.example/core/v1"
SOAP_ENV_NAMESPACE = "http://schemas.xmlsoap.org/soap/envelope/"

MAX_BUSY_RETRIES = 3
MAX_SESSION_RETRIES = 1


class SOAPClientError(Exception):
    """Raised when the SOAP service returns an error."""


class SOAPFaultError(SOAPClientError):
    def __init__(self, fault_code: str, fault_message: str):
        self.fault_code = fault_code
        self.fault_message = fault_message
        super().__init__(f"{fault_code}: {fault_message}")


class StarrSOAPClient:

    def __init__(self, http_client: httpx.AsyncClient | None = None):
        self.base_url = f"{settings.soap_base_url.rstrip('/')}/core"

        self.session_token: str | None = None
        self.session_expires_at = 0.0
        self.session_call_count = 0

        # An injected client lets tests supply a mock transport.
        self.http_client = http_client or httpx.AsyncClient(timeout=30.0)

    def _build_envelope(self, operation: str, fields: dict) -> str:
        envelope = ET.Element(
            f"{{{SOAP_ENV_NAMESPACE}}}Envelope"
        )

        ET.SubElement(
            envelope,
            f"{{{SOAP_ENV_NAMESPACE}}}Header"
        )

        body = ET.SubElement(
            envelope,
            f"{{{SOAP_ENV_NAMESPACE}}}Body"
        )

        operation_element = ET.SubElement(
            body,
            f"{{{SOAP_NAMESPACE}}}{operation}"
        )

        for field_name, value in fields.items():
            element = ET.SubElement(
                operation_element,
                f"{{{SOAP_NAMESPACE}}}{field_name}"
            )
            element.text = str(value)

        return ET.tostring(
            envelope,
            encoding="unicode",
            xml_declaration=True,
        )

    async def _send_request(
        self,
        operation: str,
        fields: dict,
    ) -> ET.Element:

        envelope = self._build_envelope(operation, fields)

        try:
            response = await self.http_client.post(
                self.base_url,
                content=envelope.encode("utf-8"),
                headers={
                    "Content-Type": "text/xml; charset=utf-8",
                    "SOAPAction": f"{SOAP_NAMESPACE}/{operation}",
                },
            )

            root = ET.fromstring(response.text)

            fault = root.find(
                f".//{{{SOAP_ENV_NAMESPACE}}}Fault"
            )

            if fault is not None:
                fault_code = (
                    fault.findtext("faultcode")
                    or fault.findtext(
                        f"{{{SOAP_ENV_NAMESPACE}}}faultcode"
                    )
                    or "SOAP_FAULT"
                )

                fault_message = (
                    fault.findtext("faultstring")
                    or fault.findtext(
                        f"{{{SOAP_ENV_NAMESPACE}}}faultstring"
                    )
                    or "Unknown SOAP fault"
                )

                # Some services put the actual fault code
                # inside the fault message.
                combined = " ".join(
                    text.strip()
                    for text in fault.itertext()
                    if text.strip()
                )

                known_codes = (
                    "SESSION_EXPIRED",
                    "SYSTEM_BUSY",
                    "POLICY_NOT_FOUND",
                    "INVALID_REQUEST",
                )

                for code in known_codes:
                    if code in combined:
                        fault_code = code
                        break

                raise SOAPFaultError(
                    fault_code=fault_code,
                    fault_message=fault_message,
                )

            response.raise_for_status()

            return root

        except SOAPFaultError:
            raise

        except httpx.HTTPError as exc:
            raise SOAPClientError(
                f"SOAP HTTP request failed: {exc}"
            ) from exc

        except ET.ParseError as exc:
            raise SOAPClientError(
                "SOAP service returned invalid XML"
            ) from exc

    async def login(self) -> str:

        root = await self._send_request(
            "Login",
            {
                "Username": settings.soap_username,
                "Password": settings.soap_password,
            },
        )

        token = root.findtext(
            f".//{{{SOAP_NAMESPACE}}}SessionToken"
        )

        expires_in = root.findtext(
            f".//{{{SOAP_NAMESPACE}}}ExpiresInSeconds"
        )

        if not token:
            raise SOAPClientError(
                "Login response did not contain a session token"
            )

        self.session_token = token
        self.session_expires_at = (
            time.monotonic() + int(expires_in or 300)
        )
        self.session_call_count = 0

        return token

    async def _ensure_session(self):

        session_expired = (
            not self.session_token
            or time.monotonic() >= self.session_expires_at
            or self.session_call_count >= 24
        )

        if session_expired:
            await self.login()

    async def _authenticated_request(
        self,
        operation: str,
        fields: dict,
    ) -> ET.Element:

        await self._ensure_session()

        request_fields = {
            **fields,
            "SessionToken": self.session_token,
        }

        session_retries = 0
        busy_retries = 0

        while True:
            self.session_call_count += 1

            try:
                return await self._send_request(
                    operation,
                    request_fields,
                )

            except SOAPFaultError as exc:

                if (
                    exc.fault_code == "SESSION_EXPIRED"
                    and session_retries < MAX_SESSION_RETRIES
                ):
                    session_retries += 1

                    self.session_token = None
                    await self.login()

                    request_fields["SessionToken"] = (
                        self.session_token
                    )
                    continue

                if (
                    exc.fault_code == "SYSTEM_BUSY"
                    and busy_retries < MAX_BUSY_RETRIES
                ):
                    busy_retries += 1

                    # Exponential backoff: 1, 2, 4 seconds.
                    await asyncio.sleep(2 ** (busy_retries - 1))
                    continue

                raise

    async def get_policy(self, policy_number: str) -> dict:

        root = await self._authenticated_request(
            "GetPolicy",
            {
                "PolicyNumber": policy_number,
            },
        )

        policy_element = root.find(
            f".//{{{SOAP_NAMESPACE}}}Policy"
        )

        if policy_element is None:
            raise SOAPClientError(
                "GetPolicy response did not contain policy details"
            )

        policy = {}

        for child in policy_element:
            field_name = child.tag.split("}")[-1]
            policy[field_name] = child.text

        return policy

    async def submit_claim_decision(
        self,
        claim_id: str,
        decision: str,
        payable_amount: Decimal | int | float | str,
        remarks: str,
        request_id: str,
    ) -> dict:

        allowed_decisions = {
            "APPROVE",
            "PARTIAL",
            "REJECT",
            "QUERY",
        }

        decision = decision.upper()

        if decision not in allowed_decisions:
            raise ValueError(
                f"Invalid decision: {decision}"
            )

        if not request_id or not request_id.strip():
            raise ValueError("RequestId is required")

        try:
            amount = Decimal(str(payable_amount))
        except InvalidOperation as exc:
            raise ValueError(
                "Payable amount must be a valid number"
            ) from exc

        if not amount.is_finite() or amount < 0:
            raise ValueError(
                "Payable amount must be a finite, non-negative number"
            )

        root = await self._authenticated_request(
            "SubmitClaimDecision",
            {
                "ClaimId": claim_id,
                "Decision": decision,
                "PayableAmount": format(amount, "f"),
                "Remarks": remarks,
                "RequestId": request_id,
            },
        )

        response_element = root.find(
            f".//{{{SOAP_NAMESPACE}}}SubmitClaimDecisionResponse"
        )

        if response_element is None:
            raise SOAPClientError(
                "SubmitClaimDecision response was not found"
            )

        reference_number = response_element.findtext(
            f"{{{SOAP_NAMESPACE}}}ReferenceNumber"
        )

        status = response_element.findtext(
            f"{{{SOAP_NAMESPACE}}}Status"
        )

        return {
            "claim_id": claim_id,
            "decision": decision,
            "payable_amount": str(amount),
            "request_id": request_id,
            "reference_number": reference_number,
            "status": status,
        }

    async def get_claim_status(self, claim_id: str) -> dict:

        root = await self._authenticated_request(
            "GetClaimStatus",
            {
                "ClaimId": claim_id,
            },
        )

        response_element = root.find(
            f".//{{{SOAP_NAMESPACE}}}GetClaimStatusResponse"
        )

        if response_element is None:
            raise SOAPClientError(
                "GetClaimStatus response was not found"
            )

        return {
            "claim_id": claim_id,
            "status": response_element.findtext(
                f"{{{SOAP_NAMESPACE}}}Status"
            ),
            "reference_number": response_element.findtext(
                f"{{{SOAP_NAMESPACE}}}ReferenceNumber"
            ),
            "payable_amount": response_element.findtext(
                f"{{{SOAP_NAMESPACE}}}PayableAmount"
            ),
        }

    async def close(self):
        await self.http_client.aclose()
