import asyncio

import httpx
import pytest

from app.services.hubspot.contacts import HubSpotContact, HubSpotContactsClient
from app.services.hubspot_files import HubSpotError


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
