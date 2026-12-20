"""Leg 2e: each small Whisper model and each Parakeet model transcribes a known clip on the card.

The release legs only ever run ``whisper-large-v3-turbo``. This module asks the engine of the stack
under test for every other model of ``scripts/lib/model_matrix.py`` in turn, on the committed
``fox_speech.wav`` ("the quick brown fox jumps over the lazy dog"), and for each one asserts:

* the model is SERVED (the engine's own ``/healthz`` reason is the failure when it is not: a set
  that is provisioned but fails to start must fail here, never pass);
* the request succeeds (HTTP 200 on the OpenAI facade for Whisper; an ``asr.family`` /
  ``asr.model`` job with rerouting off for Parakeet, because the facade serves Whisper ids only);
* the transcript is the sentence, within the model's documented word error bound
  (``scripts/lib/model_matrix.py`` ``MODELS``);
* ``/healthz`` reports the GPU profile the card is expected to get, every sample of the leases
  fits that profile's ``vram_budget_mb``, and the model held a lease while it served.

A model whose files are not in the host cache is NOT MEASURED: ``scripts/test/model-matrix-smoke.sh``
decides that BEFORE this module runs (exit 4 naming the sets) and hands it only the present models
in ``OT_MODEL_MATRIX_MODELS``. Nothing here skips.

Marker ``model_matrix``: deselected from every gate phase; only leg 2e runs it, through
``scripts/test/model-matrix-smoke.sh``. By hand, against a stack on the card under test:

    OT_ENGINE_URL=http://<engine ip>:8710 OT_ENGINE_INTERNAL_SECRET_FILE=<secret file> \\
    OT_MODEL_MATRIX_EXPECT_PROFILE=rtx3080ti-12g \\
    pytest -o addopts= -m model_matrix tests/integration/test_engine_model_matrix.py -v
"""

from __future__ import annotations

import json
import os
import subprocess
import threading
from pathlib import Path

import pytest
import requests

from tests.fixtures import model_matrix_checks as checks

pytestmark = [pytest.mark.integration, pytest.mark.model_matrix]

_REPO = Path(__file__).resolve().parents[3]
_FOX = Path(__file__).resolve().parents[1] / "fixtures" / "media" / "fox_speech.wav"
#: A first request loads the model from disk onto the card.
_REQUEST_TIMEOUT_S = 600
_SAMPLE_EVERY_S = 0.1


matrix = checks.matrix
MODELS = checks.models_from_env(os.environ.get("OT_MODEL_MATRIX_MODELS"))


@pytest.fixture(scope="module")
def engine() -> tuple[str, dict[str, str]]:
    """The engine's HTTP base URL and the bearer header its routes need."""
    from app.engine_client.client import engine_registered
    from app.engine_client.http_auth import engine_auth_headers
    from app.engine_client.location import engine_base_url

    assert engine_registered(), "no engine is registered (OT_ENGINE_INTERNAL_SECRET_FILE)"
    headers = engine_auth_headers()
    assert headers, "the engine secret file is empty"
    return engine_base_url(), headers


@pytest.fixture(scope="module")
def budget_mb() -> int:
    """``vram_budget_mb`` of the profile this card is expected to get, from the profile file."""
    profile = os.environ.get("OT_MODEL_MATRIX_EXPECT_PROFILE", "")
    assert profile, (
        "OT_MODEL_MATRIX_EXPECT_PROFILE is not set: run this through model-matrix-smoke.sh"
    )
    return int(matrix.profile_budget_mb(profile, _REPO))


def _healthz(base: str) -> dict:
    reply = requests.get(f"{base}/healthz", timeout=10)
    assert reply.status_code == 200, f"/healthz answered {reply.status_code}: {reply.text[:300]}"
    body: dict = reply.json()
    return body


