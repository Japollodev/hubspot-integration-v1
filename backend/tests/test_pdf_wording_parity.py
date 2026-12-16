"""Step 6 B12: the PDF uses the page's exact words.

The cases live in the frontend (`frontend/src/lib/wording-cases.json`) and the frontend's own
tests check the same file, so changing the wording on one side only fails one of the suites.
"""

import json
from pathlib import Path
from typing import Any

import pytest

from app.schemas.contacts import ContactLookupResult, ContactSaveResult
from app.schemas.uploads import FieldEvidenceOut
from app.services.pdf.wording import evidence_text, lookup_text, note_status_text, save_text

CASES_FILE = Path(__file__).resolve().parents[2] / "frontend" / "src" / "lib" / "wording-cases.json"

if not CASES_FILE.exists():  # e.g. a backend-only checkout or container
    pytest.skip(f"{CASES_FILE} not found", allow_module_level=True)

CASES: dict[str, list[dict[str, Any]]] = json.loads(CASES_FILE.read_text(encoding="utf-8"))


@pytest.mark.parametrize("case", CASES["lookup"], ids=lambda c: str(c["expected"]))
def test_lookup(case: dict[str, Any]) -> None:
    assert lookup_text(ContactLookupResult.model_validate(case["input"])) == case["expected"]


@pytest.mark.parametrize("case", CASES["save"], ids=lambda c: str(c["expected"]))
def test_save(case: dict[str, Any]) -> None:
    assert save_text(ContactSaveResult.model_validate(case["input"])) == case["expected"]


@pytest.mark.parametrize("case", CASES["note"], ids=lambda c: str(c["expected"]))
def test_note(case: dict[str, Any]) -> None:
    assert note_status_text(ContactSaveResult.model_validate(case["input"])) == case["expected"]


@pytest.mark.parametrize("case", CASES["evidence"], ids=lambda c: str(c["expected"]))
def test_evidence(case: dict[str, Any]) -> None:
    assert evidence_text(FieldEvidenceOut.model_validate(case["input"])) == case["expected"]
