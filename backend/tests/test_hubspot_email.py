import pytest

from app.services.hubspot.email import normalize_email


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("ada@example.com", "ada@example.com"),
        (" Ada+Card@EXAMPLE.COM ", "ada+card@example.com"),
        ("ada.example.com", None),
        (None, None),
        ("", None),
    ],
)
def test_normalize_email(raw: str | None, expected: str | None) -> None:
    assert normalize_email(raw) == expected
