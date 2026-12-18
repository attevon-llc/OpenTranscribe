"""The real GLiNER-PII model inside the app's analyzer, for the ``--gliner real`` oracle runs.

``dump_patterns.py --gliner real`` builds ``_build_analyzer(use_gliner=True)`` with
``knowledgator/gliner-pii-base-v1.0`` at the pinned revision on the CPU, in FP32, and records
every ``predict_entities`` call (text, labels, the returned spans with their scores) so the Rust
model (``ot_engine_text::gliner``) is checked call by call as well as through the analyzer.

**The label order is fixed.** ``GLiNERRecognizer`` asks the model for its mapping's labels and
then every requested entity the mapping does not name, in the order the analyzer passes them,
which for ``analyze(text, language="en")`` is ``AnalyzerEngine.get_supported_entities``:
``list(set(...))``, string-hash order, different in every process. The prompt and therefore the
scores follow that order, so v0.7.0's own output is not reproducible from run to run. ot-pii
sorts the extra labels (``GlinerRecognizer::labels``); this oracle sorts the supported entities
the same way, which gives the analyzer the identical prompt. Sorting only reorders that list:
the recognizers the analyzer runs and the results it filters by entity are the same.

The model call is memoised on ``(text, labels)``: the oracle analyses every chunk more than once
(the timed app call, the recorded call and the scope proof), and GLiNER's CPU forward is the
whole cost. A memoised call returns the same list the first one did.
"""

from __future__ import annotations

import struct
from pathlib import Path
from typing import Any
from unittest import mock

REPO_ID = 'knowledgator/gliner-pii-base-v1.0'
REVISION = '61726e0ad791dcab3e29339bbec3ad42ded65641'
# ``GlinerConfig::app()`` in engine/crates/ot-pii/src/gliner/mod.rs.
APP_OPTIONS = {(False, 0.30, True)}


def _bits(score: float) -> str:
    return struct.pack('>d', float(score)).hex()


class RecordingGliner:
    """A real ``GLiNER`` behind ``predict_entities`` only: memoised and recorded."""

    def __init__(self, model: Any) -> None:
        """Wrap a loaded GLiNER ``model`` with empty memo and call records."""
        self.model = model
        self.memo: dict[tuple[str, tuple[str, ...]], list[dict[str, Any]]] = {}
        self.calls: list[list[Any]] = []
        self.options: set[tuple[bool, float, bool]] = set()
        self.labels: list[str] | None = None

    def predict_entities(
        self,
        text: str,
        labels: list[str],
        flat_ner: bool = True,
        threshold: float = 0.5,
        multi_label: bool = False,
    ) -> list[dict[str, Any]]:
        """Predict entities like GLiNER, memoising results and recording each call and its options."""
        self.options.add((flat_ner, threshold, multi_label))
        if self.labels is None:
            self.labels = list(labels)
        elif self.labels != list(labels):
            raise SystemExit(f'the prompt changed: {labels} after {self.labels}')
        key = (text, tuple(labels))
        if key not in self.memo:
            got = self.model.predict_entities(
                text, labels, flat_ner=flat_ner, threshold=threshold, multi_label=multi_label
            )
            self.memo[key] = got
            self.calls.append(
                [
                    text,
                    [
                        [p['start'], p['end'], p['label'], p['score'], _bits(p['score'])]
                        for p in got
                    ],
                ]
            )
        return self.memo[key]


def _check_revision() -> Path:
    """The cached snapshot ``from_pretrained`` resolves must be the pinned revision."""
    from huggingface_hub import constants

    repo = Path(constants.HF_HUB_CACHE) / ('models--' + REPO_ID.replace('/', '--'))
    ref = (repo / 'refs' / 'main').read_text().strip()
    if ref != REVISION:
        raise SystemExit(f'{REPO_ID} resolves to {ref}, not the pinned {REVISION}')
    return repo / 'snapshots' / REVISION


def load() -> RecordingGliner:
    """The pinned model on the CPU in FP32, wrapped."""
    import torch
    from gliner import GLiNER

    snapshot = _check_revision()
    model = GLiNER.from_pretrained(str(snapshot), map_location='cpu', local_files_only=True)
    model.eval()
    if next(model.parameters()).dtype != torch.float32:
        raise SystemExit('the oracle must run GLiNER in FP32')
    return RecordingGliner(model)


def sorted_entities() -> Any:
    """Patch ``AnalyzerEngine.get_supported_entities`` to return its entities sorted."""
    from presidio_analyzer import AnalyzerEngine

    original = AnalyzerEngine.get_supported_entities

    def ordered(self: Any, language: str | None = None) -> list[str]:
        return sorted(original(self, language))

    return mock.patch.object(AnalyzerEngine, 'get_supported_entities', ordered)


def analyzer(model: RecordingGliner) -> Any:
    """The app's analyzer with GLiNER on, its recognizer holding ``model``."""
    from presidio_analyzer.predefined_recognizers import GLiNERRecognizer

    from app.services.redaction.detectors import pii_presidio

    def attach(recognizer: Any) -> None:
        recognizer.gliner = model

    with mock.patch.object(GLiNERRecognizer, 'load', attach):
        built = pii_presidio._build_analyzer(use_gliner=True)
    found = [r for r in built.registry.recognizers if isinstance(r, GLiNERRecognizer)]
    if len(found) != 1 or found[0].gliner is not model:
        raise SystemExit('the app did not register GLiNERRecognizer')
    return built
