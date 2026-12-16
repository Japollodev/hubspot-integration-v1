from typing import Annotated

from fastapi import APIRouter, Depends, Request

from app.core.config import Settings
from app.core.errors import AppError
from app.schemas.contacts import ContactLookupRequest, ContactLookupResult
from app.services.hubspot.contacts import HubSpotContactsClient, get_hubspot_contacts
from app.services.hubspot.lookup import lookup_contact

router = APIRouter(tags=["contacts"])


@router.post("/contacts/lookup")
async def lookup(
    body: ContactLookupRequest,
    request: Request,
    client: Annotated[HubSpotContactsClient | None, Depends(get_hubspot_contacts)],
) -> ContactLookupResult:
    """Development helper. Disabled in production: with no login, it would let anyone check
    which emails are in the CRM and spend the HubSpot rate limit."""
    settings: Settings = request.app.state.settings
    if settings.environment == "production":
        raise AppError("Not Found", code="http_error", status_code=404)
    return await lookup_contact(
        client, body.email, portal_id=settings.hubspot_portal_id, app_base=settings.hubspot_app_base
    )
