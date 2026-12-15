"""Build-plan Step 3: structured contact extraction from a photo with OpenAI vision (or any
OpenRouter vision model). Step 5c: the photo is a business card OR a page of handwritten notes;
the model classifies it and, for notes, transcribes the talking points verbatim.

Two layers keep "absent or unreadable fields stay blank":
1. The prompt tells the model to transcribe only, never infer, and to rate each field's legibility.
2. `apply_blank_rules` enforces it in code: a value survives only if the model rated it "clear"
   (and, for email, it has an email shape). Models can still guess; this guard cannot.

The model's raw reading (`source_text`, legibility, note) is kept as evidence for review.

Notes are different: one bad word must not drop the whole page. `clean_notes` keeps every
legible line and the model marks unreadable words "[illegible]" in place.
"""

import base64
import re
from typing import Literal

import openai
from openai import AsyncOpenAI
from pydantic import BaseModel, Field

from app.services.extraction.base import (
    CONTACT_FIELDS,
    NOTES_FIELD,
    PROVIDER_LABELS,
    AIProvider,
    ExtractedContact,
    ExtractionError,
    FieldEvidence,
    OpenAIKeyError,
    SourceKind,
)
from app.services.extraction.image_prep import prepare_for_vision
from app.services.uploads import ValidatedImage

# Deliberately loose: a shape check that catches misreads ("ada@exarnple"), not real validation
# (that is Step 4). local@domain.tld, no spaces, TLD of 2+ letters.
EMAIL_SHAPE = re.compile(r"^[^@\s]+@[^@\s]+\.[A-Za-z]{2,}$")
# Same idea for websites: optional scheme, dotted host with a 2+ letter TLD, optional path.
WEBSITE_SHAPE = re.compile(r"^(https?://)?([A-Za-z0-9-]+\.)+[A-Za-z]{2,}(:\d+)?(/\S*)?$")

SYSTEM_PROMPT = """\
The image is either a business card or a page of handwritten notes about a contact. \
Transcribe what is written exactly; you are a transcriber, not an assistant.

First classify the image in source_kind:
- "business_card": a printed business card.
- "handwritten_notes": a handwritten page (notebook, sticky note, notepad) about a person.
- "unknown": anything else, or you can't tell.

Contact fields (both kinds; a field that isn't written is "absent"):
- Transcribe only. Never infer, guess, complete, or correct a value. Do not build an email from \
a name and a website, do not add a country code, do not fix spelling.
- For each field, rate legibility:
  - "clear": every character is written and you can read it with certainty.
  - "partial": the field is there but some characters are blurred, cut off, or uncertain.
  - "unreadable": the field is there but cannot be read.
  - "absent": the field is not there.
- value: the exact text when legibility is "clear"; otherwise null.
- source_text: the characters you can actually see for this field, even when partial \
(use "?" for unreadable characters); null when absent.
- note: a few words on why the field is not clear (e.g. "blurred", "cut off"); otherwise null.
- first_name / last_name: split the person's name into given name(s) and family name.
- job_title: the person's role or title, not the company name.
- phone: the primary phone number exactly as written, including any + and spacing.
- website: the website exactly as written (e.g. "www.example.com"); "absent" if none is \
written. Never derive it from the email address.

notes (handwritten_notes only):
- text: every talking point, description and reminder on the page that is NOT one of the \
contact fields above, transcribed verbatim, one point per line, each line starting with "- ". \
Keep the writer's words and order. Never summarize, merge, reword or add anything.
- Replace each word you cannot read with [illegible]; keep the rest of the line.
- legibility: "clear" if every word was read, "partial" if any [illegible] remains, \
"unreadable" if nothing could be read, "absent" if there are no notes.
- For a business card or unknown image: text null, legibility "absent".
"""

USER_PROMPT = "Classify this image and extract the contact details and any handwritten notes."


