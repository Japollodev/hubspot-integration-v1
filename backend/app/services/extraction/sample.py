"""Build-plan Step 2: a fixed contact so the UI and storage can be built before real extraction.

Step 5c adds a handwritten-notes sample for tests of the review flow.
"""

from app.services.extraction.base import ExtractedContact, FieldEvidence
from app.services.uploads import ValidatedImage

SAMPLE_CONTACT = ExtractedContact(
    first_name="Ada",
    last_name="Lovelace",
    email="ada.lovelace@example.com",
    phone="+1 555 0100",
    job_title="Head of Engineering",
    website="www.example.com",
    source_kind="business_card",
)

# Mirrors tests/fixtures/notes_handwritten.png (all details fictional). The phone was misread,
# which is exactly why handwritten uploads always go to the review page.
SAMPLE_HANDWRITTEN = ExtractedContact(
    first_name="Grace",
    last_name="Hopper",
    email="grace.hopper@example.com",
    phone=None,
    job_title=None,
    website=None,
    source_kind="handwritten_notes",
    notes=(
        "Met at the compilers meetup\n"
        "Wants a demo of the importer in January\n"
        "Team of 12, evaluating CRMs [illegible] Q2\n"
        "Send pricing sheet by Friday"
    ),
    evidence={
        "first_name": FieldEvidence("clear", "Grace"),
        "last_name": FieldEvidence("clear", "Hopper"),
        "email": FieldEvidence("clear", "grace.hopper@example.com"),
        "phone": FieldEvidence("partial", "555-01?-2000", "smudged"),
        "job_title": FieldEvidence("absent"),
        "website": FieldEvidence("absent"),
        "notes": FieldEvidence("partial", note="one word illegible"),
    },
)


class SampleContactExtractor:
    name = "sample"

    async def extract(self, image: ValidatedImage) -> ExtractedContact:
        return SAMPLE_CONTACT


class SampleHandwrittenExtractor:
    name = "sample"

    async def extract(self, image: ValidatedImage) -> ExtractedContact:
        return SAMPLE_HANDWRITTEN
