"""The batch LLM egress path must never send a revealing mask style to a provider.

``resolve_llm_masking`` hands the transcript builders the config that summarization,
speaker identification and topic extraction mask with. ``style`` in that config is the
person's DISPLAY preference, and ``blur`` renders a span as markup that wraps the ORIGINAL
text (``spans.placeholder``) so the UI can reveal it on hover. Chat forced ``label`` for its
own egress; the batch path did not, so a user who picked ``blur`` with ``redact_before_llm``
on had every "masked" PII span posted to the provider in clear.

The assertions are on the OUTGOING TEXT the real builders produce, with the real masker.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import cast
from unittest.mock import MagicMock
from unittest.mock import patch

import pytest

from app.core import redaction_defaults
from app.core.redaction_config import EffectiveRedactionConfig
from app.models.media import MediaFile
from app.services.redaction.llm_guard import resolve_llm_masking
from app.services.transcripts.transcript_builders import build_full_transcript
from app.services.transcripts.transcript_builders import build_speaker_segments

SSN = "123-45-6789"
TEXT = f"my ssn is {SSN} ok"


def _segment() -> SimpleNamespace:
    return SimpleNamespace(
        text=TEXT,
        redactions=[{"category": "pii", "entity_type": "SSN", "char_start": 10, "char_end": 21}],
        words=None,
        start_time=0.0,
        end_time=5.0,
        speaker=SimpleNamespace(
            name="SPEAKER_00",
            display_name="Dana",
            verified=True,
            confidence=None,
            identity_source=None,
        ),
    )


def _owner_policy(style: str) -> EffectiveRedactionConfig:
    return EffectiveRedactionConfig(
        enabled=True,
        detectors={"pii"},
        enabled_categories={"pii"},
        pii_entities={"SSN"},
        style=style,
        redact_before_llm=True,
    )


def _scanned_file() -> MediaFile:
    """A duck-typed ``MediaFile``: only the columns the gate reads."""
    return cast(
        MediaFile,
        SimpleNamespace(
            id=5,
            user_id=7,
            organization_id=None,
            redaction_status=redaction_defaults.REDACTION_STATUS_DONE,
            redaction_coverage=None,
            language="en",
        ),
    )


@pytest.mark.parametrize("style", ["blur", "first_letter", "asterisks"])
def test_the_batch_egress_config_never_reveals_the_original(style):
    with patch(
        "app.services.redaction.llm_guard.resolve_effective_config",
        return_value=_owner_policy(style),
    ):
        cfg = resolve_llm_masking(MagicMock(), _scanned_file(), egress="local")

    prompt = build_full_transcript([_segment()], cfg)
    rows = build_speaker_segments([_segment()], redaction_cfg=cfg)

    assert SSN not in prompt
    assert SSN not in rows[0]["text"]
    assert "[SSN]" in prompt
    assert "redacted" not in prompt, "no display markup may reach a provider"


def test_the_owners_display_preference_is_left_alone():
    """Forcing ``label`` is for the provider-bound copy only, never the stored preference."""
    policy = _owner_policy("blur")
    with patch("app.services.redaction.llm_guard.resolve_effective_config", return_value=policy):
        resolve_llm_masking(MagicMock(), _scanned_file(), egress="local")

    assert policy.style == "blur"