class CardField(BaseModel):
    """One field as the model read it. Every key is required (nullable) for strict outputs."""

    value: str | None = Field(description="Exact text if legibility is 'clear', else null.")
    source_text: str | None = Field(description="Visible characters, '?' for unreadable ones.")
    legibility: Literal["clear", "partial", "unreadable", "absent"]
    note: str | None = Field(description="Why the field is not clear, else null.")


class NotesField(BaseModel):
    """Transcribed handwritten notes. Every key is required (nullable) for strict outputs."""

    text: str | None = Field(description="Verbatim notes, one '- ' line per point, else null.")
    legibility: Literal["clear", "partial", "unreadable", "absent"]
    note: str | None = Field(description="Why the notes are not clear, else null.")


class CardExtraction(BaseModel):
    """Structured-output schema sent to OpenAI (business card or handwritten notes).

    `source_kind` comes first so the model classifies the image before reading fields.
    """

    source_kind: Literal["business_card", "handwritten_notes", "unknown"]
    first_name: CardField
    last_name: CardField
    email: CardField
    phone: CardField
    job_title: CardField
    website: CardField
    notes: NotesField


# Longest transcription kept from the model (the HubSpot note body has its own, smaller cap).
MAX_NOTES_CHARS = 20_000
_BULLET = re.compile(r"^(?:[-*\u2022\u2013]|\d+[.)])\s+")
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")


def clean_notes(text: str | None) -> str | None:
    """Normalize a transcription to one point per line, without bullet markers.

    Keeps every legible line (and the "[illegible]" markers inside them): one unreadable word
    never drops the note. Control characters are removed; blank lines are dropped.
    """
    if not text:
        return None
    lines: list[str] = []
    for raw in text.splitlines():
        line = " ".join(_CONTROL.sub(" ", raw).split())
        line = _BULLET.sub("", line).strip()
        if line:
            lines.append(line)
    cleaned = "\n".join(lines)[:MAX_NOTES_CHARS].strip()
    return cleaned or None


def _clean(text: str | None) -> str | None:
    text = " ".join(text.split()) if text else None
    return text or None


def apply_blank_rules(raw: CardExtraction, *, model: str | None = None) -> ExtractedContact:
    """Keep a value only when the model rated it clear and it passes shape checks.

    Anything blanked keeps its evidence (what was seen + why it was blanked).
    """
    values: dict[str, str | None] = {}
    evidence: dict[str, FieldEvidence] = {}

    for name in CONTACT_FIELDS:
        read: CardField = getattr(raw, name)
        value = _clean(read.value)
        source_text = _clean(read.source_text) or value
        legibility = read.legibility
        note = _clean(read.note)

        if legibility != "clear":
            value = None
        elif value is None:
            # "clear" but nothing to show is contradictory; treat as not readable.
            legibility, note = "unreadable", note or "no text returned"
        elif name == "email" and not EMAIL_SHAPE.match(value):
            value = None
            legibility, note = "partial", "not a valid email shape"
        elif name == "website" and not WEBSITE_SHAPE.match(value):
            value = None
            legibility, note = "partial", "not a valid website shape"

        values[name] = value
        evidence[name] = FieldEvidence(legibility=legibility, source_text=source_text, note=note)

    source_kind: SourceKind = raw.source_kind
    notes: str | None = None
    if source_kind == "handwritten_notes":
        notes = clean_notes(raw.notes.text)
        legibility = raw.notes.legibility
        if notes is None:
            legibility = "absent" if legibility == "absent" else "unreadable"
        elif legibility in ("absent", "unreadable"):
            legibility = "partial"  # text came back after all: keep it, flag it for review
        evidence[NOTES_FIELD] = FieldEvidence(legibility=legibility, note=_clean(raw.notes.note))

    return ExtractedContact(
        **values, source_kind=source_kind, notes=notes, evidence=evidence, model=model
    )


