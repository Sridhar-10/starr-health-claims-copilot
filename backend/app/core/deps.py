"""Shared FastAPI dependencies."""

from app.services.soap_client import StarrSOAPClient

_soap_client: StarrSOAPClient | None = None


def get_soap_client() -> StarrSOAPClient:
    """One SOAP client (and session) shared across requests; created lazily."""
    global _soap_client
    if _soap_client is None:
        _soap_client = StarrSOAPClient()
    return _soap_client


async def close_soap_client() -> None:
    global _soap_client
    if _soap_client is not None:
        await _soap_client.close()
        _soap_client = None
