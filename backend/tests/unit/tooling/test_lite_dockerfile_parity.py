"""The lite runtime image ships everything the CUDA image's runtime ships, bar a named list.

"Lite" means no GPU, not fewer features. Dockerfile.lite had lost three things the CUDA image
carries: `pg_dump` (apt `postgresql-client`; `backup_service.run_pg_dump`), `gpg` (apt
`gnupg`; encrypted backups and signature verification) and `deno` (the JavaScript runtime
yt-dlp needs for YouTube proof-of-origin tokens, `services/media_download_formats.py`). The
runtime stage of Dockerfile.prod is the source of truth: each of its apt packages and its
deno layer must be in Dockerfile.lite, unless named with a reason in LITE_RUNTIME_EXEMPT.
That dict is the one place a difference is allowed; it is empty because the only things
lite does without are the GPU-only ones, and those are not installed through apt here (the
`video` group the CUDA image adds for device access is not a package).
"""

from __future__ import annotations

import re
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[4] / "backend"

#: apt package (as written in Dockerfile.prod) -> why the lite runtime does without it.
LITE_RUNTIME_EXEMPT: dict[str, str] = {}

_DENO_STAGE = re.compile(r"^FROM (denoland/deno:bin-\S+) AS deno-bin$", re.MULTILINE)
_DENO_COPY = "COPY --from=deno-bin /deno /usr/local/bin/deno"


def _runtime_stage(dockerfile: str) -> str:
    """The text of the last stage, the one that ships."""
    return re.split(r"^FROM ", (BACKEND / dockerfile).read_text(encoding="utf-8"), flags=re.M)[-1]


def _apt_packages(stage: str) -> set[str]:
    """Packages named by every `apt-get install` of a stage (comments dropped, `\\` joined)."""
    code = "\n".join(line for line in stage.splitlines() if not line.lstrip().startswith("#"))
    joined = re.sub(r"\\\s*\n\s*", " ", code)
    packages: set[str] = set()
    for command in re.findall(r"apt-get install ([^&;\n]+)", joined):
        packages |= {word for word in command.split() if not word.startswith("-")}
    return packages


def test_the_apt_parser_reads_the_runtime_packages() -> None:
    """Guard on the guard: the CUDA runtime must show the packages this test is about."""
    assert {"postgresql-client", "gnupg"} <= _apt_packages(_runtime_stage("Dockerfile.prod"))
    assert _apt_packages(
        "RUN apt-get install -y --no-install-recommends \\\n    a \\\n    b \\\n && c"
    ) == {
        "a",
        "b",
    }


def test_lite_runtime_installs_every_apt_package_the_cuda_runtime_does() -> None:
    wanted = _apt_packages(_runtime_stage("Dockerfile.prod")) - set(LITE_RUNTIME_EXEMPT)
    missing = sorted(wanted - _apt_packages(_runtime_stage("Dockerfile.lite")))
    assert not missing, (
        f"Dockerfile.lite's runtime stage lacks apt packages Dockerfile.prod installs: {missing} "
        "(postgresql-client is pg_dump for backups, gnupg is gpg for encrypted backups). "
        "Name a package in LITE_RUNTIME_EXEMPT, with a reason, only if lite cannot run it."
    )


def test_lite_carries_the_same_pinned_deno_as_the_cuda_image() -> None:
    prod = _DENO_STAGE.search((BACKEND / "Dockerfile.prod").read_text(encoding="utf-8"))
    assert prod, "Dockerfile.prod lost its `FROM denoland/deno:bin-<version> AS deno-bin` stage"
    lite_text = (BACKEND / "Dockerfile.lite").read_text(encoding="utf-8")
    lite = _DENO_STAGE.search(lite_text)
    assert lite and lite.group(1) == prod.group(1), (
        f"Dockerfile.lite must build the deno binary from the same pinned image as "
        f"Dockerfile.prod ({prod.group(1)}), found {lite.group(1) if lite else None}"
    )
    assert _DENO_COPY in _runtime_stage("Dockerfile.lite"), (
        "Dockerfile.lite's runtime stage does not copy deno to /usr/local/bin/deno"
    )
