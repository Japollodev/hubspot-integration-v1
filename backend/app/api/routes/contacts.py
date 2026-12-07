from typing import Annotated

from fastapi import APIRouter, Depends, Request

from app.core.config import Settings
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
    settings: Settings = request.app.state.settings
    return await lookup_contact(client, body.email, portal_id=settings.hubspot_portal_id)
