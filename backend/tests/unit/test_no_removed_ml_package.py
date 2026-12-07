"""The Python ML runtimes the engine replaced stay out of the backend (plan RF-X, [COV] LR-K).

Owner decision for v0.8.0: ``ot-engine`` is the only model runtime; Python keeps orchestration
(API, Celery, database, search). Two checks hold that line:

1. No module under ``backend/app`` imports a removed package, at any depth: a function-level
   ``import torch`` is the same dependency as a module-level one, it only fails later. String
   imports (``importlib.import_module("torch")``, ``__import__``) count too.
2. No runtime requirements file pins a removed distribution, so no image installs one.

``REMOVED_MODULES`` / ``REMOVED_DISTRIBUTIONS`` are the plan's section 8 rows. No Python ML or media
package stays for comparison or reference: comparisons use the pinned v0.7.0 image. A package may stay
only while it still runs live code, and then it is listed in ``PENDING_LANE`` with the lane that
deletes it. A lane that merges removes the package, its pins and its entry here
(``test_a_pending_lane_exemption_is_still_needed`` fails on a stale entry).
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[2]
APP = BACKEND / "app"

#: Top-level import names that no backend module may import.
REMOVED_MODULES = frozenset(
    {
        "torch",
        "torchaudio",
        "torchcodec",
        "torchvision",
        "torch_audiomentations",
        "torch_pitch_shift",
        "lightning",
        "pytorch_lightning",
        "pyannote",
        "whisperx",
        "speechbrain",
        "asteroid_filterbanks",
        "onnx",
        "onnxscript",
        "onnxslim",
        "onnxconverter_common",
        "onnx_ir",
        "sentence_transformers",
        "transformers",
        "sentencepiece",
        "presidio_analyzer",
        "presidio_anonymizer",
        "spacy",
        "thinc",
        "gliner",
        "nvidia",
        "cuda",
        "faster_whisper",
        "ctranslate2",
        "av",
        "onnxruntime",
        "ffmpeg",
        "nltk",
    }
)

#: Normalised distribution names no runtime requirements file may pin.
REMOVED_DISTRIBUTIONS = frozenset(
    {
        "torch",
        "torchaudio",
        "torchcodec",
        "torchvision",
        "pyannote-audio",
        "pyannote-core",
        "pyannote-database",
        "pyannote-metrics",
        "pyannote-pipeline",
        "whisperx",
        "speechbrain",
        "onnx",
        "onnxscript",
        "onnxslim",
        "onnxconverter-common",
        "onnx-ir",
        "onnxruntime-gpu",
        "sentence-transformers",
        "transformers",
        "sentencepiece",
        "presidio-analyzer",
        "presidio-anonymizer",
        "spacy",
        "gliner",
        "cuda-bindings",
        "cuda-pathfinder",
        "networkx",
        "sympy",
        "faster-whisper",
        "ctranslate2",
        "av",
        "onnxruntime",
        "ffmpeg-python",
        "nltk",
    }
)

#: Packages that still run live code until the owning lane merges. Keyed by import name AND by
#: normalised distribution name; the value names the lane and the rule. Never "for comparison".
#: Dated 2026-12-06 (RF-X).
PENDING_LANE: dict[str, str] = {
    "faster_whisper": "CPU-W: CPU Whisper runs in the engine; remove on merge",
    "ctranslate2": "CPU-W: remove on merge",
    "av": "CPU-W: remove on merge",
    "onnxruntime": "CPU-W: faster-whisper's Silero VAD; remove on merge",
    "faster-whisper": "CPU-W: remove on merge",
    "ffmpeg": "L1D-M: ffmpeg-python goes with the engine's thumbnail and rendition calls; remove on merge",
    "ffmpeg-python": "L1D-M: remove on merge",
    "nltk": "NLTK-R: the Rust port replaces NLTK; remove on merge",
}

#: The files an image installs from (Dockerfile.prod, Dockerfile.lite, the CI test job).
RUNTIME_REQUIREMENTS = (
    "requirements.txt",
    "requirements-lite.txt",
    "requirements-nodeps.txt",
    "requirements-ci.txt",
)

_IMPORT_CALLS = frozenset({"import_module", "__import__"})
_REQ_NAME = re.compile(r"^\s*([A-Za-z0-9][A-Za-z0-9._-]*)")


def _root(dotted: str) -> str:
    return dotted.split(".", 1)[0]


def removed_imports(source: str) -> list[tuple[int, str]]:
    """``(line, module)`` for every import of a removed package anywhere in ``source``."""
    hits: list[tuple[int, str]] = []
    for node in ast.walk(ast.parse(source)):
        if not isinstance(node, ast.Import | ast.ImportFrom | ast.Call):
            continue
        names: list[str] = []
        if isinstance(node, ast.Import):
            names = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            names = [node.module]
        elif isinstance(node, ast.Call):
            func = node.func
            called = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", None)
            first = node.args[0] if node.args else None
            if (
                called in _IMPORT_CALLS
                and isinstance(first, ast.Constant)
                and isinstance(first.value, str)
            ):
                names = [first.value]
        hits.extend(
            (node.lineno, name)
            for name in names
            if _root(name) in REMOVED_MODULES and _root(name) not in PENDING_LANE
        )
    return hits


def removed_pins(text: str) -> list[str]:
    """Normalised names of removed distributions a requirements file pins."""
    found: list[str] = []
    for line in text.splitlines():
        code = line.split("#", 1)[0]
        if not code.strip() or code.lstrip().startswith("-"):
            continue
        match = _REQ_NAME.match(code)
        if match:
            name = re.sub(r"[-_.]+", "-", match.group(1)).lower()
            if (name in REMOVED_DISTRIBUTIONS and name not in PENDING_LANE) or name.startswith(
                "nvidia-"
            ):
                found.append(name)
    return found


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("import torch\n", [(1, "torch")]),
        ("def f():\n    import torch.nn as nn\n", [(2, "torch.nn")]),
        ("from pyannote.audio import Model\n", [(1, "pyannote.audio")]),
        ("import importlib\nimportlib.import_module('transformers')\n", [(2, "transformers")]),
        ("__import__('onnx')\n", [(1, "onnx")]),
        ("from . import torch\n", []),
        ("import torchmetrics_like\nimport numpy\n", []),
        ("from app.torch import x\n", []),
    ],
)
def test_detector_fires_and_stays_clean(source: str, expected: list[tuple[int, str]]) -> None:
    assert removed_imports(source) == expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("torch==2.11.0\n", ["torch"]),
        ("pyannote.audio @ git+https://x/y.git@abc\n", ["pyannote-audio"]),
        ("nvidia-cudnn-cu12==9.1  # via torch\n", ["nvidia-cudnn-cu12"]),
        ("onnxruntime-gpu==1.32.0; sys_platform == 'linux'\n", ["onnxruntime-gpu"]),
        ("# torch==2.11.0\n--extra-index-url https://x\nnumpy==2.4.6\n", []),
        ("onnxruntime==1.32.0\ntokenizers==0.22.2\n", []),
    ],
)
def test_pin_detector_fires_and_stays_clean(text: str, expected: list[str]) -> None:
    assert removed_pins(text) == expected


def test_backend_app_imports_no_removed_ml_package() -> None:
    files = sorted(APP.rglob("*.py"))
    assert files, "scanned no files"
    offenders = {
        str(path.relative_to(BACKEND)): hits
        for path in files
        if (hits := removed_imports(path.read_text(encoding="utf-8")))
    }
    assert not offenders, f"backend/app imports a package the engine replaced: {offenders}"


@pytest.mark.parametrize("name", RUNTIME_REQUIREMENTS)
def test_runtime_requirements_pin_no_removed_distribution(name: str) -> None:
    pins = removed_pins((BACKEND / name).read_text(encoding="utf-8"))
    assert not pins, f"{name} pins a distribution the engine replaced: {pins}"


def _all_app_imports() -> set[str]:
    roots: set[str] = set()
    for path in APP.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Import):
                roots.update(_root(a.name) for a in node.names)
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                roots.add(_root(node.module))
    return roots


def test_a_pending_lane_exemption_is_still_needed() -> None:
    """An exemption outlives its lane only by mistake: the lane deletes the package and the entry."""
    imported = _all_app_imports()
    pinned = {
        re.sub(r"[-_.]+", "-", m.group(1)).lower()
        for name in RUNTIME_REQUIREMENTS
        for line in (BACKEND / name).read_text(encoding="utf-8").splitlines()
        if (m := _REQ_NAME.match(line.split("#", 1)[0])) and not line.lstrip().startswith("-")
    }
    stale = sorted(key for key in PENDING_LANE if key not in imported and key not in pinned)
    assert not stale, f"these exemptions no longer match any import or pin; delete them: {stale}"


def test_every_pending_lane_exemption_names_its_lane_and_removal() -> None:
    for key, reason in PENDING_LANE.items():
        assert key in REMOVED_MODULES or key in REMOVED_DISTRIBUTIONS, key
        assert reason.split(":", 1)[0] in {"CPU-W", "L1D-M", "NLTK-R"}, (key, reason)
        assert "remove on merge" in reason, (key, reason)
