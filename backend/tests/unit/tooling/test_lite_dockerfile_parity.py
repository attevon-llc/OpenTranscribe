"""The lite image ships everything the CUDA image ships: both are targets of one Dockerfile.

"Lite" means no GPU, not fewer features. When lite had its own Dockerfile it lost three things
the CUDA image carries: `pg_dump` (apt `postgresql-client`; `backup_service.run_pg_dump`),
`gpg` (apt `gnupg`; encrypted backups) and `deno` (the JavaScript runtime yt-dlp needs for
YouTube proof-of-origin tokens, `services/media_download_formats.py`). Since CTR-3 both images
are targets of `backend/Dockerfile.prod`, each `FROM runtime-base`, and that is the guarantee:
a target stage may only set metadata (`LABEL`, `ENV`), so nothing that installs, copies or runs
can exist in one image and not the other. The apt and deno checks below read each target as
built (`_backend_targets.target_text`) to prove the folding sees what the image ships.
"""

from __future__ import annotations

import re

from tests.unit.tooling._backend_targets import DOCKERFILE
from tests.unit.tooling._backend_targets import target_text

#: Instructions a target stage may hold: metadata only, never a filesystem change.
METADATA_ONLY = {"FROM", "LABEL", "ENV"}

_DENO_COPY = "COPY --from=deno-bin /deno /usr/local/bin/deno"


def _target_stage(text: str, target: str) -> list[str]:
    """Logical instructions (comments dropped, continuations joined) of stage *target*."""
    code = re.sub(r"\\\s*\n\s*", " ", text)
    lines = [
        ln.strip() for ln in code.splitlines() if ln.strip() and not ln.strip().startswith("#")
    ]
    start = next(i for i, ln in enumerate(lines) if re.match(rf"^FROM \S+ AS {target}$", ln))
    end = next(
        (i for i in range(start + 1, len(lines)) if lines[i].startswith("FROM ")), len(lines)
    )
    return lines[start:end]


def _apt_packages(text: str) -> set[str]:
    """Packages named by every `apt-get install` in the last stage of *text*."""
    stage = re.split(r"^FROM ", text, flags=re.M)[-1]
    code = "\n".join(line for line in stage.splitlines() if not line.lstrip().startswith("#"))
    joined = re.sub(r"\\\s*\n\s*", " ", code)
    packages: set[str] = set()
    for command in re.findall(r"apt-get install ([^&;\n]+)", joined):
        packages |= {word for word in command.split() if not word.startswith("-")}
    return packages


def _metadata_findings(text: str) -> list[str]:
    found = []
    for target in ("cuda", "lite"):
        stage = _target_stage(text, target)
        if not stage[0].startswith("FROM runtime-base "):
            found.append(f"{target}: {stage[0]!r} is not FROM runtime-base")
        found += [f"{target}: {ins}" for ins in stage if ins.split()[0] not in METADATA_ONLY]
    return found


def test_both_targets_are_metadata_over_runtime_base() -> None:
    assert _metadata_findings(DOCKERFILE.read_text(encoding="utf-8")) == []


def test_the_metadata_rule_fires_on_a_target_that_installs_something() -> None:
    text = DOCKERFILE.read_text(encoding="utf-8").replace(
        "ENV DEPLOYMENT_MODE=lite", "ENV DEPLOYMENT_MODE=lite\nRUN apt-get install -y curl"
    )
    assert _metadata_findings(text) == ["lite: RUN apt-get install -y curl"]


def test_lite_sets_its_deployment_mode_and_cuda_does_not() -> None:
    text = DOCKERFILE.read_text(encoding="utf-8")
    assert "ENV DEPLOYMENT_MODE=lite" in _target_stage(text, "lite")
    assert not any("DEPLOYMENT_MODE" in ins for ins in _target_stage(text, "cuda"))


def test_lite_installs_every_apt_package_and_deno_the_cuda_image_does() -> None:
    cuda, lite = target_text("cuda"), target_text("lite")
    assert {"postgresql-client", "gnupg"} <= _apt_packages(cuda)
    assert _apt_packages(lite) == _apt_packages(cuda)
    assert _DENO_COPY in re.split(r"^FROM ", lite, flags=re.M)[-1]
