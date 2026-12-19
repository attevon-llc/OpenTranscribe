"""An ffmpeg that has the ``lavfi`` device, for fixtures that synthesise their input.

The images' ffmpeg (``backend/docker/ffmpeg.sh``, ``engine`` profile) has no devices, so
``-f lavfi -i sine=...`` cannot run in it. The same release built with the ``test`` profile can
(``scripts/engine/engine-test-ffmpeg.sh`` builds it once per ``ffmpeg.sh``; the engine's own tests use
it). The gate exports its path as ``OT_ENGINE_TEST_FFMPEG`` and mounts the install; a host run
without the variable uses the ``ffmpeg`` on ``PATH`` when that one has the device.

The test build is dynamically linked against its own ``lib/`` and carries no rpath, so that
directory goes on ``LD_LIBRARY_PATH`` for the child process only: set on the whole container it
would shadow the libraries of the image's own ffmpeg.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

ENV_VAR = "OT_ENGINE_TEST_FFMPEG"


def _has_lavfi(binary: str, env: dict[str, str]) -> bool:
    out = subprocess.run(
        [binary, "-hide_banner", "-devices"],
        capture_output=True,
        text=True,
        env=env,
        timeout=30,
        check=False,
    )
    return " lavfi" in out.stdout


def lavfi_ffmpeg() -> tuple[str, dict[str, str]]:
    """The ffmpeg binary and the environment to run it in.

    Raises:
        RuntimeError: No ffmpeg with the lavfi device is available, with what to do about it.
    """
    env = dict(os.environ)
    named = os.environ.get(ENV_VAR, "").strip()
    if named:
        binary = Path(named)
        if not binary.is_file():
            raise RuntimeError(f"{ENV_VAR}={named} is not a file")
        lib = binary.parent.parent / "lib"
        if lib.is_dir():
            env["LD_LIBRARY_PATH"] = os.pathsep.join(
                p for p in (str(lib), env.get("LD_LIBRARY_PATH", "")) if p
            )
        return str(binary), env
    found = shutil.which("ffmpeg")
    if found and _has_lavfi(found, env):
        return found, env
    raise RuntimeError(
        f"no ffmpeg with the lavfi device: {ENV_VAR} is unset and the ffmpeg on PATH "
        f"({found or 'none'}) lacks it. Set {ENV_VAR} to the output of "
        "scripts/engine/engine-test-ffmpeg.sh (run-integration-tests.sh does)."
    )
