"""Step 5 live checks against the HubSpot TEST account (`make test-live-hubspot`).

Writes real records, so it refuses to run unless the token's portal is HUBSPOT_PORTAL_ID.
Everything it creates is deleted at the end, and the blank-phone seed's phone is reset to
blank so the test can run again. If a run is interrupted, delete `step5-*@example.com`
contacts by hand in the test account.

Env (Part A of build_plans/step_5/step-5-save-contact.md):
- HUBSPOT_ACCESS_TOKEN, HUBSPOT_PORTAL_ID   required
- HUBSPOT_SEED_EMAIL                        blank-phone seed (phone must be blank)
- HUBSPOT_CONFLICT_EMAIL                    optional conflict seed (that case skips without it)
"""

import asyncio
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

import httpx
import pytest

from app.core.config import Settings
from app.db.models import ContactSaveStatus
from app.services.extraction import ExtractedContact, FieldEvidence
from app.services.hubspot.account import fetch_portal_id
from app.services.hubspot.contacts import HubSpotContactsClient
from app.services.hubspot.notes import HubSpotNotesClient, build_note_body
from app.services.hubspot.save import NoteRequest, SaveOutcome, save_contact
from app.services.hubspot_files import create_hubspot_http

# Card values the conflict seed must NOT have (A3: its values differ from the test card).
CONFLICT_CARD = {"first_name": "Step5", "last_name": "Card", "job_title": "Card Title"}
LIVE_PHONE = "+1 555 010 2000"


class LiveHubSpotSettings(Settings):
    hubspot_seed_email: str | None = None
    hubspot_conflict_email: str | None = None


def card(email: str, **values: str) -> ExtractedContact:
    values = {"email": email, **values}
    return ExtractedContact(
        **values,
        source_kind="business_card",
        evidence={name: FieldEvidence("clear", value) for name, value in values.items()},
    )


def note_for(existing: dict[str, str] | None = None) -> NoteRequest:
    now = datetime.now(UTC)
    return NoteRequest(
        body_html=build_note_body("business_card", uploaded_at=now),
        timestamp=now,
        existing=existing or {},
    )


class Live:
    """Raw API helpers for checking and cleaning up what the app wrote."""

    def __init__(self, http: httpx.AsyncClient, token: str) -> None:
        self.http = http
        self.headers = {"Authorization": f"Bearer {token}"}

    async def contact(self, contact_id: str) -> dict[str, Any]:
        res = await self.http.get(
            f"/crm/v3/objects/contacts/{contact_id}",
            headers=self.headers,
            params={"properties": "phone,firstname,lastname,jobtitle", "associations": "notes"},
        )
        res.raise_for_status()
        body: dict[str, Any] = res.json()
        return body

    async def note_ids(self, contact_id: str) -> list[str]:
        body = await self.contact(contact_id)
        results = body.get("associations", {}).get("notes", {}).get("results", [])
        return [str(r["id"]) for r in results]

    async def delete(self, kind: str, object_id: str) -> None:
        await self.http.delete(f"/crm/v3/objects/{kind}/{object_id}", headers=self.headers)

    async def set_phone(self, contact_id: str, phone: str) -> None:
        res = await self.http.patch(
            f"/crm/v3/objects/contacts/{contact_id}",
            headers=self.headers,
            json={"properties": {"phone": phone}},
        )
        res.raise_for_status()


def run_live(
    body: Callable[
        [LiveHubSpotSettings, Live, HubSpotContactsClient, HubSpotNotesClient], Awaitable[None]
    ],
) -> None:
    settings = LiveHubSpotSettings()
    token = settings.hubspot_access_token
    if token is None or not token.get_secret_value():
        pytest.skip("Set HUBSPOT_ACCESS_TOKEN for the test account")
    assert settings.hubspot_portal_id, "Set HUBSPOT_PORTAL_ID to the TEST account's portal ID"
    secret = token.get_secret_value()

    async def run() -> None:
        async with create_hubspot_http(settings) as http:
            portal_id = await fetch_portal_id(http, token=secret)
            assert portal_id == settings.hubspot_portal_id, (
                f"Token belongs to portal {portal_id}, not the test account "
                f"{settings.hubspot_portal_id}; refusing to write"
            )
            await body(
                settings,
                Live(http, secret),
                HubSpotContactsClient(http, token=secret),
                HubSpotNotesClient(http, token=secret),
            )

    asyncio.run(run())


