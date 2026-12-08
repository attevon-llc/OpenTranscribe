"""``app.scripts.engine_role_probe``: every served engine role is called the way the app calls it.

An engine once answered "ready" while ``/v1/embeddings`` returned 503 for every call and the
toxicity models were not served at all. These tests drive the probe against a fake engine (gRPC
client surface plus a real HTTP listener for embeddings) and pin that each broken role names
itself with the engine's own text, that a role missing from the advertised features fails when
the app is configured to use it, and that a probe that called nothing never passes.
"""

from __future__ import annotations

import json
import threading
import time
import uuid
from pathlib import Path

import pytest
from tokenizers import Tokenizer
from tokenizers import models
from tokenizers import pre_tokenizers

from app.core import chat_defaults
from app.core import redaction_defaults
from app.engine_client import errors
from app.engine_client._gen import engine_pb2 as pb
from app.scripts import engine_role_calls
from app.scripts import engine_role_probe as probe
from app.services.embeddings import factory
from app.services.embeddings import remote_adapter
from tests.fixtures.fake_embedding_http import FakeEmbeddingServer
from tests.fixtures.fake_embedding_http import serve_embeddings
from tests.fixtures.fake_text_engine import FakeStream
from tests.fixtures.fake_text_engine import install_fake_text_engine

pytestmark = pytest.mark.unit

CATALOG = "huggingface/sentence-transformers/all-MiniLM-L6-v2"
AUDIO = Path(__file__).resolve().parents[1] / "fixtures" / "media" / "fox_speech.wav"
WAVE_8_REFUSAL = "unavailable: loading embed-minilm-l6: out of device memory while loading"
ALL = probe.ProbeConfig(embeddings=True, rerank=True, redaction=True, gliner=True)


def _tokenizer() -> Tokenizer:
    tok = Tokenizer(models.WordLevel({"[UNK]": 0}, unk_token="[UNK]"))
    tok.pre_tokenizer = pre_tokenizers.Whitespace()
    return tok


@pytest.fixture
def stack(monkeypatch, tmp_path):
    """A fake engine whose gRPC surface and HTTP embeddings listener the app code reaches."""
    engine = install_fake_text_engine(monkeypatch)
    engine.models |= {
        redaction_defaults.REDACTION_PII_GLINER_MODEL,
        chat_defaults.CHAT_RERANKER_MODEL,
    }
    monkeypatch.setattr(engine_role_calls, "get_client", lambda: engine)
    monkeypatch.setattr(probe, "get_client", lambda: engine)
    monkeypatch.setenv("ENGINE_SHARED_VOLUME_PATH", str(tmp_path))
    monkeypatch.setattr(factory, "active_catalog_model", lambda: CATALOG)
    monkeypatch.setattr(remote_adapter, "load_tokenizer", lambda *_: _tokenizer())
    spec = factory.spec_for(CATALOG, "remote")
    http = FakeEmbeddingServer(spec.model, spec.dimension)
    with serve_embeddings(http):
        monkeypatch.setenv("OT_ENGINE_URL", http.url)
        monkeypatch.setattr(remote_adapter.settings, "SEARCH_EMBEDDING_REMOTE_URLS", "")
        monkeypatch.setattr(remote_adapter.settings, "SEARCH_EMBEDDING_REMOTE_API_KEY", "")
        yield engine, http


def _by_role(results: list[probe.RoleResult]) -> dict[str, probe.RoleResult]:
    return {r.role: r for r in results}


def test_every_role_answering_passes_and_each_is_reported(stack):
    results = probe.run_probe(ALL, audio=AUDIO)

    assert probe.passed(results)
    assert set(_by_role(results)) == {
        "embeddings",
        "rerank",
        "toxicity",
        "pii",
        "pii_ner",
        "transcribe_diarize",
    }
    assert all(r.status == "ok" and r.latency_s >= 0 for r in results)


def test_embeddings_use_the_model_id_the_app_resolves_not_a_hard_coded_one(stack):
    _, http = stack

    probe.run_probe(ALL, audio=AUDIO)

    assert http.requested_models == [factory.spec_for(CATALOG, "remote").model]


def test_a_503_on_embeddings_fails_with_the_engines_own_message(stack):
    _, http = stack
    http.refusal = (503, WAVE_8_REFUSAL)

    results = probe.run_probe(ALL, audio=AUDIO)
    embeddings = _by_role(results)["embeddings"]

    assert not probe.passed(results)
    assert embeddings.status == "failed"
    assert embeddings.code == "http_503"
    assert WAVE_8_REFUSAL in embeddings.error
    assert [r.role for r in results if r.status == "failed"] == ["embeddings"]


def test_a_typed_engine_refusal_names_its_role_and_grpc_status(stack):
    engine, _ = stack
    engine.failures["rerank"] = errors.EngineUnavailableError(
        "loading cross-encoder: out of device memory", status="UNAVAILABLE"
    )

    results = probe.run_probe(ALL, audio=AUDIO)
    rerank = _by_role(results)["rerank"]

    assert (rerank.status, rerank.code) == ("failed", "UNAVAILABLE")
    assert "out of device memory" in rerank.error
    assert not probe.passed(results)