class _Sampler:
    """Polls ``/healthz`` while a request runs, so a lease held only during the job is seen."""

    def __init__(self, base: str) -> None:
        self.base = base
        self.samples: list[dict] = []
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)

    def _run(self) -> None:
        while not self._stop.wait(_SAMPLE_EVERY_S):
            try:
                self.samples.append(_healthz(self.base))
            except (AssertionError, requests.RequestException):
                continue

    def __enter__(self) -> _Sampler:
        self._thread.start()
        return self

    def __exit__(self, *_exc: object) -> None:
        self._stop.set()
        self._thread.join(timeout=15)


def _facade_text(base: str, headers: dict[str, str], model: str) -> str:
    with _FOX.open("rb") as audio:
        reply = requests.post(
            f"{base}/v1/audio/transcriptions",
            headers=headers,
            data={"model": model, "language": "en", "response_format": "json"},
            files={"file": ("fox_speech.wav", audio, "audio/wav")},
            timeout=_REQUEST_TIMEOUT_S,
        )
    assert reply.status_code == 200, f"{model}: HTTP {reply.status_code}: {reply.text[:500]}"
    return str(reply.json()["text"])


def _backend_container() -> str:
    from tests.fixtures.compose_project import compose_service_container

    container = compose_service_container("backend")
    assert container is not None, "no running backend container in the project under test"
    return container


def _job_text(model: str) -> str:
    """A Parakeet job through the app's own client, inside the backend container (the engine's scratch volume)."""
    container = _backend_container()
    staged = subprocess.run(
        ["docker", "exec", container, "mktemp", "--suffix=.wav"],
        check=True,
        capture_output=True,
        text=True,
        timeout=60,
    ).stdout.strip()
    subprocess.run(
        ["docker", "cp", str(_FOX), f"{container}:{staged}"],
        check=True,
        capture_output=True,
        timeout=60,
    )
    done = subprocess.run(
        [
            "docker",
            "exec",
            container,
            "python",
            "-m",
            "app.scripts.engine_model_probe",
            "--audio",
            staged,
            "--family",
            "parakeet",
            "--model",
            model,
        ],
        capture_output=True,
        text=True,
        timeout=_REQUEST_TIMEOUT_S,
        check=False,
    )
    lines = done.stdout.strip().splitlines()
    assert lines, (
        f"{model}: the probe printed nothing (exit {done.returncode}): {done.stderr[-500:]}"
    )
    answer = json.loads(lines[-1])
    assert done.returncode == 0 and "error" not in answer, (
        f"{model}: the engine failed the job: {answer}"
    )
    assert answer["asr_model"].startswith(model), f"{model}: the engine ran {answer['asr_model']}"
    return str(answer["text"])


@pytest.mark.parametrize("model", MODELS, ids=[m.id for m in MODELS])
def test_model_transcribes_the_clip_within_its_bound_and_the_card_budget(
    model, engine, budget_mb: int, record_property
) -> None:
    base, headers = engine
    before = _healthz(base)
    reason = checks.not_served_reason(before, model)
    assert reason is None, f"{model.id} is provisioned but the engine does not serve it: {reason}"
    assert before["profile"] == os.environ["OT_MODEL_MATRIX_EXPECT_PROFILE"], (
        f"the engine runs profile {before['profile']!r}, this card should get "
        f"{os.environ['OT_MODEL_MATRIX_EXPECT_PROFILE']!r}"
    )

    with _Sampler(base) as sampler:
        text = (
            _facade_text(base, headers, model.id)
            if model.route == matrix.FACADE
            else _job_text(model.id)
        )
    after = _healthz(base)

    error_rate = matrix.wer(text)
    record_property("wer", error_rate)
    record_property("transcript", text)
    print(f"{model.id}: WER {error_rate:.3f} (bound {model.max_wer}) text={text!r}")
    assert matrix.normalise(text), f"{model.id} returned no words: {text!r}"
    assert error_rate <= model.max_wer, (
        f"{model.id}: WER {error_rate:.3f} over its bound {model.max_wer}; heard {text!r}, "
        f"expected {matrix.EXPECTED_TEXT!r}"
    )

    assert after["profile"] == before["profile"], "the engine changed profile during the job"
    problems = checks.lease_problems([*sampler.samples, after], model, budget_mb)
    assert problems == [], f"{model.id}: {problems}"
