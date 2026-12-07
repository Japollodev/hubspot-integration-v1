import asyncio
from uuid import uuid4

import pytest

from app.core.config import Settings
from app.db.models import ContactLookupStatus
from app.services.hubspot.account import fetch_portal_id
from app.services.hubspot.contacts import HubSpotContactsClient
from app.services.hubspot.lookup import lookup_contact
from app.services.hubspot_files import create_hubspot_http


class LiveHubSpotSettings(Settings):
    hubspot_seed_email: str | None = None
    hubspot_seed_contact_id: str | None = None


@pytest.mark.live
def test_contact_lookup_against_test_account() -> None:
    settings = LiveHubSpotSettings()
    token = settings.hubspot_access_token
    if token is None or not token.get_secret_value() or not settings.hubspot_seed_email:
        pytest.skip("Set HUBSPOT_ACCESS_TOKEN and HUBSPOT_SEED_EMAIL for the test account")
    secret = token.get_secret_value()
    assert settings.hubspot_seed_contact_id, "Set HUBSPOT_SEED_CONTACT_ID to verify the match"
    assert settings.hubspot_portal_id, "Set HUBSPOT_PORTAL_ID to the TEST account's portal ID"

    async def run() -> None:
        async with create_hubspot_http(settings) as http:
            portal_id = await fetch_portal_id(http, token=secret)
            assert portal_id == settings.hubspot_portal_id, (
                f"Token belongs to portal {portal_id}, not the test account "
                f"{settings.hubspot_portal_id}; refusing to run live tests"
            )
            client = HubSpotContactsClient(http, token=secret)
            matched = await lookup_contact(
                client, settings.hubspot_seed_email, portal_id=settings.hubspot_portal_id
            )
            assert matched.status == ContactLookupStatus.MATCHED, matched.reason
            assert matched.contact_id == settings.hubspot_seed_contact_id
            missing = await lookup_contact(
                client, f"nobody-{uuid4().hex}@example.com", portal_id=settings.hubspot_portal_id
            )
            assert missing.status == ContactLookupStatus.NO_MATCH, missing.reason

    asyncio.run(run())
