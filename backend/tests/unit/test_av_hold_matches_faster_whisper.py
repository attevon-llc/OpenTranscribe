"""PyAV must stay below 19 while faster-whisper's ``decode_audio`` passes ``metadata_errors``.

PyAV 19 removed the ``metadata_errors`` argument of ``av.open()`` (PyAV 19.0.0
changelog, "Removals"). faster-whisper 1.2.1, the newest release, still passes it, so with
PyAV 19 every audio decode raises ``TypeError`` and every transcription fails with
"Unable to load audio content". A dependency refresh bumped ``av`` to 19.0.2 once already
and only an integration run noticed. The hold is documented beside the pin in
``requirements.txt``; this test makes the documentation executable: it reads the INSTALLED
faster-whisper source, so it also fails when faster-whisper is upgraded to a release that
no longer needs the hold (lift the hold then) or when the installed copy is not the
pinned release (the check would be about a different file).
"""

from __future__ import annotations

import inspect
import re
from importlib import metadata
from pathlib import Path

from faster_whisper import audio as faster_whisper_audio

BACKEND = Path(__file__).resolve().parents[2]
REQUIREMENTS = (
    "requirements.txt",
    "requirements-ci.txt",
    "requirements-lite.txt",
)
HOLD_ARGUMENT = "metadata_errors"


def _pinned(name: str, package: str) -> str | None:
    for line in (BACKEND / name).read_text(encoding="utf-8").splitlines():
        match = re.match(rf"{re.escape(package)}==([^\s#;]+)", line.strip(), re.IGNORECASE)
        if match:
            return match.group(1)
    return None


def _major(version: str) -> int:
    return int(version.split(".", 1)[0])


def _uses_removed_argument(source: str) -> bool:
    return HOLD_ARGUMENT in source


def test_the_detector_sees_the_argument_in_a_call() -> None:
    """Must-fire: the source check is not vacuous."""
    assert _uses_removed_argument('av.open(f, mode="r", metadata_errors="ignore")')
    assert not _uses_removed_argument('av.open(f, mode="r")')


def test_installed_faster_whisper_is_the_pinned_release() -> None:
    pinned = _pinned("requirements-nodeps.txt", "faster-whisper")
    assert pinned is not None, "faster-whisper is no longer pinned in requirements-nodeps.txt"
    assert metadata.version("faster-whisper") == pinned, (
        "the venv's faster-whisper is not the pinned release, so the av-hold check below "
        "would read a different file: reinstall the venv from the requirements files"
    )


def test_av_stays_below_19_while_faster_whisper_passes_the_removed_argument() -> None:
    source = inspect.getsource(faster_whisper_audio.decode_audio)
    needs_hold = _uses_removed_argument(source)
    majors = {name: _pinned(name, "av") for name in REQUIREMENTS}
    pinned = {name: version for name, version in majors.items() if version is not None}
    assert "requirements.txt" in pinned, "av is no longer pinned in requirements.txt"
    if needs_hold:
        too_new = {name: v for name, v in pinned.items() if _major(v) >= 19}
        assert not too_new, (
            f"faster-whisper's decode_audio passes `{HOLD_ARGUMENT}=`, which PyAV 19 removed; "
            f"every audio decode would raise TypeError. Keep av below 19 in: {too_new}"
        )
    else:
        assert all(_major(v) >= 19 for v in pinned.values()), (
            "faster-whisper no longer passes the argument PyAV 19 removed: the av hold "
            "(requirements.txt comment, requirements-ci.txt, .github/dependabot.yml ignore) "
            "can be lifted; update the pins and delete this test"
        )
