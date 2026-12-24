"""SOAP client against an in-process fake service (no network)."""

import asyncio
import xml.etree.ElementTree as ET
from types import SimpleNamespace

import httpx
import pytest

from app.services import soap_client
from app.services.soap_client import (
    SOAP_ENV_NAMESPACE, SOAP_NAMESPACE, SOAPClientError, SOAPFaultError, StarrSOAPClient,
)

NS = {"s": SOAP_ENV_NAMESPACE, "c": SOAP_NAMESPACE}


def envelope(inner: str) -> str:
    return (
        f'<soap:Envelope xmlns:soap="{SOAP_ENV_NAMESPACE}" xmlns:c="{SOAP_NAMESPACE}">'
        f"<soap:Body>{inner}</soap:Body></soap:Envelope>"
    )


def fault(code: str, message: str = "boom") -> str:
    return envelope(
        f"<soap:Fault><faultcode>{code}</faultcode><faultstring>{message}</faultstring></soap:Fault>"
    )


LOGIN_OK = envelope(
    "<c:LoginResponse><c:SessionToken>tok-1</c:SessionToken>"
    "<c:ExpiresInSeconds>300</c:ExpiresInSeconds></c:LoginResponse>"
)


class FakeService:
    """Records calls; ``script`` maps operation -> list of (status, body)."""

    def __init__(self, script=None):
        self.script = {k: list(v) for k, v in (script or {}).items()}
        self.calls = []
        self.logins = 0

    def __call__(self, request: httpx.Request) -> httpx.Response:
        root = ET.fromstring(request.content)
        operation = next(iter(root.find("s:Body", NS))).tag.split("}")[-1]
        fields = {c.tag.split("}")[-1]: c.text for c in root.find("s:Body", NS)[0]}
        self.calls.append((operation, fields))

        if operation == "Login":
            self.logins += 1
            queue = self.script.get("Login")
            if queue:
                status, body = queue.pop(0)
                return httpx.Response(status, text=body)
            return httpx.Response(200, text=LOGIN_OK.replace("tok-1", f"tok-{self.logins}"))

        queue = self.script.get(operation)
        status, body = queue.pop(0) if len(queue) > 1 else queue[0]
        return httpx.Response(status, text=body)

    def operations(self):
        return [name for name, _ in self.calls]


def client_for(service: FakeService) -> StarrSOAPClient:
    return StarrSOAPClient(httpx.AsyncClient(transport=httpx.MockTransport(service)))


@pytest.fixture(autouse=True)
def no_sleep(monkeypatch):
    sleeps = []

    async def fake_sleep(seconds):
        sleeps.append(seconds)

    monkeypatch.setattr(soap_client, "asyncio", SimpleNamespace(sleep=fake_sleep))
    return sleeps


POLICY_OK = envelope(
    "<c:GetPolicyResponse><c:Policy><c:PolicyNumber>STH2400074</c:PolicyNumber>"
    "<c:Plan>SMART</c:Plan><c:SumInsured>500000</c:SumInsured></c:Policy></c:GetPolicyResponse>"
)
SUBMIT_OK = envelope(
    "<c:SubmitClaimDecisionResponse><c:ReferenceNumber>REF-9</c:ReferenceNumber>"
    "<c:Status>ACCEPTED</c:Status></c:SubmitClaimDecisionResponse>"
)


def run(coro):
    return asyncio.run(coro)


def test_login_then_get_policy_sends_the_session_token():
    service = FakeService({"GetPolicy": [(200, POLICY_OK)]})
    policy = run(client_for(service).get_policy("STH2400074"))

    assert policy == {"PolicyNumber": "STH2400074", "Plan": "SMART", "SumInsured": "500000"}
    assert service.operations() == ["Login", "GetPolicy"]
    assert service.calls[1][1]["SessionToken"] == "tok-1"


def test_session_is_reused_across_calls():
    service = FakeService({"GetPolicy": [(200, POLICY_OK)]})

    async def go():
        client = client_for(service)
        await client.get_policy("A")
        await client.get_policy("B")

    run(go())
    assert service.logins == 1


def test_session_is_renewed_before_the_call_budget_is_exhausted():
    service = FakeService({"GetPolicy": [(200, POLICY_OK)]})

    async def go():
        client = client_for(service)
        for _ in range(25):
            await client.get_policy("A")

    run(go())
    assert service.logins == 2          # a second login after 24 calls


def test_expired_session_logs_in_again_and_retries_once():
    service = FakeService({"GetPolicy": [(500, fault("SESSION_EXPIRED")), (200, POLICY_OK)]})
    policy = run(client_for(service).get_policy("STH2400074"))

    assert policy["Plan"] == "SMART"
    assert service.operations() == ["Login", "GetPolicy", "Login", "GetPolicy"]
    assert service.calls[3][1]["SessionToken"] == "tok-2"


