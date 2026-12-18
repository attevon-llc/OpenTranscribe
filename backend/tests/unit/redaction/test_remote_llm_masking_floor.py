"""The remote-LLM PII floor on the batch egress path (v0.10.0 decision D1, option b).

Before D1, masking needed the owner's own ``enabled and redact_before_llm``. Redaction is
OFF by default, so a default user who configured OpenAI, Gemini or any other hosted
provider had every summary, speaker-ID and topic prompt sent with the transcript's PII in
clear. The floor (``redaction.mask_pii_for_remote_llm``, coded default ON) masks PII for a
REMOTE provider whatever the owner chose; a LOCAL model is untouched.

These tests drive the real gate (``resolve_llm_masking``) and the real transcript builder,
and assert on the text a provider would receive.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from typing import cast
from unittest.mock import MagicMock
from unittest.mock import patch

import pytest

from app.core import redaction_defaults
from app.core.enums import LLMTask
from app.core.redaction_config import EffectiveRedactionConfig
from app.models.media import MediaFile
from app.models.prompt import UserSetting
from app.models.user_llm_settings import UserLLMSettings
from app.services.llm import llm_task_queries
from app.services.redaction import config as cfgmod
from app.services.redaction import llm_guard
from app.services.redaction.egress_policy import for_remote_llm
from app.services.redaction.llm_guard import RedactionNotReadyError
from app.services.redaction.llm_guard import ensure_prepared_for
from app.services.redaction.llm_guard import planned_llm_egress
from app.services.redaction.llm_guard import resolve_llm_masking
from app.services.transcripts.transcript_builders import build_full_transcript
from tests.fixtures.tag_world import make_user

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


def _redaction_off(*, floor: bool = True) -> EffectiveRedactionConfig:
    """What ``resolve_effective_config`` returns for a user who never enabled redaction."""
    return EffectiveRedactionConfig(
        enabled=False,
        detectors=set(),
        enabled_categories=set(),
        pii_entities=set(redaction_defaults.DEFAULT_REDACTION_PII_ENTITIES),
        redact_before_llm=True,
        mask_pii_for_remote_llm=floor,
    )


def _file(status: str | None, coverage: list[str] | None = None) -> MediaFile:
    """A duck-typed ``MediaFile``: only the columns the gate reads."""
    return cast(
        MediaFile,
        SimpleNamespace(
            id=5,
            user_id=7,
            organization_id=None,
            redaction_status=status,
            redaction_coverage=coverage,
            language="en",
        ),
    )


def _resolve(policy: EffectiveRedactionConfig, media: MediaFile, egress: Any):
    with patch.object(llm_guard, "resolve_effective_config", return_value=policy):
        return resolve_llm_masking(MagicMock(), media, egress=egress)


_SCANNED = _file(redaction_defaults.REDACTION_STATUS_DONE, ["profanity", "pii", "toxicity"])


# --------------------------------------------------------------------------- the gate


def test_a_remote_provider_gets_the_pii_masked_with_redaction_off():
    cfg = _resolve(_redaction_off(), _SCANNED, "remote")

    prompt = build_full_transcript([_segment()], cfg)
    assert SSN not in prompt
    assert "[SSN]" in prompt


def test_a_local_provider_is_unchanged_with_redaction_off():
    """The control: same file, same policy, a local model. Nothing leaves the machine."""
    cfg = _resolve(_redaction_off(), _SCANNED, "local")

    assert cfg is None
    assert SSN in build_full_transcript([_segment()], cfg)


def test_no_provider_at_all_is_unchanged():
    assert _resolve(_redaction_off(), _SCANNED, "none") is None


def test_an_unknown_egress_value_reads_remote():
    cfg = _resolve(_redaction_off(), _SCANNED, "somewhere-else")

    assert SSN not in build_full_transcript([_segment()], cfg)


def test_an_unscanned_file_defers_for_a_remote_provider_and_asks_for_a_scan():
    """Redaction off means the pipeline never scanned the file. The floor must wait for
    spans rather than send: ``never_started`` makes ``defer_for_redaction`` dispatch it."""
    with pytest.raises(RedactionNotReadyError) as refused:
        _resolve(_redaction_off(), _file(None), "remote")

    assert refused.value.retryable is True
    assert refused.value.never_started is True
    assert refused.value.file_id == 5


def test_a_scan_that_never_ran_pii_is_refused_for_a_remote_provider():
    with pytest.raises(RedactionNotReadyError) as refused:
        _resolve(
            _redaction_off(),
            _file(redaction_defaults.REDACTION_STATUS_DONE, ["profanity", "toxicity"]),
            "remote",
        )

    assert refused.value.retryable is False


def test_the_admin_can_switch_the_floor_off():
    assert _resolve(_redaction_off(floor=False), _file(None), "remote") is None


# --------------------------------------------------------------------------- the floor itself


def test_the_floor_only_adds_to_what_the_policy_already_masks():
    policy = EffectiveRedactionConfig(
        enabled=True,
        detectors={"profanity"},
        enabled_categories={"profanity", "custom"},
        pii_entities={"EMAIL_ADDRESS"},
        custom_words=["project-x"],
        redact_before_llm=False,
    )

    floored = for_remote_llm(policy)

    assert floored.enabled is True
    assert floored.redact_before_llm is True
    assert floored.enabled_categories == {"profanity", "custom", "pii"}
    assert floored.detectors == {"profanity", "pii"}
    assert floored.pii_entities >= set(redaction_defaults.DEFAULT_REDACTION_PII_ENTITIES)
    assert "EMAIL_ADDRESS" in floored.pii_entities
    assert floored.custom_words == ["project-x"]
    assert policy.enabled_categories == {"profanity", "custom"}, "never mutates the caller's"


def test_the_floor_switched_off_returns_the_policy_itself():
    policy = _redaction_off(floor=False)
    assert for_remote_llm(policy) is policy


def test_the_admin_setting_is_read_with_a_default_of_on():
    with patch(
        "app.services.system.system_settings_service.get_settings_map", return_value={}
    ) as settings:
        assert cfgmod._load_admin_policy(MagicMock())["mask_pii_for_remote_llm"] is True
        settings.return_value = {"redaction.mask_pii_for_remote_llm": "false"}
        assert cfgmod._load_admin_policy(MagicMock())["mask_pii_for_remote_llm"] is False


def test_a_fail_closed_stand_in_and_a_union_keep_the_floor():
    assert cfgmod.most_restrictive_config().mask_pii_for_remote_llm is True
    off = _redaction_off(floor=False)
    on = _redaction_off(floor=True)
    assert cfgmod.union_effective_config(off, on).mask_pii_for_remote_llm is True


# --------------------------------------------------------------------------- planning


@pytest.mark.parametrize(
    ("described", "expected"),
    [
        (None, "none"),
        (("openai", "gpt-4.1", None), "remote"),
        (("anthropic", "claude", "https://api.anthropic.com"), "remote"),
        (("vllm", "gemma", "http://127.0.0.1:8012/v1"), "local"),
        (("custom", "mock", "http://10.0.0.5/v1"), "local"),
        (("custom", "mock", None), "remote"),
    ],
)
def test_planned_egress_follows_the_users_connection(described, expected):
    db = MagicMock()
    with patch(
        "app.services.llm.llm_service.LLMService.describe_for_user", return_value=described
    ) as describe:
        assert planned_llm_egress(db, 7, task=LLMTask.SUMMARY) == expected
    describe.assert_called_once_with(db, 7, task=LLMTask.SUMMARY)


def test_a_remote_task_assignment_over_a_local_default_is_masked(db_session):
    """The floor follows the connection the TASK uses, not the user's default (plan 6.2, 7.1).

    The default is a local model and the summary is assigned to a hosted one. Planning by the
    default would call the summary's egress local and send the SSN in clear.
    """
    user = make_user(db_session, "egress-task")
    local = _connection(db_session, user, provider="ollama", base_url="http://127.0.0.1:11434/v1")
    remote = _connection(db_session, user, provider="openai", base_url=None)
    db_session.add(
        UserSetting(
            user_id=user.id, setting_key="active_llm_config_id", setting_value=str(local.id)
        )
    )
    llm_task_queries.set_assignment(db_session, user.id, LLMTask.SUMMARY, remote.id)
    db_session.commit()

    summary_egress = planned_llm_egress(db_session, user.id, task=LLMTask.SUMMARY)
    chat_egress = planned_llm_egress(db_session, user.id, task=LLMTask.CHAT)

    assert (summary_egress, chat_egress) == ("remote", "local")
    prompt = build_full_transcript(
        [_segment()], _resolve(_redaction_off(), _SCANNED, summary_egress)
    )
    assert SSN not in prompt
    control = build_full_transcript([_segment()], _resolve(_redaction_off(), _SCANNED, chat_egress))
    assert SSN in control, "control: the task on the local default is sent as-is"


def _connection(db, owner, *, provider: str, base_url: str | None) -> UserLLMSettings:
    row = UserLLMSettings(
        user_id=owner.id,
        name=f"{provider}-{owner.id}",
        provider=provider,
        model_name="model",
        base_url=base_url,
        max_tokens=8192,
        temperature="0.3",
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


# --------------------------------------------------------------------------- the send guard

_REMOTE = SimpleNamespace(provider="openai", base_url=None)
_LOCAL = SimpleNamespace(provider="custom", base_url="http://127.0.0.1:5199/v1")


@pytest.mark.parametrize("prepared", ["local", "none", None, "unexpected"])
def test_text_prepared_for_local_never_goes_to_a_remote_provider(prepared):
    with pytest.raises(RedactionNotReadyError) as refused:
        ensure_prepared_for(prepared, _REMOTE, file_id=5)

    assert refused.value.retryable is True
    assert refused.value.file_id == 5


def _refuses(prepared: object, config: object) -> bool:
    try:
        ensure_prepared_for(prepared, config, file_id=5)
    except RedactionNotReadyError:
        return True
    return False


@pytest.mark.parametrize("prepared", ["local", "none", "remote", None])
def test_a_local_provider_accepts_whatever_was_prepared(prepared):
    assert _refuses(prepared, _LOCAL) is False


def test_text_prepared_for_remote_may_go_to_a_remote_provider():
    assert _refuses("remote", _REMOTE) is False


# --------------------------------------------------------------------------- phase 2 sites


def _remote_service() -> MagicMock:
    service = MagicMock()
    service.config = _REMOTE
    return service


def test_summarization_refuses_to_send_local_prepared_text_to_a_remote_provider():
    from app.tasks.summaries import summarization

    service = _remote_service()
    inputs = {
        "file_id": 5,
        "user_id": 7,
        "full_transcript": TEXT,
        "speaker_stats": {},
        "output_language": "en",
        "organization_context": "",
        "llm_egress": "local",
    }
    with patch.object(summarization.LLMService, "create_from_user_settings", return_value=service):
        with pytest.raises(RedactionNotReadyError):
            summarization._generate_llm_summary(inputs)

    service.generate_summary.assert_not_called()
    service.close.assert_called_once()


def test_speaker_identification_refuses_to_send_local_prepared_text_to_a_remote_provider():
    from app.tasks.speakers import speaker_identification_task as sit

    service = _remote_service()
    with (
        patch.object(sit, "_create_llm_service", return_value=service),
        patch.object(sit, "_run_llm_identification") as run,
    ):
        with pytest.raises(RedactionNotReadyError):
            sit._generate_predictions(5, 7, TEXT, [], [], llm_egress="local")

    run.assert_not_called()
    service.close.assert_called_once()


def test_topic_extraction_refuses_to_send_local_prepared_text_to_a_remote_provider():
    from app.services.summaries import topic_extraction_service as tes

    service = _remote_service()
    inputs = {"user_id": 7, "transcript": TEXT, "duration": 1.0, "output_language": "en"}
    extraction = tes.TopicExtractionService()
    with (
        patch.object(extraction, "_load_extraction_inputs", return_value=inputs),
        patch.object(tes.LLMService, "create_from_settings", return_value=service),
        patch.object(extraction, "_call_llm_for_extraction") as call,
    ):
        with pytest.raises(RedactionNotReadyError):
            extraction.extract_topics(5, llm_egress="local")

    call.assert_not_called()
    service.close.assert_called_once()
