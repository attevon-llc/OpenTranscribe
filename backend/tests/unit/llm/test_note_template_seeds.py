"""The seeded system prompts as a set: each asks for the envelope, survives ``format``, is wired.

A note template promises the six envelope keys (``services/summary_envelope``). Checking one
prompt by hand misses the next one someone adds, so this walks ``SYSTEM_PROMPT_SEEDS`` and holds
every curated entry to the same rules (the v0.10.0 design notes).
"""

from __future__ import annotations

import json
import re
from types import SimpleNamespace
from typing import Any
from typing import cast

import pytest
from sqlalchemy.orm import Session

from app import initial_data
from app.core.prompt_content_types import ALLOWED_CONTENT_TYPES
from app.core.prompt_content_types import SELECTABLE_CONTENT_TYPES
from app.core.prompt_seeds import SYSTEM_PROMPT_SEEDS
from app.core.prompt_seeds import PromptSeed
from app.initial_data import _ensure_system_prompts
from app.models.prompt import SummaryPrompt
from app.services.llm.llm_service import LLMService
from app.services.llm.llm_types import LLMConfig
from app.services.llm.llm_types import LLMProvider
from app.services.llm.llm_types import LLMResponse
from app.services.summaries.summary_envelope import ENVELOPE_KEYS
from app.services.summaries.summary_envelope import ensure_envelope

pytestmark = pytest.mark.unit

CURATED = [seed for seed in SYSTEM_PROMPT_SEEDS if seed.envelope_version is not None]

#: Curated prompts whose skeleton does not name the six keys itself: the envelope fills them in.
#: The Q&A panel predates the envelope and keeps its own shape (a `Questions` list).
FILLED_BY_ENVELOPE = {"qa_panel"}

#: The four templates added by #562, which must ask for the envelope directly.
NEW_TEMPLATES = {"meeting", "standup", "one_on_one", "interview"}


def _ids(seeds: list[PromptSeed]) -> list[str]:
    return [seed.content_type for seed in seeds]


def _skeleton(seed: PromptSeed) -> dict[str, Any]:
    """The JSON object the prompt tells the model to produce, parsed."""
    rendered = seed.prompt_text.format(transcript="T", speaker_data="{}")
    block = rendered.split("<output_format>", 1)[1].split("</output_format>", 1)[0]
    skeleton: dict[str, Any] = json.loads(block[block.index("{") :])
    return skeleton


def test_the_registry_has_at_most_one_system_default_per_content_type() -> None:
    """``unique_system_default_per_content_type`` would reject the second at startup."""
    types = [seed.content_type for seed in SYSTEM_PROMPT_SEEDS]
    assert len(types) == len(set(types))
    assert len({seed.name for seed in SYSTEM_PROMPT_SEEDS}) == len(SYSTEM_PROMPT_SEEDS)


def test_every_seeded_type_is_known_and_every_selectable_new_type_is_seeded() -> None:
    seeded = {seed.content_type for seed in SYSTEM_PROMPT_SEEDS}
    assert seeded <= ALLOWED_CONTENT_TYPES
    assert seeded >= NEW_TEMPLATES
    assert NEW_TEMPLATES <= SELECTABLE_CONTENT_TYPES


def test_the_universal_prompt_and_every_new_template_are_marked_curated() -> None:
    """Marking is what makes ``summary_schema_version`` 2 and fills the envelope."""
    by_type = {seed.content_type: seed for seed in SYSTEM_PROMPT_SEEDS}
    for content_type in NEW_TEMPLATES | {"general", "qa_panel"}:
        assert by_type[content_type].envelope_version == 1, content_type
    assert by_type["speaker_identification"].envelope_version is None


@pytest.mark.parametrize("seed", CURATED, ids=_ids(CURATED))
def test_a_curated_prompt_survives_format_and_substitutes_both_fields(seed: PromptSeed) -> None:
    rendered = seed.prompt_text.format(transcript="UNIQUE-TRANSCRIPT", speaker_data="UNIQUE-SPK")
    assert "UNIQUE-TRANSCRIPT" in rendered
    assert "UNIQUE-SPK" in rendered
    assert not re.search(r"\{(transcript|speaker_data)\}", rendered)


@pytest.mark.parametrize("seed", CURATED, ids=_ids(CURATED))
def test_a_curated_prompt_asks_for_the_envelope_keys(seed: PromptSeed) -> None:
    asked = set(_skeleton(seed))
    if seed.content_type in FILLED_BY_ENVELOPE:
        assert not set(ENVELOPE_KEYS) <= asked
    else:
        assert set(ENVELOPE_KEYS) <= asked, sorted(set(ENVELOPE_KEYS) - asked)


