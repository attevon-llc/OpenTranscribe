"""No operator-facing file may tell an operator to get a Hugging Face token or accept a gated repo.

Every model the engine provisions is ungated (``engine/models/manifest.toml``: ``gated = false``
everywhere; the speakrs / community-1 files are CC-BY-4.0 and ungated), and the backend ships no
Python ML path that reads ``HUGGINGFACE_TOKEN``. So an install page, a README, an installer or a
troubleshooting entry that says "get a token", "set HUGGINGFACE_TOKEN" or "accept the
pyannote/... agreement" sends the operator on a chore that does nothing, and a failed download
then gets blamed on a missing agreement instead of the network.

Two shapes are flagged, each in a small window of lines:

* **A token requirement**: a mention of the token (``HUGGINGFACE_TOKEN``, ``HF_TOKEN``,
  "Hugging Face token") next to wording that makes it a step or a prerequisite ("required",
  "you need", "export", "set", "add to .env", "create/generate/get a token").
* **A gated-agreement instruction**: a mention of a pyannote repo (``community-1``,
  ``segmentation-3.0``, ``speaker-diarization-3.1``) next to "accept", "agree", "agreement",
  "gated", "click" or "visit".

Both are cleared by framing in the same window that says the opposite or scopes it to the
optional operator overlays ("no token", "not required", "ungated", "optional", ``vLLM``,
``TEI``, ``llm-test``, ``embeddings`` overlay).
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]

TOKEN_RE = re.compile(r"huggingface_token|hf_token|hugging\s?face\s+(?:access\s+)?token", re.I)
PYANNOTE_REPO_RE = re.compile(
    r"pyannote/(?:speaker-diarization-community-1|segmentation-3\.0|speaker-diarization-3\.1)"
    r"|huggingface\.co/pyannote",
    re.I,
)

#: Wording that turns a token mention into a step or a prerequisite.
TOKEN_REQUIREMENT_RE = re.compile(
    r"\brequired?\b|\brequires\b|\bneed(?:s|ed)?\b|\bmust\b|\bexport\b|\bset\s+(?:your|the|a)\b"
    r"|\badd\b|\.env\b|\b(?:get|create|generate|obtain|enter|prompt)\b"
    r"|(?:huggingface_token|hf_token)\s*=",
    re.I,
)

#: Wording that turns a pyannote repo mention into an accept-the-terms instruction.
GATED_INSTRUCTION_RE = re.compile(
    r"\baccept|\bagree|\bagreement|\bgated\b|\bclick\b|\bvisit\b", re.I
)

#: Framing in the same window that says the token is not needed, or scopes it to the optional
#: operator overlays that still read it (deploy/compose/dev/docker-compose.llm-test.yml, deploy/compose/services/docker-compose.embeddings.yml).
CLEARING_RE = re.compile(
    r"\bno\s+(?:hugging\s?face\s+)?token|\bno\s+(?:huggingface_token|hf_token)\b|\bnot\s+(?:needed|required|used|read)\b"
    r"|\bwithout\s+(?:a\s+)?(?:hugging\s?face\s+)?token|\bungated\b|\bnever\s+(?:needs|asks)\b"
    r"|\boptional\b|\bvllm\b|\btei\b|\bllm-test\b|\bembeddings\s+overlay\b|\bno\s+longer\b",
    re.I,
)

WINDOW = 3  # lines of context either side of a hit, for the clearing framing
REQUIREMENT_WINDOW = 1  # a requirement word must sit on or next to the mention

#: Files this repo ships to operators or installers, listed explicitly so a changelog or a
#: developer-guide page quoting history does not have to reason about this detector.
OPERATOR_FACING_FILES = (
    "README.md",
    "README-OFFLINE.md",
    "setup-opentranscribe.sh",
    "opentranscribe.sh",
    "scripts/ops/download-models.sh",
    "scripts/ops/download-models.py",
    "scripts/build/build-offline-package.sh",
    "scripts/build/build-windows-installer.sh",
    "scripts/ops/install-offline-package.sh",
    "scripts/README.md",
    "deploy/windows-installer/INSTALL-WINDOWS.md",
    "deploy/windows-installer/README-WINDOWS.md",
    "deploy/windows-installer/after-install.txt",
    "docs-site/docs/faq.md",
    "docs-site/docs/getting-started/quick-start.md",
    "docs-site/docs/getting-started/first-transcription.md",
    "docs-site/docs/installation/docker-compose.md",
    "docs-site/docs/installation/troubleshooting.md",
    "docs-site/docs/installation/offline-installation.md",
    "docs-site/docs/installation/deployment-variants.md",
    "docs-site/docs/installation/hardware-requirements.md",
    "docs-site/docs/operations/production-deployment.md",
    "docs-site/docs/configuration/environment-variables.md",
    "docs-site/docs/user-guide/speaker-management.md",
    "docs-site/docs/features/speaker-diarization.md",
)

#: The page that used to walk operators through the token and the agreement. It is gone.
DELETED_PAGES = ("docs-site/docs/installation/huggingface-setup.md",)


def _window(lines: list[str], i: int, width: int) -> str:
    return "\n".join(lines[max(0, i - width) : i + width + 1])


def _flags(lines: list[str]) -> list[tuple[int, str]]:
    """Return (line_no, kind) for every line that tells the operator to get a token or accept a gate."""
    flags: list[tuple[int, str]] = []
    for i, line in enumerate(lines):
        if CLEARING_RE.search(_window(lines, i, WINDOW)):
            continue
        if TOKEN_RE.search(line) and TOKEN_REQUIREMENT_RE.search(
            _window(lines, i, REQUIREMENT_WINDOW)
        ):
            flags.append((i + 1, "token"))
        elif PYANNOTE_REPO_RE.search(line) and GATED_INSTRUCTION_RE.search(
            _window(lines, i, WINDOW)
        ):
            flags.append((i + 1, "gated-agreement"))
    return flags


def _scan(path: Path) -> list[tuple[int, str]]:
    return _flags(path.read_text(encoding="utf-8", errors="replace").splitlines())


@pytest.mark.parametrize("rel_path", OPERATOR_FACING_FILES)
def test_no_instruction_to_get_a_token_or_accept_a_gated_repo(rel_path: str) -> None:
    path = REPO_ROOT / rel_path
    assert path.exists(), f"expected operator-facing file missing: {rel_path}"
    findings = _scan(path)
    assert not findings, (
        f"{rel_path} tells the operator to get a Hugging Face token or accept a gated "
        f"pyannote agreement, but every model the engine provisions is ungated: {findings}. "
        "Describe model provisioning as it is (scripts/ops/download-models.sh, no token); scope any "
        "HUGGINGFACE_TOKEN mention to the optional vLLM / TEI overlays."
    )


@pytest.mark.parametrize("rel_path", DELETED_PAGES)
def test_the_token_walkthrough_page_stays_deleted(rel_path: str) -> None:
    assert not (REPO_ROOT / rel_path).exists(), f"{rel_path} was removed; do not bring it back"


class TestSelfTest:
    """Must-fire and must-stay-clean cases so this detector can't silently match nothing."""

    def test_must_fire_on_a_token_prerequisite(self) -> None:
        lines = [
            "## Prerequisites",
            "",
            "You need a free HuggingFace token for speaker detection.",
            "",
        ]
        assert _flags(lines) == [(3, "token")]

    def test_must_fire_on_an_env_assignment_step(self) -> None:
        lines = ["3. Add to your `.env` file:", "", "   HUGGINGFACE_TOKEN=hf_your_token_here"]
        assert _flags(lines) == [(3, "token")]

    def test_must_fire_on_accepting_community_1(self) -> None:
        lines = [
            "2. Accept the model agreement for",
            "   [pyannote/speaker-diarization-community-1]"
            "(https://huggingface.co/pyannote/speaker-diarization-community-1)",
        ]
        assert _flags(lines) == [(2, "gated-agreement")]

    def test_must_fire_on_the_legacy_pair(self) -> None:
        lines = [
            "Accept BOTH gated model agreements:",
            "- [pyannote/segmentation-3.0](https://huggingface.co/pyannote/segmentation-3.0)",
            "- [pyannote/speaker-diarization-3.1](https://huggingface.co/pyannote/speaker-diarization-3.1)",
        ]
        assert _flags(lines) == [(2, "gated-agreement"), (3, "gated-agreement")]

    def test_must_fire_on_a_bare_env_assignment_in_a_code_block(self) -> None:
        lines = ["```bash", "HUGGINGFACE_TOKEN=hf_your_token_here", "```"]
        assert _flags(lines) == [(2, "token")]

    def test_must_stay_clean_on_a_mirror_passthrough(self) -> None:
        lines = ["#   HF_ENDPOINT, HF_TOKEN - forwarded to `models pull` (a Hub mirror)"]
        assert _flags(lines) == []

    def test_must_stay_clean_on_the_no_token_statement(self) -> None:
        lines = [
            "No Hugging Face token is needed: every model set is ungated and pinned by sha256."
        ]
        assert _flags(lines) == []

    def test_must_stay_clean_on_an_overlay_scoped_token(self) -> None:
        lines = [
            "The optional vLLM overlay downloads gated models; set `HUGGINGFACE_TOKEN` in `.env`",
            "to let it do so.",
        ]
        assert _flags(lines) == []

    def test_must_stay_clean_on_an_attribution_mention(self) -> None:
        lines = [
            "The engine reimplements the pyannote/speaker-diarization-community-1 pipeline (CC-BY-4.0)."
        ]
        assert _flags(lines) == []
