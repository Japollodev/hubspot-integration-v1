import asyncio
import json
from collections.abc import Callable
from typing import Any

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
        assert request.url.params["properties"] == "firstname,lastname,email,phone,jobtitle,website"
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


def _client_run(
    handler: Callable[[httpx.Request], httpx.Response], coro: Callable[..., Any]
) -> Any:
    async def run() -> Any:
        async with httpx.AsyncClient(
            base_url="https://api.hubapi.test", transport=httpx.MockTransport(handler)
        ) as http:
            return await coro(HubSpotContactsClient(http, token="t"))  # noqa: S106

    return asyncio.run(run())


def test_create_posts_properties_and_reports_created() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(201, json={"id": "7", "properties": {"email": "a@example.com"}})

    contact, created = _client_run(
        handler, lambda c: c.create({"email": "a@example.com", "firstname": "A"})
    )
    assert (contact.id, created) == ("7", True)
    assert seen[0].method == "POST"
    assert seen[0].url.path == "/crm/v3/objects/contacts"
    assert seen[0].headers["Authorization"] == "Bearer t"


def test_create_refuses_without_email() -> None:
    with pytest.raises(HubSpotError, match="without an email"):
        _client_run(lambda _: httpx.Response(201), lambda c: c.create({"firstname": "A"}))


def test_update_patches_only_given_properties() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"id": "7", "properties": {"phone": "555"}})

    contact = _client_run(handler, lambda c: c.update("7", {"phone": "555"}))
    assert contact.id == "7"
    assert seen[0].method == "PATCH"
    assert seen[0].url.path == "/crm/v3/objects/contacts/7"
    assert json.loads(seen[0].content) == {"properties": {"phone": "555"}}


def test_update_refuses_empty_properties() -> None:
    with pytest.raises(HubSpotError, match="empty"):
        _client_run(lambda _: httpx.Response(200), lambda c: c.update("7", {}))


@pytest.mark.parametrize(
    "response",
    [httpx.Response(200, text="OK"), httpx.Response(200, json={"unexpected": True})],
)
def test_update_with_unreadable_success_body_still_counts(response: httpx.Response) -> None:
    """5b review #4: a 2xx PATCH changed HubSpot; don't record it as failed."""
    contact = _client_run(lambda _: response, lambda c: c.update("7", {"phone": "555 0100"}))
    assert contact.id == "7"
    assert contact.properties == {"phone": "555 0100"}
