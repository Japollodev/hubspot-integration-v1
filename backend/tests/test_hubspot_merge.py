"""Step 5b merge rules: blank -> fill, same -> nothing, different -> conflict."""

import pytest

from app.services.hubspot.merge import MergePlan, normalize_for_compare, plan_merge


def test_blank_hubspot_field_is_filled() -> None:
    for blank in (None, "", "   "):
        plan = plan_merge({"phone": "+1 555 0100"}, {"phone": blank})
        assert plan == MergePlan(fills={"phone": "+1 555 0100"})


def test_property_missing_from_response_counts_as_blank() -> None:
    assert plan_merge({"job_title": "CTO"}, {}).fills == {"job_title": "CTO"}


def test_fill_writes_the_extracted_value_not_the_normalized_one() -> None:
    # Normalizing is for comparison only: the extracted value is written exactly as read.
    plan = plan_merge({"job_title": "  Head of Engineering "}, {"jobtitle": None})
    assert plan.fills == {"job_title": "  Head of Engineering "}


@pytest.mark.parametrize(
    ("name", "property_name", "extracted", "hubspot"),
    [
        ("first_name", "firstname", "Ada", " ada "),
        ("last_name", "lastname", "LOVELACE", "Lovelace"),
        ("job_title", "jobtitle", "Head of Engineering", "head of engineering"),
        ("phone", "phone", "+1 (555) 010-2000", "15550102000"),
        ("phone", "phone", "555-010-2000 x204", "555 010 2000"),
        ("phone", "phone", "555-010-2000 EXT. 204", "5550102000 ext204"),
        ("phone", "phone", "555.010.2000", "555 010 2000"),
        ("website", "website", "https://www.Example.com/", "example.com"),
        ("website", "website", "www.example.com", "http://example.com"),
    ],
)
def test_same_after_normalizing_is_nothing(
    name: str, property_name: str, extracted: str, hubspot: str
) -> None:
    assert plan_merge({name: extracted}, {property_name: hubspot}) == MergePlan()


@pytest.mark.parametrize(
    ("name", "property_name", "extracted", "hubspot"),
    [
        ("first_name", "firstname", "Ada", "Augusta"),
        ("job_title", "jobtitle", "Head of Engineering", "CTO"),
        ("phone", "phone", "+1 555 0100", "+1 555 9999"),
        ("website", "website", "example.com", "example.org"),
    ],
)
def test_different_value_is_a_conflict_not_a_fill(
    name: str, property_name: str, extracted: str, hubspot: str
) -> None:
    plan = plan_merge({name: extracted}, {property_name: hubspot})
    assert plan.fills == {}
    assert plan.conflicts == {name: {"hubspot": hubspot, "extracted": extracted}}


def test_email_is_never_a_fill_or_conflict() -> None:
    plan = plan_merge({"email": "ada@example.com"}, {"email": "ADA@EXAMPLE.COM"})
    assert plan == MergePlan()
    assert plan_merge({"email": "ada@example.com"}, {"email": None}) == MergePlan()


def test_blank_extracted_values_are_ignored() -> None:
    assert plan_merge({"phone": None, "job_title": "  "}, {"phone": "555"}) == MergePlan()


def test_mixed_fill_same_and_conflict() -> None:
    plan = plan_merge(
        {
            "email": "ada@example.com",
            "first_name": "Ada",
            "last_name": "Lovelace",
            "phone": "+1 555 0100",
            "job_title": "Head of Engineering",
        },
        {
            "email": "ada@example.com",
            "firstname": "ADA",
            "lastname": "King",
            "phone": None,
            "jobtitle": "",
        },
    )
    assert plan.fills == {"phone": "+1 555 0100", "job_title": "Head of Engineering"}
    assert plan.conflicts == {"last_name": {"hubspot": "King", "extracted": "Lovelace"}}


def test_normalize_for_compare() -> None:
    assert normalize_for_compare("phone", "+1 (555) 010-2000") == "15550102000"
    assert normalize_for_compare("website", "HTTPS://WWW.example.com/") == "example.com"
    assert normalize_for_compare("first_name", "  Ada ") == "ada"
