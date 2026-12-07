import httpx
import pytest

from tests.conftest import ClientFactory


@pytest.mark.parametrize(
    ("email", "token_configured", "code", "status", "reason"),
    [
        (" ADA@EXAMPLE.COM ", True, 200, "matched", None),
        ("ada@example.com", True, 404, "no_match", None),
        ("", True, 200, "not_checked", "email missing or invalid"),
        ("invalid", True, 200, "not_checked", "email missing or invalid"),
        (None, True, 200, "not_checked", "email missing or invalid"),
        ("ada@example.com", False, 200, "not_checked", "no HubSpot token"),
        ("ada@example.com", True, 500, "failed", "HubSpot returned 500 for contact lookup"),
    ],
)
def test_lookup_route(
    make_client: ClientFactory,
    email: str | None,
    token_configured: bool,
    code: int,
    status: str,
    reason: str | None,
) -> None:
    client = make_client(
        hubspot_access_token="test-token" if token_configured else None, hubspot_portal_id="123"
    )
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if code == 404:
            return httpx.Response(
                404,
                json={
                    "status": "error",
                    "category": "OBJECT_NOT_FOUND",
                    "message": "Object not found.",
                },
            )
        return httpx.Response(code, json={"id": "42", "properties": {"email": "ada@example.com"}})

    app = client.app
    original_http = app.state.hubspot_http  # type: ignore[attr-defined]
    mock_http = httpx.AsyncClient(
        base_url="https://api.hubapi.test", transport=httpx.MockTransport(handler)
    )
    app.state.hubspot_http = mock_http  # type: ignore[attr-defined]
    try:
        response = client.post("/api/contacts/lookup", json={"email": email})
    finally:
        app.state.hubspot_http = original_http  # type: ignore[attr-defined]
        assert client.portal is not None
        client.portal.call(mock_http.aclose)

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == status
    assert body["reason"] == reason
    assert len(seen) == (0 if status == "not_checked" else 1)
    if status == "matched":
        assert body["email"] == "ada@example.com"
        assert body["contact_id"] == "42"
        assert body["record_url"] == "https://app.hubspot.com/contacts/123/record/0-1/42"


def test_lookup_route_is_disabled_in_production(make_client: ClientFactory) -> None:
    client = make_client(environment="production", hubspot_access_token="test-token")  # noqa: S106
    response = client.post("/api/contacts/lookup", json={"email": "ada@example.com"})
    assert response.status_code == 404
