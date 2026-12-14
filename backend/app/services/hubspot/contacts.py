from dataclasses import dataclass
from urllib.parse import quote

import httpx
from fastapi import Request

from app.core.config import Settings
from app.services.hubspot_files import HubSpotError

# Sent by HubSpot on every API response, including the HTML 404 for an unknown email.
HUBSPOT_CORRELATION_HEADER = "x-hubspot-correlation-id"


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
                    "properties": "email,firstname,lastname,phone,jobtitle",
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
            key: value
            for key, value in properties.items()
            if isinstance(value, str) or value is None
        }
        return HubSpotContact(contact_id, clean_properties.get("email") or email, clean_properties)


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