class OpenAIContactExtractor:
    """Uses the caller's (user's) OpenAI or OpenRouter key via the injected client.

    OpenAI goes through the Responses API. OpenRouter goes through Chat Completions, its primary
    OpenAI-compatible API for image input + structured outputs, with `require_parameters` so it
    only routes to providers that honour the strict JSON schema. Never logs the key.
    """

    def __init__(
        self, client: AsyncOpenAI, *, model: str, max_px: int, provider: AIProvider = "openai"
    ) -> None:
        self._client = client
        self._model = model
        self._max_px = max_px
        self._provider: AIProvider = provider
        self.name: str = provider

    async def extract(self, image: ValidatedImage) -> ExtractedContact:
        data, mime = prepare_for_vision(image, max_px=self._max_px)
        data_url = f"data:{mime};base64,{base64.b64encode(data).decode('ascii')}"
        label = PROVIDER_LABELS[self._provider]

        try:
            if self._provider == "openrouter":
                parsed = await self._read_with_chat_completions(data_url)
            else:
                parsed = await self._read_with_responses(data_url)
        except openai.AuthenticationError as exc:
            raise OpenAIKeyError("invalid", self._provider) from exc
        except openai.APIError as exc:
            raise _to_extraction_error(exc, self._model, self._provider) from exc
        except (openai.LengthFinishReasonError, openai.ContentFilterFinishReasonError) as exc:
            raise ExtractionError(f"{label} did not return a complete reading.") from exc

        if not isinstance(parsed, CardExtraction):
            raise ExtractionError(f"{label} declined to read this image.", code="openai_refused")
        return apply_blank_rules(parsed, model=self._model)

    async def _read_with_responses(self, data_url: str) -> CardExtraction | None:
        response = await self._client.responses.parse(
            model=self._model,
            instructions=SYSTEM_PROMPT,
            input=[
                {
                    "role": "user",
                    "content": [
                        {"type": "input_text", "text": USER_PROMPT},
                        {"type": "input_image", "image_url": data_url, "detail": "high"},
                    ],
                }
            ],
            text_format=CardExtraction,
            temperature=0,
            store=False,  # don't retain users' card photos on OpenAI's side
        )
        return response.output_parsed

    async def _read_with_chat_completions(self, data_url: str) -> CardExtraction | None:
        completion = await self._client.chat.completions.parse(
            model=self._model,
            messages=[
                {"role": "system", "content": SYSTEM_PROMPT},
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": USER_PROMPT},
                        {"type": "image_url", "image_url": {"url": data_url, "detail": "high"}},
                    ],
                },
            ],
            response_format=CardExtraction,
            temperature=0,
            # Only route to OpenRouter providers that support every parameter we send
            # (here: the strict json_schema), instead of silently ignoring the schema.
            extra_body={"provider": {"require_parameters": True}},
        )
        if not completion.choices:
            return None
        return completion.choices[0].message.parsed


def _to_extraction_error(
    exc: openai.APIError, model: str, provider: AIProvider = "openai"
) -> ExtractionError:
    """Map SDK errors to short, user-safe messages (no key material, no raw payloads)."""
    label = PROVIDER_LABELS[provider]
    if isinstance(exc, openai.APITimeoutError):
        return ExtractionError(f"{label} timed out reading the photo.", code="openai_timeout")
    if isinstance(exc, openai.APIConnectionError):
        return ExtractionError(f"{label} could not be reached.", code="openai_unreachable")
    if isinstance(exc, openai.RateLimitError):
        return ExtractionError(
            f"Your {label} account hit a rate limit or is out of quota.",
            code="openai_rate_limited",
        )
    status = getattr(exc, "status_code", None)
    if status == 402:  # OpenRouter: insufficient credits
        return ExtractionError(
            f"Your {label} account is out of credits.", code="openai_rate_limited"
        )
    if isinstance(exc, openai.PermissionDeniedError | openai.NotFoundError):
        return ExtractionError(
            f"Your {label} key can't use the model '{model}'.", code="openai_model_unavailable"
        )
    return ExtractionError(
        f"{label} returned an error{f' ({status})' if status else ''}.", code="openai_error"
    )
