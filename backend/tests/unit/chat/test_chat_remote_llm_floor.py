"""The remote-LLM PII floor on the chat egress plane (v0.10.0 decision D1, option b).

Chat re-masks retrieved transcript text before the model sees it, but only when the
policy said ``enabled and redact_before_llm``. Redaction is off by default, so a chat turn
answered by a hosted provider sent retrieved excerpts with their PII in clear. With the
floor, a REMOTE turn (``chat/masking._egress_kwargs`` -> ``remote_llm=True``) masks PII
whatever the policy says; a local turn and a turn with no LLM at all are unchanged.

The effect tests run the real ``mask_chunks`` through the inline detector path (the unit
suite's fake text engine detects a real e-mail address) and assert on the outgoing text.
"""

from __future__ import annotations

from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import MagicMock
from unittest.mock import patch

import pytest

from app.core import redaction_defaults
from app.core.redaction_config import EffectiveRedactionConfig
from app.services.chat import redactor
from app.services.chat.masking import _build_digest_mask_kwargs
from app.services.chat.masking import _build_mask_kwargs
from app.services.chat.redactor import mask_chunks
from app.services.chat.settings import ChatSettings
from app.services.search.chunk_retrieval import ChunkHit

pytestmark = pytest.mark.unit

EMAIL = "alice@example.com"
TEXT = f"Email me at {EMAIL} to confirm"


@pytest.fixture(autouse=True)
def _engine(fake_text_engine):
    """The scripted engine ``Text`` service: the inline masker's real detector call."""
    return fake_text_engine


@contextmanager
def _one_session(db):
    yield db


def _factory(db):
    return lambda: _one_session(db)


def _chunk() -> ChunkHit:
    return ChunkHit(
        file_uuid="11111111-1111-1111-1111-111111111111",
        file_id=5,
        chunk_index=0,
        content=TEXT,
        title="Call",
        speaker="Dana",
        start_time=10.0,
        end_time=40.0,
    )


def _db_no_cached_spans() -> MagicMock:
    """A self-owned, scanned file with no segments: forces the INLINE masking path."""
    db = MagicMock()
    scan_q = MagicMock()
    scan_q.filter.return_value.first.return_value = SimpleNamespace(
        id=5,
        redaction_status="done",
        redaction_coverage=None,
        language="en",
        user_id=1,
        organization_id=None,
    )
    seg_q = MagicMock()
    seg_q.filter.return_value.order_by.return_value.all.return_value = []
    db.query.side_effect = [scan_q, seg_q]
    return db


def _redaction_off(*, floor: bool = True) -> EffectiveRedactionConfig:
    return EffectiveRedactionConfig(
        enabled=False,
        detectors=set(),
        enabled_categories=set(),
        pii_entities=set(redaction_defaults.DEFAULT_REDACTION_PII_ENTITIES),
        redact_before_llm=True,
        mask_pii_for_remote_llm=floor,
    )


def _mask(policy: EffectiveRedactionConfig, **kwargs) -> str:
    with patch("app.services.redaction.config.resolve_effective_config", return_value=policy):
        masked = mask_chunks(_factory(_db_no_cached_spans()), [_chunk()], user_id=1, **kwargs)
    return masked[0].content


def test_a_remote_turn_masks_pii_with_redaction_off():
    outgoing = _mask(_redaction_off(), remote_llm=True)

    assert EMAIL not in outgoing
    assert "Email me at" in outgoing, "masked, not withheld: the inline detector ran"


def test_a_turn_with_no_remote_provider_is_unchanged_with_redaction_off():
    """The control for the test above: same chunk, same policy, no remote provider."""
    assert _mask(_redaction_off()) == TEXT


def test_a_local_turn_is_unchanged_with_redaction_off():
    assert _mask(_redaction_off(), unmask_for_local=True) == TEXT


def test_the_admin_can_switch_the_floor_off():
    assert _mask(_redaction_off(floor=False), remote_llm=True) == TEXT


def test_the_floor_reaches_every_file_through_the_strictest_wins_union():
    """The floor is applied to the REQUESTER's policy before the per-file union; the
    union ORs ``enabled``/``redact_before_llm`` and the categories, so a file owned by
    someone whose own policy is fully permissive is still masked for a remote turn."""
    with patch(
        "app.services.redaction.config.resolve_effective_config", return_value=_redaction_off()
    ):
        inputs = redactor._gather(_factory(MagicMock()), 1, remote_llm=True)

    assert inputs.applies is True
    assert inputs.cfg.enabled is True
    assert inputs.cfg.redact_before_llm is True
    assert "pii" in inputs.cfg.enabled_categories


_LOCAL_LLM = SimpleNamespace(
    config=SimpleNamespace(provider="ollama", base_url="http://127.0.0.1:11434/v1")
)
_REMOTE_LLM = SimpleNamespace(config=SimpleNamespace(provider="gemini", base_url=None))
_UNPLACEABLE_LLM = SimpleNamespace(config=SimpleNamespace(provider="", base_url=None))


@pytest.mark.parametrize(
    ("llm", "expected"),
    [
        (_LOCAL_LLM, {"unmask_for_local": True}),
        (_REMOTE_LLM, {"remote_llm": True}),
        (_UNPLACEABLE_LLM, {"remote_llm": True}),
        (None, {}),
    ],
    ids=["local", "remote", "unknown-reads-remote", "no-llm"],
)
def test_both_planes_are_told_where_the_turn_goes(llm, expected):
    settings = ChatSettings(context_expansion_enabled=False)
    assert _build_mask_kwargs(llm, settings) == expected
    assert _build_digest_mask_kwargs(llm) == expected