def test_a_second_session_expiry_is_surfaced():
    service = FakeService({"GetPolicy": [(500, fault("SESSION_EXPIRED"))]})
    with pytest.raises(SOAPFaultError) as caught:
        run(client_for(service).get_policy("X"))
    assert caught.value.fault_code == "SESSION_EXPIRED"


def test_busy_service_is_retried_with_exponential_backoff(no_sleep):
    service = FakeService({"GetPolicy": [
        (503, fault("SYSTEM_BUSY")), (503, fault("SYSTEM_BUSY")), (200, POLICY_OK),
    ]})
    run(client_for(service).get_policy("X"))
    assert no_sleep == [1, 2]


def test_busy_retries_are_bounded(no_sleep):
    service = FakeService({"GetPolicy": [(503, fault("SYSTEM_BUSY"))]})
    with pytest.raises(SOAPFaultError) as caught:
        run(client_for(service).get_policy("X"))
    assert caught.value.fault_code == "SYSTEM_BUSY"
    assert no_sleep == [1, 2, 4]
    assert service.operations().count("GetPolicy") == 4      # 1 try + 3 retries


def test_fault_code_inside_the_message_is_recognised():
    body = fault("soap:Server", "POLICY_NOT_FOUND: no such policy")
    with pytest.raises(SOAPFaultError) as caught:
        run(client_for(FakeService({"GetPolicy": [(500, body)]})).get_policy("X"))
    assert caught.value.fault_code == "POLICY_NOT_FOUND"


def test_missing_policy_element_is_an_error():
    body = envelope("<c:GetPolicyResponse/>")
    with pytest.raises(SOAPClientError):
        run(client_for(FakeService({"GetPolicy": [(200, body)]})).get_policy("X"))


def test_invalid_xml_is_a_client_error():
    with pytest.raises(SOAPClientError, match="invalid XML"):
        run(client_for(FakeService({"GetPolicy": [(200, "<not-xml")]})).get_policy("X"))


def test_login_without_a_token_is_an_error():
    service = FakeService({"Login": [(200, envelope("<c:LoginResponse/>"))]})
    with pytest.raises(SOAPClientError, match="session token"):
        run(client_for(service).get_policy("X"))


def test_credentials_never_appear_in_raised_errors():
    service = FakeService({"Login": [(500, fault("INVALID_REQUEST", "bad credentials"))]})
    with pytest.raises(SOAPFaultError) as caught:
        run(client_for(service).login())
    assert "test-password" not in str(caught.value)


# ----------------------------------------------------------------- submission

def test_submit_sends_the_stable_request_id_and_a_plain_decimal():
    service = FakeService({"SubmitClaimDecision": [(200, SUBMIT_OK)]})
    result = run(client_for(service).submit_claim_decision(
        "CLM001", "approve", "51300.00", "ok", "CLM001-7"
    ))

    sent = service.calls[-1][1]
    assert sent["RequestId"] == "CLM001-7"
    assert sent["Decision"] == "APPROVE"
    assert sent["PayableAmount"] == "51300.00"
    assert result["reference_number"] == "REF-9" and result["status"] == "ACCEPTED"


@pytest.mark.parametrize("decision,amount,request_id", [
    ("MAYBE", "1", "r"),
    ("APPROVE", "-1", "r"),
    ("APPROVE", "abc", "r"),
    ("APPROVE", "NaN", "r"),
    ("APPROVE", "Infinity", "r"),
    ("APPROVE", "1", ""),
    ("APPROVE", "1", "   "),
])
def test_invalid_submissions_are_rejected_before_any_network_call(decision, amount, request_id):
    service = FakeService({"SubmitClaimDecision": [(200, SUBMIT_OK)]})
    with pytest.raises(ValueError):
        run(client_for(service).submit_claim_decision("C", decision, amount, "r", request_id))
    assert service.calls == []


def test_claim_status():
    body = envelope(
        "<c:GetClaimStatusResponse><c:Status>PAID</c:Status>"
        "<c:ReferenceNumber>REF-9</c:ReferenceNumber><c:PayableAmount>10.00</c:PayableAmount>"
        "</c:GetClaimStatusResponse>"
    )
    status = run(client_for(FakeService({"GetClaimStatus": [(200, body)]})).get_claim_status("C1"))
    assert status == {"claim_id": "C1", "status": "PAID",
                      "reference_number": "REF-9", "payable_amount": "10.00"}
