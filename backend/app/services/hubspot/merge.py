"""Step 5b: decide what an upload may write to a contact that already exists in HubSpot.

Pure functions, no I/O. The rule per extracted (non-blank) field:

| HubSpot value          | Result                                                  |
| ---------------------- | ------------------------------------------------------- |
| blank                  | fill: sent in the PATCH and listed in `filled_fields`   |
| same after normalizing | nothing                                                 |
| different              | conflict: never written, held in `conflicts` for review |

Normalizing is for COMPARISON only. What gets written is always the extracted value as-is.
Email is the match key, so it is never filled or reported as a conflict.
"""

import re
from collections.abc import Mapping
from dataclasses import dataclass, field

from app.services.hubspot.contacts import FIELD_TO_PROPERTY

# The match key: the contact was found BY this value, so it can't disagree.
MATCH_KEY = "email"

_NON_DIGITS = re.compile(r"\D")
_PHONE_EXTENSION = re.compile(r"(?:x|ext\.?) *[0-9]{1,6}$", re.IGNORECASE)
_URL_SCHEME = re.compile(r"^https?://")


@dataclass(frozen=True)
class MergePlan:
    # Our field name -> extracted value to write (only fields that are blank in HubSpot).
    fills: dict[str, str] = field(default_factory=dict)
    # Our field name -> {"hubspot": current value, "extracted": value read from the upload}.
    conflicts: dict[str, dict[str, str]] = field(default_factory=dict)


def phone_base(value: str) -> str:
    """Ignore a trailing extension for validation and comparison only."""
    return _PHONE_EXTENSION.sub("", value.rstrip(" ")).rstrip(" ")


def normalize_for_compare(name: str, value: str) -> str:
    """Comparison key for one field. Two values with the same key are "the same"."""
    if name == "phone":
        # "+1 (555) 010-2000" == "15550102000"
        return _NON_DIGITS.sub("", phone_base(value))
    if name == "website":
        # "https://www.Example.com/" == "example.com"
        key = _URL_SCHEME.sub("", value.strip().casefold())
        key = key.removeprefix("www.")
        return key.rstrip("/")
    # Names, job title (and anything added later): trim + casefold.
    return value.strip().casefold()


def _is_blank(value: str | None) -> bool:
    return value is None or not value.strip()


def plan_merge(
    extracted: Mapping[str, str | None],
    hubspot_properties: Mapping[str, str | None],
) -> MergePlan:
    """Compare extracted values (keyed by OUR field names) with an existing contact's
    properties (keyed by HUBSPOT property names, as returned by the contacts API).

    A property missing from `hubspot_properties` counts as blank: lookups request every
    property in FIELD_TO_PROPERTY, so HubSpot leaving one out means it has no value.
    """
    fills: dict[str, str] = {}
    conflicts: dict[str, dict[str, str]] = {}
    for name, value in extracted.items():
        if name == MATCH_KEY or value is None or _is_blank(value):
            continue
        property_name = FIELD_TO_PROPERTY.get(name)
        if property_name is None:
            continue  # not a contact property we write
        current = hubspot_properties.get(property_name)
        if current is None or _is_blank(current):
            fills[name] = value
        elif normalize_for_compare(name, current) != normalize_for_compare(name, value):
            conflicts[name] = {"hubspot": current, "extracted": value}
    return MergePlan(fills=fills, conflicts=conflicts)
