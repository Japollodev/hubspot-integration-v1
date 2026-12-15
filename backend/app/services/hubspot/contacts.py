import logging
from dataclasses import dataclass
from urllib.parse import quote

import httpx
from fastapi import Request

from app.core.config import Settings
from app.services.hubspot_files import HubSpotError

# Sent by HubSpot on every API response, including the HTML 404 for an unknown email.
HUBSPOT_CORRELATION_HEADER = "x-hubspot-correlation-id"

CONTACTS_PATH = "/crm/v3/objects/contacts"

logger = logging.getLogger(__name__)

# Our contact fields -> HubSpot contact property names.
FIELD_TO_PROPERTY: dict[str, str] = {
    "first_name": "firstname",
    "last_name": "lastname",
    "email": "email",
    "phone": "phone",
    "job_title": "jobtitle",
    "website": "website",
}


@dataclass(frozen=True)
class HubSpotContact:
    id: str
    email: str
    properties: dict[str, str | None]


class HubSpotContactsClient:
    def __init__(
        self, http: httpx.AsyncClient, *, token: str, timeout_s: float | None = None
    ) -> None:
        self._http = http
        self._token = token
        # None keeps the shared client's default timeout.
        self._timeout: httpx.Timeout | None = (
            httpx.Timeout(timeout_s) if timeout_s is not None else None
        )

    async def find_by_email(self, email: str) -> HubSpotContact | None:
        try:
            response = await self._http.get(
                f"/crm/v3/objects/contacts/{quote(email, safe='')}",
                headers={"Authorization": f"Bearer {self._token}"},
                params={
                    "idProperty": "email",
                    "properties": ",".join(FIELD_TO_PROPERTY.values()),
                },
                timeout=self._timeout if self._timeout is not None else httpx.USE_CLIENT_DEFAULT,
            )
        except httpx.HTTPError as exc:
            raise HubSpotError(f"HubSpot unreachable: {type(exc).__name__}") from exc

        if response.status_code == 404:
            # HubSpot answers an unknown email with a bare HTML 404 (no JSON body), so the body
            # can't tell us it's a real "no such contact". The correlation-id header can: HubSpot
            # sends it on every response. A 404 without it came from somewhere else (wrong API
            # base, proxy), and treating that as "no match" would make Step 5 create duplicates.
            if HUBSPOT_CORRELATION_HEADER in response.headers:
                return None
            raise HubSpotError(
                f"HubSpot returned 404 without {HUBSPOT_CORRELATION_HEADER}; check the API base"
            )
        if response.status_code == 401:
            raise HubSpotError("HubSpot returned 401: check the access token")
        if response.status_code == 403:
            raise HubSpotError("HubSpot returned 403: check the crm.objects.contacts.read scope")
        if response.status_code != 200:
            raise HubSpotError(f"HubSpot returned {response.status_code} for contact lookup")

        return _parse_contact(response, fallback_email=email)

    async def create(self, properties: dict[str, str]) -> tuple[HubSpotContact, bool]:
        """Create a contact. Returns (contact, created).

        If HubSpot says it already exists (409), returns (existing contact, False).

        A 409 means another request created this email since our lookup. Looking it up again
        instead of failing is what keeps a repeat or concurrent upload from making a duplicate.
        """
        email = properties.get("email")
        if not email:
            raise HubSpotError("Refusing to create a contact without an email")
        try:
            response = await self._http.post(
                CONTACTS_PATH,
                headers={"Authorization": f"Bearer {self._token}"},
                json={"properties": properties},
            )
        except httpx.HTTPError as exc:
            # The create may or may not have happened. Step 8 handles that; callers re-look-up.
            raise HubSpotError(f"HubSpot unreachable during create: {type(exc).__name__}") from exc

        if response.status_code == 409:
            existing = await self.find_by_email(email)
            if existing is None:
                raise HubSpotError("HubSpot returned 409 but the contact could not be found")
            return existing, False
        _raise_for_write(response, action="create")
        return _parse_contact(response, fallback_email=email), True

    async def update(self, contact_id: str, properties: dict[str, str]) -> HubSpotContact:
        """PATCH only the given properties. Callers decide which fields are safe to write."""
        if not properties:
            raise HubSpotError("Refusing to send an empty contact update")
        try:
            response = await self._http.patch(
                f"{CONTACTS_PATH}/{quote(contact_id, safe='')}",
                headers={"Authorization": f"Bearer {self._token}"},
                json={"properties": properties},
            )
        except httpx.HTTPError as exc:
            raise HubSpotError(f"HubSpot unreachable during update: {type(exc).__name__}") from exc
        _raise_for_write(response, action="update")
        # The PATCH succeeded (2xx). If the body is unexpected, the write still happened:
        # report success with what we sent, instead of recording a real update as failed.
        try:
            return _parse_contact(response, fallback_email=properties.get("email") or "")
        except HubSpotError:
            logger.warning(
                "HubSpot accepted a contact update but its response could not be read",
                extra={"contact_id": contact_id},
            )
            return HubSpotContact(contact_id, properties.get("email") or "", dict(properties))


def _raise_for_write(response: httpx.Response, *, action: str) -> None:
    if response.status_code in (200, 201):
        return
    if response.status_code == 401:
        raise HubSpotError("HubSpot returned 401: check the access token")
    if response.status_code == 403:
        raise HubSpotError(
            f"HubSpot returned 403 on contact {action}: check the crm.objects.contacts.write scope"
        )
    if response.status_code == 400:
        raise HubSpotError(f"HubSpot rejected the contact {action}: {_message(response)}")
    raise HubSpotError(f"HubSpot returned {response.status_code} for contact {action}")


def _message(response: httpx.Response) -> str:
    try:
        body = response.json()
    except ValueError:
        return "no details"
    message = body.get("message") if isinstance(body, dict) else None
    return str(message or "no details")[:300]


def _parse_contact(response: httpx.Response, *, fallback_email: str) -> HubSpotContact:
    try:
        body = response.json()
    except ValueError as exc:
        raise HubSpotError("HubSpot returned invalid contact JSON") from exc
    if not isinstance(body, dict):
        raise HubSpotError("HubSpot returned invalid contact data")
    contact_id = body.get("id")
    properties = body.get("properties")
    if not isinstance(contact_id, str) or not contact_id or not isinstance(properties, dict):
        raise HubSpotError("HubSpot response did not include a contact ID and properties")
    clean_properties = {
        key: value for key, value in properties.items() if isinstance(value, str) or value is None
    }
    return HubSpotContact(
        contact_id, clean_properties.get("email") or fallback_email, clean_properties
    )


def get_hubspot_contacts(request: Request) -> HubSpotContactsClient | None:
    settings: Settings = request.app.state.settings
    token = settings.hubspot_access_token
    if token is None or not token.get_secret_value():
        return None
    return HubSpotContactsClient(
        request.app.state.hubspot_http,
        token=token.get_secret_value(),
        timeout_s=settings.hubspot_lookup_timeout_s,
    )
