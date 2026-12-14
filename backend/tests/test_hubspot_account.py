import asyncio
from typing import Any

import httpx
import pytest
from pydantic import SecretStr

from app.core.config import Settings
from app.core.errors import AppError
from app.services.hubspot.account import (
    WrongHubSpotAccountError,
    account_verified,
    fetch_portal_id,
    require_verified_account,
    verify_hubspot_account,
)
from app.services.hubspot_files import HubSpotError
from tests.conftest import ClientFactory


def run_verify(settings: Settings, response: httpx.Response | None) -> tuple[bool, int]:
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        assert request.url.path == "/account-info/v3/details"
        if response is None:
            raise httpx.ConnectError("offline", request=request)
        return response

    async def run() -> bool:
        async with httpx.AsyncClient(
            base_url="https://api.hubapi.test", transport=httpx.MockTransport(handler)
        ) as http:
            return await verify_hubspot_account(http, settings)

    return asyncio.run(run()), len(calls)


def settings(**overrides: Any) -> Settings:
    base: dict[str, Any] = {
        "environment": "development",
        "hubspot_access_token": SecretStr("tok"),
        "hubspot_portal_id": "123",
        "log_json": False,
    }
    base.update(overrides)
    return Settings(**base)


def test_matching_portal_is_verified() -> None:
    assert run_verify(settings(), httpx.Response(200, json={"portalId": 123})) == (True, 1)


def test_wrong_portal_refuses_to_start() -> None:
    with pytest.raises(WrongHubSpotAccountError, match="portal 999"):
        run_verify(settings(), httpx.Response(200, json={"portalId": 999}))


@pytest.mark.parametrize(
    "overrides",
    [{"environment": "test"}, {"hubspot_access_token": None}, {"hubspot_portal_id": None}],
)
def test_skipped_without_inputs(overrides: dict[str, Any]) -> None:
    assert run_verify(settings(**overrides), httpx.Response(200, json={"portalId": 1})) == (
        False,
        0,
    )


@pytest.mark.parametrize("response", [None, httpx.Response(401), httpx.Response(200, json={})])
def test_unconfirmed_when_hubspot_errors(response: httpx.Response | None) -> None:
    assert run_verify(settings(), response) == (False, 1)


def test_fetch_portal_id_raises_on_error() -> None:
    async def run() -> str:
        async with httpx.AsyncClient(
            base_url="https://api.hubapi.test",
            transport=httpx.MockTransport(lambda _: httpx.Response(403)),
        ) as http:
            return await fetch_portal_id(http, token="t")  # noqa: S106

    with pytest.raises(HubSpotError, match="403"):
        asyncio.run(run())


def test_account_verified_and_write_gate(make_client: ClientFactory) -> None:
    client = make_client()
    request = type("R", (), {"app": client.app})()
    client.app.state.hubspot_account_verified = False  # type: ignore[attr-defined]
    assert account_verified(request) is False
    with pytest.raises(AppError) as excinfo:
        require_verified_account(request)
    assert excinfo.value.status_code == 503
    assert excinfo.value.code == "hubspot_unverified"

    client.app.state.hubspot_account_verified = True  # type: ignore[attr-defined]
    assert account_verified(request) is True
    require_verified_account(request)
