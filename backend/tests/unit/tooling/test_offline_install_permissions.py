"""The offline installer leaves the model cache and the engine secret to the container user (D-053, L1).

``install-offline-package.sh`` chowned ``models/`` to the container user (appuser ``1000:999``, issue
#580) and then ``set_permissions`` ran ``chown -R root:root`` and ``chmod -R 755`` over the whole
install, so the engine (``user: 1000:999``, ``/models/engine`` read-write) could not write its
precision choice, tune or CUDA caches, ``models/opensearch-synonyms`` was never created (dockerd made
it root-owned on first start, and the backend writes the synonyms file there) and the engine secret
became world-readable. The engine's licence acceptance also ran before the chown, against a root-owned
``models/engine``.

The installer's own functions are lifted out and run against a scratch install with ``chown`` and
``docker`` stubbed (a test cannot chown to another user); both log in one file, so the order of the
ownership changes and the licence run is what is asserted. Modes are real.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from tests.unit.support._engine_models import provision_search_tokenizer
from tests.unit.support._shell_extract import REPO_ROOT
from tests.unit.support._shell_extract import extract_function

INSTALLER = REPO_ROOT / "scripts" / "ops" / "install-offline-package.sh"
FUNCTIONS = (
    "require_search_tokenizer",
    "accept_engine_licences",
    "own_model_cache",
    "own_engine_secret",
    "install_models",
    "set_permissions",
)
SECRET = "secrets/ot_engine_internal_secret"

#: chown only logs. docker offers one engine image and two pending licence sets, logs each accept and
#: keeps whatever the accept could read from stdin.
_CHOWN = '#!/bin/bash\necho "chown $*" >> "$CALL_LOG"\n'
_DOCKER = """#!/bin/bash
case "$1" in
  images) echo davidamacey/opentranscribe-engine:v9.9.9 ;;
  run)
    case " $* " in
      *" list --gated "*) printf 'nvidia-x\\tnv@0123456789ab\\tpending\\tpresent\\nb\\tl@ba9876543210\\tpending\\tpresent\\n' ;;
      *" models accept "*) echo "docker accept" >> "$CALL_LOG"; cat >> "$CALL_LOG.stdin" ;;
    esac ;;
esac
exit 0
"""


def _install(tmp_path: Path, *, package_models: bool = True) -> tuple[Path, list[str]]:
    package = tmp_path / "pkg"
    install = tmp_path / "install"
    if package_models:
        engine = package / "models" / "engine"
        engine.mkdir(parents=True)
        provision_search_tokenizer(engine)
        (package / "models" / "nltk_data").mkdir()
    else:
        package.mkdir()
    (install / "secrets").mkdir(parents=True)
    (install / SECRET).write_text("s3cret\n")
    (install / SECRET).chmod(0o600)
    (install / ".env").write_text("A=1\n")
    (install / "config").mkdir()
    (install / "config" / "nginx.conf").write_text("")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name, body in (("chown", _CHOWN), ("docker", _DOCKER)):
        (bin_dir / name).write_text(body)
        (bin_dir / name).chmod(0o755)
    funcs = "\n".join(extract_function(INSTALLER, name) for name in FUNCTIONS)
    script = f"""
set -euo pipefail
print_header() {{ :; }}; print_info() {{ :; }}; print_success() {{ :; }}
print_warning() {{ :; }}; print_error() {{ :; }}
. "{REPO_ROOT / "scripts" / "lib" / "streaming-optin.sh"}"
. "{REPO_ROOT / "scripts" / "lib" / "search-tokenizer.sh"}"
SCRIPT_DIR="{package}"; INSTALL_DIR="{install}"; CONTAINER_UID_GID=1000:999
{funcs}
install_models
set_permissions
"""
    log = tmp_path / "calls.log"
    subprocess.run(
        ["bash", "-c", script],
        check=True,
        capture_output=True,
        text=True,
        stdin=subprocess.DEVNULL,
        env={"PATH": f"{bin_dir}:/usr/bin:/bin", "CALL_LOG": str(log), "HOME": str(tmp_path)},
        timeout=60,
    )
    return install, log.read_text().splitlines()


def _last_owner(calls: list[str], path: Path) -> str:
    """The owner the last chown that reached PATH (itself or a recursive parent) gave it."""
    owner = ""
    for call in calls:
        if not call.startswith("chown "):
            continue
        *flags, who, target = call.split()[1:]
        target_path = Path(target)
        if target_path == path or ("-R" in flags and target_path in path.parents):
            owner = who
    return owner


@pytest.mark.unit
@pytest.mark.parametrize("package_models", [True, False], ids=["models", "no-models"])
def test_the_model_cache_ends_owned_by_the_container_user(
    tmp_path: Path, package_models: bool
) -> None:
    install, calls = _install(tmp_path, package_models=package_models)
    for sub in ("engine", "engine/licences", "opensearch-synonyms", "huggingface", "nltk_data"):
        path = install / "models" / sub
        assert path.is_dir(), f"{sub} was left for dockerd to create root-owned"
        assert _last_owner(calls, path) == "1000:999", (sub, calls)
    assert _last_owner(calls, install / "config" / "nginx.conf") == "root:root", calls


@pytest.mark.unit
def test_the_engine_secret_stays_private_to_the_container_user(tmp_path: Path) -> None:
    install, calls = _install(tmp_path)
    assert _last_owner(calls, install / SECRET) == "1000:999", calls
    assert oct((install / SECRET).stat().st_mode & 0o777) == "0o600"
    assert oct((install / "secrets").stat().st_mode & 0o777) == "0o700"
    assert oct((install / ".env").stat().st_mode & 0o777) == "0o600"


@pytest.mark.unit
def test_the_licence_is_recorded_in_a_folder_the_engine_already_owns(tmp_path: Path) -> None:
    install, calls = _install(tmp_path)
    accept = calls.index("docker accept")
    owned = [
        i
        for i, c in enumerate(calls)
        if c.startswith("chown ") and c.endswith(f"1000:999 {install / 'models'}")
    ]
    assert owned and owned[0] < accept, calls


def test_the_licence_step_keeps_the_installers_own_stdin(tmp_path: Path) -> None:
    """`docker run -it` fed the list of sets fails with "the input device is not a TTY", so a typed
    `accept` never reaches the engine."""
    _, calls = _install(tmp_path)
    assert calls.count("docker accept") == 2, calls
    assert (tmp_path / "calls.log.stdin").read_text() == ""
