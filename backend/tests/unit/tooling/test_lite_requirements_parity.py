"""requirements-lite.txt is requirements.txt minus a reasoned exclusion list, nothing else.

"Lite" means no GPU, not fewer features (backend/CLAUDE.md, owner rule "capability over
image size"). Since v0.8.0 the backend installs no Python ML runtime at all, so the two
files describe the same program. They had drifted by hand: lite lacked python-json-logger
(`LOG_FORMAT=json` raised ModuleNotFoundError from app/core/logging_config.py at start),
msal (Microsoft sign-in and email watch sources), smbprotocol (SMB watch sources), watchdog
(folder watching), prometheus-client (worker and backup metrics), global-gender-predictor
(speaker cross-check) and the yt-dlp `[default]` extra (its compression and crypto
dependencies).

The rule that stops the drift: every requirement of requirements.txt, with its extras and
exact version, is in requirements-lite.txt, unless it is named in LITE_EXCLUDED with the
reason a lite image cannot run it. That dict is the one place a difference is allowed.
It is empty because nothing in requirements.txt needs a GPU or CUDA.
"""

from __future__ import annotations

import re
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[4] / "backend"

#: package (PEP 503 name) -> why a lite (no GPU) backend cannot install it. Add a row only
#: for a package that needs a GPU or CUDA at import time; a missing feature is a bug.
LITE_EXCLUDED: dict[str, str] = {}

_SPEC = re.compile(r"^([A-Za-z0-9_.\-]+)(\[[^\]]*\])?\s*==\s*([^\s;]+)")


def _specs(name: str) -> list[str]:
    """Code-bearing lines of a requirements file, comments stripped."""
    lines = (BACKEND / name).read_text(encoding="utf-8").splitlines()
    return [code for line in lines if (code := line.split("#")[0].strip())]


def _pins(name: str) -> dict[str, tuple[str, str]]:
    """``package -> (extras, version)`` for every exact pin of a requirements file."""
    pins: dict[str, tuple[str, str]] = {}
    for spec in _specs(name):
        match = _SPEC.match(spec)
        if match:
            package = re.sub(r"[-_.]+", "-", match.group(1)).lower()
            pins[package] = (match.group(2) or "", match.group(3))
    return pins


def test_the_pin_parser_reads_extras_and_versions() -> None:
    """Guard on the guard: a parser that returns nothing makes every comparison vacuous."""
    prod = _pins("requirements.txt")
    assert prod["fastapi"][1] and prod["uvicorn"][0] == "[standard]", prod.get("uvicorn")
    assert len(prod) > 100


def _differences(
    prod: dict[str, tuple[str, str]], lite: dict[str, tuple[str, str]], excluded: dict[str, str]
) -> tuple[list[str], list[str], list[str]]:
    """``(missing from lite, differing, only in lite)`` once *excluded* packages are set aside."""
    expected = {pkg: pin for pkg, pin in prod.items() if pkg not in excluded}
    missing = sorted(set(expected) - set(lite))
    different = sorted(
        f"{pkg}: lite {lite[pkg]} != prod {expected[pkg]}"
        for pkg in set(expected) & set(lite)
        if lite[pkg] != expected[pkg]
    )
    return missing, different, sorted(set(lite) - set(prod))


def test_an_exclusion_is_the_only_way_to_differ() -> None:
    """Guard on the guard: the comparison fires on a gap and honours a named exclusion."""
    prod = {"a": ("", "1"), "b": ("[x]", "2"), "gpu-only": ("", "3")}
    lite = {"a": ("", "1"), "b": ("", "2"), "extra": ("", "9")}
    assert _differences(prod, lite, {}) == (
        ["gpu-only"],
        ["b: lite ('', '2') != prod ('[x]', '2')"],
        ["extra"],
    )
    assert _differences(prod, lite, {"gpu-only": "needs CUDA"})[0] == []


def test_lite_requirements_are_prod_requirements_minus_the_reasoned_exclusions() -> None:
    missing, different, extra = _differences(
        _pins("requirements.txt"), _pins("requirements-lite.txt"), LITE_EXCLUDED
    )
    assert not (missing or different or extra), (
        "requirements-lite.txt must equal requirements.txt (same names, extras and pins) "
        "except for packages named with a reason in LITE_EXCLUDED. "
        f"missing from lite: {missing}; differing: {different}; only in lite: {extra}"
    )
