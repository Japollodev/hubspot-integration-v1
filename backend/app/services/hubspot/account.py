"""Confirm which HubSpot account the access token belongs to.

Every CRM operation must hit the TEST account. A token copied from the wrong portal would
otherwise read (Step 4) and later write (Step 5) real contacts without any warning.
"""

import logging
from typing import Any

import httpx
from fastapi import Request

from app.core.config import Settings
from app.core.errors import AppError
from app.services.hubspot_files import HubSpotError

logger = logging.getLogger(__name__)

ACCOUNT_DETAILS_PATH = "/account-info/v3/details"


def account_verified(request: Request) -> bool:
    """True only when startup confirmed the token belongs to HUBSPOT_PORTAL_ID.

    Every HubSpot WRITE requires this. Reads (lookups) don't, because they can't change data.
    """
    return getattr(request.app.state, "hubspot_account_verified", False) is True


def require_verified_account(request: Request) -> None:
    """FastAPI dependency for endpoints that only write (e.g. Step 5c's review save)."""
    if not account_verified(request):
        raise AppError(
            "HubSpot writes are disabled: the test account is not confirmed. "
            "Set HUBSPOT_PORTAL_ID to the test account's Hub ID and restart.",
            code="hubspot_unverified",
            status_code=503,
        )


class WrongHubSpotAccountError(RuntimeError):
    """The token belongs to a different portal than HUBSPOT_PORTAL_ID."""


async def fetch_portal_id(http: httpx.AsyncClient, *, token: str) -> str:
    try:
        res = await http.get(ACCOUNT_DETAILS_PATH, headers={"Authorization": f"Bearer {token}"})
    except httpx.HTTPError as exc:
        raise HubSpotError(f"HubSpot unreachable: {type(exc).__name__}") from exc
    if res.status_code != 200:
        raise HubSpotError(f"HubSpot returned {res.status_code} for account details")
    try:
        body: Any = res.json()
    except ValueError as exc:
        raise HubSpotError("HubSpot returned invalid account JSON") from exc
    portal_id = body.get("portalId") if isinstance(body, dict) else None
    if portal_id is None:
        raise HubSpotError("HubSpot account details did not include a portalId")
    return str(portal_id)


async def verify_hubspot_account(http: httpx.AsyncClient, settings: Settings) -> bool:
    """Check the token's portal against HUBSPOT_PORTAL_ID at startup.

    Returns True only when the portal is confirmed. Raises WrongHubSpotAccountError on a
    mismatch so the app refuses to start. Skipped in the test environment (mocked HTTP).
    """
    token = settings.hubspot_access_token
    if settings.environment == "test" or token is None or not token.get_secret_value():
        return False
    if not settings.hubspot_portal_id:
        logger.warning("HUBSPOT_PORTAL_ID is not set; cannot confirm the token is the test account")
        return False
    try:
        actual = await fetch_portal_id(http, token=token.get_secret_value())
    except HubSpotError as exc:
        logger.warning("Could not confirm the HubSpot account", extra={"error": str(exc)})
        return False
    if actual != settings.hubspot_portal_id:
        raise WrongHubSpotAccountError(
            f"HUBSPOT_ACCESS_TOKEN belongs to portal {actual}, "
            f"but HUBSPOT_PORTAL_ID is {settings.hubspot_portal_id}. Refusing to start."
        )
    logger.info("HubSpot account confirmed", extra={"portal_id": actual})
    return True