async def save(
    contacts: HubSpotContactsClient,
    notes: HubSpotNotesClient,
    contact: ExtractedContact,
    note: NoteRequest,
) -> SaveOutcome:
    return await save_contact(contacts, contact, verified=True, notes=notes, note=note)


@pytest.mark.live
def test_create_then_repeat_gives_same_id_and_one_note() -> None:
    async def body(
        _: LiveHubSpotSettings,
        live: Live,
        contacts: HubSpotContactsClient,
        notes: HubSpotNotesClient,
    ) -> None:
        email = f"step5-{uuid4().hex[:12]}@example.com"
        values = {"first_name": "Step5", "last_name": "Live", "phone": LIVE_PHONE}
        first = await save(contacts, notes, card(email, **values), note_for())
        try:
            assert first.status == ContactSaveStatus.CREATED, first.reason
            assert first.contact_id and first.note_id, first.reason
            # Same photo again: the route passes the earlier note for this photo.
            again = await save(
                contacts,
                notes,
                card(email, **values),
                note_for({first.contact_id: first.note_id}),
            )
            assert again.status == ContactSaveStatus.UNCHANGED, again.reason
            assert again.contact_id == first.contact_id
            assert again.note_id == first.note_id
            assert await live.note_ids(first.contact_id) == [first.note_id]
        finally:
            if first.note_id:
                await live.delete("notes", first.note_id)
            if first.contact_id:
                await live.delete("contacts", first.contact_id)

    run_live(body)


@pytest.mark.live
def test_blank_phone_on_seed_is_filled() -> None:
    async def body(
        settings: LiveHubSpotSettings,
        live: Live,
        contacts: HubSpotContactsClient,
        notes: HubSpotNotesClient,
    ) -> None:
        if not settings.hubspot_seed_email:
            pytest.skip("Set HUBSPOT_SEED_EMAIL (the blank-phone seed)")
        seed = await contacts.find_by_email(settings.hubspot_seed_email)
        assert seed is not None, "The blank-phone seed contact is missing"
        assert not seed.properties.get("phone"), (
            f"Seed {seed.id} already has a phone; clear it in HubSpot and run again"
        )
        outcome = await save(
            contacts, notes, card(settings.hubspot_seed_email, phone=LIVE_PHONE), note_for()
        )
        try:
            assert outcome.status == ContactSaveStatus.UPDATED, outcome.reason
            assert outcome.filled_fields == ["phone"]
            assert (await live.contact(seed.id))["properties"]["phone"] == LIVE_PHONE
            assert outcome.note_id in await live.note_ids(seed.id)
        finally:
            await live.set_phone(seed.id, "")  # reset so the test can run again
            if outcome.note_id:
                await live.delete("notes", outcome.note_id)

    run_live(body)


@pytest.mark.live
def test_conflict_seed_is_held_and_unchanged() -> None:
    async def body(
        settings: LiveHubSpotSettings,
        live: Live,
        contacts: HubSpotContactsClient,
        notes: HubSpotNotesClient,
    ) -> None:
        if not settings.hubspot_conflict_email:
            pytest.skip("Set HUBSPOT_CONFLICT_EMAIL (the conflict seed, Part A3)")
        seed = await contacts.find_by_email(settings.hubspot_conflict_email)
        assert seed is not None, "The conflict seed contact is missing"
        before = (await live.contact(seed.id))["properties"]
        outcome = await save(
            contacts, notes, card(settings.hubspot_conflict_email, **CONFLICT_CARD), note_for()
        )
        try:
            assert outcome.status in (ContactSaveStatus.UNCHANGED, ContactSaveStatus.UPDATED)
            assert set(outcome.conflicts) == set(CONFLICT_CARD), outcome.conflicts
            after = (await live.contact(seed.id))["properties"]
            for prop in ("firstname", "lastname", "jobtitle"):
                assert after.get(prop) == before.get(prop)
        finally:
            if outcome.note_id:
                await live.delete("notes", outcome.note_id)

    run_live(body)
