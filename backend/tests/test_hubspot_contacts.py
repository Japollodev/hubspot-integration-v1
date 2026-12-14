import asyncio

import httpx
import pytest

from app.services.hubspot.contacts import HubSpotContact, HubSpotContactsClient
from app.services.hubspot_files import HubSpotError
from tests.conftest import HUBSPOT_NOT_FOUND_HTML, hubspot_contact_not_found


@pytest.mark.parametrize(
    ("status", "error"),
    [
        (200, None),
        (404, None),
        (401, "token"),
        (403, "scope"),
        (429, "429"),
        (500, "500"),
        (None, "ConnectError"),
    ],
)
def test_find_by_email(status: int | None, error: str | None) -> None:
    email = "ada+card@example.com"

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "GET"
        assert request.url.raw_path.split(b"?")[0].endswith(b"/contacts/ada%2Bcard%40example.com")
        assert request.url.params["idProperty"] == "email"
        assert request.url.params["properties"] == "email,firstname,lastname,phone,jobtitle"
        assert request.headers["Authorization"] == "Bearer test-token"
        if status is None:
            raise httpx.ConnectError("offline", request=request)
        if status == 404:
            return hubspot_contact_not_found()
        return httpx.Response(status, json={"id": "42", "properties": {"email": email}})

    async def run() -> HubSpotContact | None:
        async with httpx.AsyncClient(
            base_url="https://api.hubapi.test", transport=httpx.MockTransport(handler)
        ) as http:
            return await HubSpotContactsClient(http, token="test-token").find_by_email(email)  # noqa: S106

    if error:
        with pytest.raises(HubSpotError, match=error):
            asyncio.run(run())
    elif status == 200:
        assert asyncio.run(run()) == HubSpotContact("42", email, {"email": email})
    else:
        assert asyncio.run(run()) is None


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(404, text="Not Found"),
        httpx.Response(404, json={"message": "no route"}),
        # Same body as HubSpot's real "no such contact", but not from HubSpot.
        httpx.Response(404, text=HUBSPOT_NOT_FOUND_HTML),
    ],
)
def test_404_without_hubspot_correlation_id_is_an_error(response: httpx.Response) -> None:
    """A routing/proxy 404 must not look like "no match" (Step 5 would create duplicates)."""

    async def run() -> HubSpotContact | None:
        async with httpx.AsyncClient(
            base_url="https://api.hubapi.test", transport=httpx.MockTransport(lambda _: response)
        ) as http:
            return await HubSpotContactsClient(http, token="t").find_by_email("a@example.com")  # noqa: S106

    with pytest.raises(HubSpotError, match="x-hubspot-correlation-id"):
        asyncio.run(run())


def test_lookup_uses_its_own_timeout() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return hubspot_contact_not_found()

    async def run() -> None:
        async with httpx.AsyncClient(
            base_url="https://api.hubapi.test", transport=httpx.MockTransport(handler), timeout=30
        ) as http:
            client = HubSpotContactsClient(http, token="t", timeout_s=5)  # noqa: S106
            await client.find_by_email("a@example.com")

    asyncio.run(run())
    assert seen[0].extensions["timeout"]["read"] == 5
