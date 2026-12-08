"""The detection version stamped on scanned files moved with the detectors (v0.7.0 -> engine).

Files scanned by v0.7.0's in-process detectors carry ``redaction_model_version = "v1"``. The
engine now produces the spans, and two of its detectors (GLiNER PII, toxicity) match v0.7.0 within
a score tolerance rather than bit for bit, so those files must be re-detected: the bulk scan picks
every file whose stamp differs from ``REDACTION_MODEL_VERSION``.
"""

from app.core import redaction_defaults

#: What v0.7.0 stamped on every file it scanned.
V070_STAMP = "v1"


def test_version_is_pinned_and_differs_from_the_v070_stamp() -> None:
    assert redaction_defaults.REDACTION_MODEL_VERSION == "v2"
    assert redaction_defaults.REDACTION_MODEL_VERSION != V070_STAMP
