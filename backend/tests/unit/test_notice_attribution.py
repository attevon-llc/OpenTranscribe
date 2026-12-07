"""NOTICE must actually reach a deployment and stay a true map of what ships (issue #663).

Two ways this file can silently lie:

1. It reaches no deployment. A CC-BY-4.0 / Apache-2.0 attribution file that is not in
   release-manifest.txt and not COPY'd by any Dockerfile is not "distributed" to anyone —
   neither backend Dockerfile can COPY it anyway (their build context is ./backend /
   ./backend, not the repo root, so a root-level NOTICE is outside the Docker build
   context entirely), which makes the manifest entry the ONLY shipping mechanism for a
   self-hosted install.
2. It stops crediting a component the repo actually ships. #663's own audit found the
   original NOTICE credited only pyannote and omitted speakrs (Apache-2.0, the diarization
   engine now vendored inside diar-native), WhisperX, faster-whisper/CTranslate2, and ONNX
   Runtime.

This is a static scan in the same style as scripts/audit-tests.py: a must-fire case (the
guard trips on a mutated tree) and a must-stay-clean case (the real tree passes).
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
NOTICE = REPO_ROOT / "NOTICE"
MANIFEST = REPO_ROOT / "release-manifest.txt"
DOCKERFILE_PROD = REPO_ROOT / "backend" / "Dockerfile.prod"
DOCKERFILE_LITE = REPO_ROOT / "backend" / "Dockerfile.lite"

# Components #663's audit found actually ship / run at inference time. Every one must be
# named (case-insensitively) somewhere in NOTICE, or a real component's attribution has
# quietly dropped off the file again.
REQUIRED_CREDITS = {
    "pyannote": r"pyannote",
    "speakrs (Apache-2.0 diarization engine vendored in diar-native)": r"speakrs",
    "WhisperX": r"whisperx",
    "faster-whisper / CTranslate2": r"faster-whisper|ctranslate2",
    "ONNX Runtime": r"onnx runtime|onnxruntime",
    # BSD-3-Clause, so unlike the four above its copyright notice MUST be reproduced in a
    # binary redistribution -- and both backend images redistribute it twice: as Debian's
    # libopenblas0, and as the explicit /opt/diar-native/lib copy diar-server loads via
    # DT_RPATH (issue #721).
    "OpenBLAS": r"openblas",
    # The native engine image (engine/docker/Dockerfile) loads these from the speakrs model
    # repository at the revision its pinned speakrs crate names (speakrs 0.8.1 MODEL_REVISION).
    "speakrs model repository": r"avencera/speakrs-models",
    "speakrs model revision": r"67f963b6a1d94fcd4678948237b3cc8bd69bf1d8",
    "segmentation-3.0 (MIT)": r"segmentation-3\.0",
    "WeSpeaker ResNet34 (CC-BY-4.0)": r"wespeaker resnet34",
    "community-1 PLDA (CC-BY-4.0)": r"community-1 plda",
    # The Parakeet weights are CC-BY-4.0 (model catalog licence_id): attribution is the condition.
    "NVIDIA Parakeet TDT (CC-BY-4.0)": r"parakeet-tdt-0\.6b",
}


def _manifest_entries() -> list[tuple[str, set[str]]]:
    """Parse release-manifest.txt the same way its own test suite does."""
    entries: list[tuple[str, set[str]]] = []
    for raw in MANIFEST.read_text(encoding="utf-8").splitlines():
        line = raw.rstrip("\n")
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        parts = line.split("\t")
        path = parts[0].strip()
        flags = set()
        if len(parts) > 1 and parts[1].strip():
            flags = {f.strip() for f in parts[1].split(",") if f.strip()}
        entries.append((path, flags))
    return entries


def test_notice_exists_and_is_not_empty():
    """No skipif here, deliberately — this is the test that would have nullified itself.

    It was originally ``@pytest.mark.skipif(not NOTICE.exists(), ...)``, i.e. "skip the
    check that NOTICE exists when NOTICE does not exist". Deleting the file would have
    turned the entire CC-BY-4.0 / Apache-2.0 attribution gate into a green SKIP instead of
    a failure — the issue-#431 shape, in the test written to prevent exactly that.
    ``audit-tests.py``'s ``skipped-test`` detector does not catch conditional skipifs, so
    nothing else would have noticed.

    The other tests in this module keep their guards: they assert things ABOUT the file's
    contents, so they are legitimately inapplicable without it. This one is the existence
    claim itself and must be able to fail.
    """
    assert NOTICE.exists(), (
        f"{NOTICE} is missing. The weights are CC-BY-4.0 derivatives and speakrs is "
        "Apache-2.0; both require attribution, and this file is the only thing carrying it."
    )
    assert NOTICE.read_text(encoding="utf-8").strip(), "NOTICE exists but is empty"


@pytest.mark.skipif(
    not (NOTICE.exists() and MANIFEST.exists()),
    reason="NOTICE or release-manifest.txt not present in this checkout",
)
def test_notice_is_listed_in_release_manifest_and_required():
    """The manifest is the only mechanism that gets a repo-root file to a self-hosted
    install downloaded via setup-opentranscribe.sh / update-full. Neither backend
    Dockerfile can COPY a repo-root file (their build context is ./backend), so this is
    not one mechanism among several -- it is the only one available to those consumers.
    """
    entries = dict(_manifest_entries())
    assert "NOTICE" in entries, (
        "NOTICE is not in release-manifest.txt -- a self-hosted install downloaded via "
        "setup-opentranscribe.sh or `opentranscribe.sh update-full` never receives the "
        "CC-BY-4.0 / Apache-2.0 attribution file at all"
    )
    assert "optional" not in entries["NOTICE"], (
        "NOTICE is marked optional in release-manifest.txt -- an optional 404 degrades "
        "silently (a yellow 'not in this release' line) and the install continues with "
        "no attribution file, which defeats the point of shipping it"
    )


@pytest.mark.skipif(
    not (DOCKERFILE_PROD.exists() and DOCKERFILE_LITE.exists()),
    reason="backend Dockerfiles not present in this checkout",
)
def test_backend_dockerfiles_build_context_cannot_reach_root_notice():
    """Documents WHY the manifest entry above is required, not merely sufficient.

    Both backend Dockerfiles COPY the full build context (`COPY --chown=... . .`), but
    docker-compose.prod.yml scopes that context to ./backend -- a repo-root NOTICE is
    never inside it. If this ever changes (e.g. the compose context widens to the repo
    root), a Dockerfile COPY becomes a second valid shipping mechanism and this test
    should be revisited rather than treated as a permanent constraint.
    """
    prod_text = DOCKERFILE_PROD.read_text(encoding="utf-8")
    lite_text = DOCKERFILE_LITE.read_text(encoding="utf-8")
    for name, text in (("Dockerfile.prod", prod_text), ("Dockerfile.lite", lite_text)):
        assert not re.search(r"COPY[^\n]*\bNOTICE\b", text), (
            f"{name} now COPYs NOTICE directly -- if the build context was widened to "
            "reach the repo root, that's a legitimate second shipping mechanism, but "
            "this test (and the manifest requirement above) needs updating to match, "
            "not silently coexisting with an assumption that is no longer true"
        )


@pytest.mark.skipif(not NOTICE.exists(), reason="NOTICE not present in this checkout")
@pytest.mark.parametrize("component,pattern", sorted(REQUIRED_CREDITS.items()))
def test_notice_credits_every_shipped_component(component: str, pattern: str):
    text = NOTICE.read_text(encoding="utf-8")
    assert re.search(pattern, text, re.IGNORECASE), (
        f"NOTICE no longer credits {component} -- issue #663's audit found the original "
        f"NOTICE credited only pyannote and silently dropped every other component the "
        f"repo actually ships/runs at inference time"
    )