@pytest.mark.parametrize("seed", CURATED, ids=_ids(CURATED))
def test_the_envelope_completes_whatever_the_prompt_asks_for(seed: PromptSeed) -> None:
    """The stored summary has all six keys and keeps every key the prompt asked for."""
    emitted = {key: "x" for key in _skeleton(seed) if key != "metadata"}
    stored = ensure_envelope(emitted)
    assert set(ENVELOPE_KEYS) <= set(stored)
    assert set(emitted) <= set(stored)


def test_every_example_output_in_a_prompt_parses_and_names_the_envelope() -> None:
    """The universal prompt ships a worked example; a broken one teaches the model broken JSON."""
    examples = [
        example
        for seed in CURATED
        for example in re.findall(
            r"<example_output>(.*?)</example_output>",
            seed.prompt_text.format(transcript="T", speaker_data="{}"),
            re.S,
        )
    ]
    assert examples, "no worked example found: the extraction regex or the prompts changed"
    for example in examples:
        assert set(ENVELOPE_KEYS) <= set(json.loads(example))


class _Session:
    """Stand-in for the ORM session: ``added`` is what the seeder creates."""

    def __init__(self) -> None:
        self.added: list[SummaryPrompt] = []

    def add(self, obj: SummaryPrompt) -> None:
        self.added.append(obj)

    def flush(self) -> None:
        return None

    def commit(self) -> None:
        return None

    def rollback(self) -> None:
        return None


def _existing_prompt(monkeypatch: pytest.MonkeyPatch, row: object | None) -> None:
    """Make the seeder's one lookup find ``row`` under every seeded content type (or nothing)."""
    monkeypatch.setattr(
        initial_data,
        "system_prompts_by_content_type",
        lambda _db, types: dict.fromkeys(types, row) if row is not None else {},
    )


def test_a_fresh_install_creates_every_seed_with_its_envelope_version(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _existing_prompt(monkeypatch, None)
    session = _Session()
    _ensure_system_prompts(cast("Session", session))
    created = {row.content_type: row for row in session.added}
    assert set(created) == {seed.content_type for seed in SYSTEM_PROMPT_SEEDS}
    for seed in SYSTEM_PROMPT_SEEDS:
        row = created[seed.content_type]
        assert row.envelope_version == seed.envelope_version
        assert row.prompt_text == seed.prompt_text
        assert row.is_system_default is True


def test_an_upgrade_marks_an_existing_row_without_touching_its_text(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A system prompt seeded before the envelope existed becomes a template; an edit survives."""
    row = SimpleNamespace(envelope_version=None, prompt_text="edited by an admin")
    _existing_prompt(monkeypatch, row)
    session = _Session()
    _ensure_system_prompts(cast("Session", session))
    assert row.envelope_version == 1
    assert row.prompt_text == "edited by an admin"
    assert session.added == []


def test_an_upgrade_leaves_a_row_with_a_newer_envelope_version_alone(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    row = SimpleNamespace(envelope_version=7, prompt_text="x")
    _existing_prompt(monkeypatch, row)
    _ensure_system_prompts(cast("Session", _Session()))
    assert row.envelope_version == 7


# --- the chunked path -----------------------------------------------------------------------


def _service(
    monkeypatch: pytest.MonkeyPatch, seed: PromptSeed
) -> tuple[LLMService, list[list[dict]]]:
    """A real ``LLMService`` whose model call returns the prompt's own skeleton, recording requests."""
    service = LLMService(
        LLMConfig(
            provider=LLMProvider.CUSTOM,
            model="m",
            base_url="http://127.0.0.1:9/v1",
            api_key="k",
            max_tokens=8192,
        )
    )
    reply = json.dumps(dict.fromkeys(_skeleton(seed), "x"))
    sent: list[list[dict]] = []

    def chat_completion(messages: list[dict], **_kwargs: object) -> LLMResponse:
        sent.append(messages)
        return LLMResponse(content=reply, finish_reason="stop")

    monkeypatch.setattr(service, "chat_completion", chat_completion)
    return service, sent


@pytest.mark.parametrize("seed", CURATED, ids=_ids(CURATED))
def test_a_curated_prompt_drives_both_steps_of_the_chunked_path(
    monkeypatch: pytest.MonkeyPatch, seed: PromptSeed
) -> None:
    """A long recording is summarised per section, then the section summaries are combined.

    Both steps format the SAME prompt (``llm_summarization``), so the prompt must work with a
    transcript slice and with the combine step's labelled section summaries.
    """
    service, sent = _service(monkeypatch, seed)

    section = service._summarize_section("SLICE-TEXT-ALPHA", 1, 2, {}, seed.prompt_text)
    assert set(_skeleton(seed)) <= set(section)
    assert "SLICE-TEXT-ALPHA" in sent[-1][-1]["content"]

    combined = service._combine_sections([section, section], {}, seed.prompt_text, 2)
    assert set(ENVELOPE_KEYS) <= set(ensure_envelope(combined)) | set(combined)
    assert "SECTION SUMMARIES TO COMBINE" in sent[-1][-1]["content"]
