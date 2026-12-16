"""Step 6a B1: the HubSpot record link base (EU accounts) and its https-only rule."""

import pytest
from pydantic import ValidationError

from app.core.config import Settings
from app.services.hubspot.lookup import contact_record_url


def test_default_and_eu_record_links() -> None:
    assert contact_record_url("123", "77") == "https://app.hubspot.com/contacts/123/record/0-1/77"
    assert (
        contact_record_url("123", "77", app_base="https://app-eu1.hubspot.com")
        == "https://app-eu1.hubspot.com/contacts/123/record/0-1/77"
    )
    assert contact_record_url(None, "77") is None


@pytest.mark.parametrize(
    ("value", "normalized"),
    [
        ("https://app.hubspot.com", "https://app.hubspot.com"),
        ("https://app-eu1.hubspot.com/", "https://app-eu1.hubspot.com"),
    ],
)
def test_app_base_accepts_https_origins(value: str, normalized: str) -> None:
    assert Settings(hubspot_app_base=value, log_json=False).hubspot_app_base == normalized


@pytest.mark.parametrize(
    "value",
    [
        "http://app.hubspot.com",
        "javascript:alert(1)",
        "https://app.hubspot.com/x",
        "app.hubspot.com",
    ],
)
def test_app_base_rejects_anything_else(value: str) -> None:
    with pytest.raises(ValidationError, match="HUBSPOT_APP_BASE"):
        Settings(hubspot_app_base=value, log_json=False)