def test_the_probe_job_carries_bare_uuids_the_engine_accepts(stack):
    """The engine parses job_id and file_ref as UUIDs (grpc/convert.rs `job_spec`)."""
    engine, _ = stack

    probe.run_probe(ALL, audio=AUDIO)

    request, _timeout = engine.job_requests[0]
    assert str(uuid.UUID(request.job_id)) == request.job_id
    assert str(uuid.UUID(request.file_ref)) == request.file_ref


def test_a_job_that_recognised_nothing_fails_the_transcribe_role(stack, monkeypatch):
    engine, _ = stack
    empty = pb.JobResult(audio_duration_s=3.0, language="en")
    monkeypatch.setattr(engine, "submit", lambda *_a, **_k: FakeStream([pb.JobEvent(result=empty)]))

    results = probe.run_probe(ALL, audio=AUDIO)

    assert _by_role(results)["transcribe_diarize"].status == "failed"
    assert "0 segments" in _by_role(results)["transcribe_diarize"].error


def test_a_failed_job_fails_the_transcribe_role(stack):
    engine, _ = stack
    engine.failures["submit"] = errors.EngineInternalError("decoder crashed", status="INTERNAL")

    results = probe.run_probe(ALL, audio=AUDIO)

    assert _by_role(results)["transcribe_diarize"].error == "decoder crashed"
    assert not probe.passed(results)


def test_a_role_missing_from_the_features_fails_when_the_app_uses_it(stack):
    engine, _ = stack
    engine.features.discard("text.classify")

    results = probe.run_probe(ALL, audio=AUDIO)
    toxicity = _by_role(results)["toxicity"]

    assert toxicity.status == "not_served" and toxicity.required
    assert "text.classify" in toxicity.error
    assert not probe.passed(results)
    assert engine.classify_requests == [], "an unadvertised role is not called"


def test_a_role_missing_but_not_configured_is_reported_without_failing(stack):
    engine, _ = stack
    engine.features.discard("text.classify")
    config = probe.ProbeConfig(embeddings=True, rerank=True, redaction=False, gliner=False)

    results = probe.run_probe(config, audio=AUDIO)

    assert _by_role(results)["toxicity"].status == "not_served"
    assert not _by_role(results)["toxicity"].required
    assert probe.passed(results)


def test_an_unreachable_engine_fails_instead_of_calling_nothing(stack):
    engine, _ = stack
    engine.unreachable = True

    results = probe.run_probe(ALL, audio=AUDIO)

    assert not probe.passed(results)
    assert results[0].role == "capacity" and results[0].status == "failed"


def test_a_probe_with_no_audio_fixture_cannot_pass(stack):
    results = probe.run_probe(ALL, audio=None)

    assert _by_role(results)["transcribe_diarize"].status == "failed"
    assert not probe.passed(results)


def test_a_probe_that_called_no_role_never_passes():
    assert not probe.passed([])
    skipped = probe.RoleResult("embeddings", "skipped", required=False)
    assert not probe.passed([skipped])


def test_a_hung_role_is_cut_at_its_budget(stack, monkeypatch):
    release = threading.Event()

    def hang() -> str:
        release.wait(30)
        return "unreachable"

    monkeypatch.setattr(engine_role_calls, "call_rerank", hang)
    monkeypatch.setattr(probe, "ROLE_BUDGET_S", 0.3)
    started = time.monotonic()

    results = probe.run_probe(ALL, audio=AUDIO)

    release.set()
    assert time.monotonic() - started < 10
    assert _by_role(results)["rerank"].code == "timeout"
    assert not probe.passed(results)


def test_strict_mode_requires_every_role_the_engine_serves_for_the_app():
    config = probe.ProbeConfig.from_flags(
        strict=True, embeddings=False, rerank=False, redaction=False, gliner=False
    )

    assert (config.embeddings, config.rerank, config.redaction) == (True, True, True)
    assert not config.gliner, "the span model is only required when the app uses it"


def test_the_calls_use_the_models_the_app_names(stack):
    engine, _ = stack

    probe.run_probe(ALL, audio=AUDIO)

    assert engine.rerank_requests[0][0].model_id == chat_defaults.CHAT_RERANKER_MODEL
    assert engine.classify_requests[0][0].model_id == redaction_defaults.REDACTION_TOXICITY_MODEL_EN
    ner_ids = {r.ner_model_id for r, _ in engine.pii_requests}
    assert ner_ids == {"", redaction_defaults.REDACTION_PII_GLINER_MODEL}
    job = engine.job_requests[0][0]
    assert job.source.scratch_path.endswith(".wav")


def test_the_cli_prints_json_and_exits_1_on_a_broken_role(stack, monkeypatch, capsys):
    _, http = stack
    http.refusal = (503, WAVE_8_REFUSAL)
    monkeypatch.setattr(probe, "resolve_config", lambda **_: ALL)

    code = probe.main(["--json", "--strict", "--audio", str(AUDIO)])
    report = json.loads(capsys.readouterr().out)

    assert code == 1
    assert report["passed"] is False
    failed = [r for r in report["roles"] if r["status"] == "failed"]
    assert [r["role"] for r in failed] == ["embeddings"]
    assert WAVE_8_REFUSAL in failed[0]["error"]
    assert {"role", "status", "code", "error", "latency_s"} <= set(failed[0])
