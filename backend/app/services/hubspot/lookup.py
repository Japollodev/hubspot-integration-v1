from urllib.parse import quote

from app.db.models import ContactLookupStatus
from app.schemas.contacts import ContactLookupResult
from app.services.hubspot.contacts import HubSpotContactsClient
from app.services.hubspot.email import normalize_email
from app.services.hubspot_files import HubSpotError

DEFAULT_APP_BASE = "https://app.hubspot.com"


def contact_record_url(
    portal_id: str | None, contact_id: str | None, *, app_base: str = DEFAULT_APP_BASE
) -> str | None:
    if not portal_id or not contact_id:
        return None
    portal = quote(portal_id, safe="")
    record = quote(contact_id, safe="")
    return f"{app_base}/contacts/{portal}/record/0-1/{record}"


async def lookup_contact(
    client: HubSpotContactsClient | None,
    raw_email: str | None,
    *,
    portal_id: str | None,
    app_base: str = DEFAULT_APP_BASE,
) -> ContactLookupResult:
    email = normalize_email(raw_email)
    if email is None:
        return ContactLookupResult(
            status=ContactLookupStatus.NOT_CHECKED, reason="email missing or invalid"
        )
    if client is None:
        return ContactLookupResult(
            status=ContactLookupStatus.NOT_CHECKED, reason="no HubSpot token"
        )
    try:
        contact = await client.find_by_email(email)
    except HubSpotError as exc:
        return ContactLookupResult(status=ContactLookupStatus.FAILED, email=email, reason=str(exc))
    if contact is None:
        return ContactLookupResult(status=ContactLookupStatus.NO_MATCH, email=email)
    return ContactLookupResult(
        status=ContactLookupStatus.MATCHED,
        email=email,
        contact_id=contact.id,
        record_url=contact_record_url(portal_id, contact.id, app_base=app_base),
    )
