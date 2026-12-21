"""Run ``scripts/release-tests/lib/upgrade-variants.sh`` functions for real, with a fake docker.

The helpers run under ``set -euo pipefail`` with ``docker`` replaced by a fake on PATH that logs
every call and answers the few questions the volume and overlay helpers ask, so a test watches
what the harness would do to the volumes and containers without a daemon.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

RELEASE_TESTS = Path(__file__).resolve().parents[4] / "scripts" / "release-tests"
LIB = RELEASE_TESTS / "lib"

VOLUMES = " ".join(
    f"opentranscribe_{v}" for v in ("postgres_data", "opensearch_data", "minio_data", "redis_data")
)

_FAKE_DOCKER = r"""#!/bin/bash
printf '%s\n' "$*" >>"$FAKE_DOCKER_LOG"
case "$1 $2" in
    "version --format") echo linux/amd64 ;;
    "ps -q" | "ps -aq") [[ -n "${FAKE_RUNNING:-}" ]] && printf '%s\n' $FAKE_RUNNING ;;
    "ps --filter" | "ps -a")
        [[ -n "${FAKE_CONTAINER_NAMES:-}" ]] && printf '%s\n' $FAKE_CONTAINER_NAMES ;;
    "volume ls") [[ -n "${FAKE_VOLUMES:-}" ]] && printf '%s\n' $FAKE_VOLUMES ;;
    "volume inspect")
        vol="$3"
        key="${vol#"${FAKE_PROJECT}_"}"
        case " ${FAKE_UNLABELLED:-} " in *" $vol "*) tag="" ;; *) tag=upgrade ;; esac
        printf '%s|%s|%s\n' "$FAKE_PROJECT" "$key" "$tag" ;;
    "volume create") echo "${@: -1}" ;;
    "compose -p")
        if [[ " $* " == *" --format json "* ]]; then cat "$FAKE_COMPOSE_JSON"; else
            python3 -c 'import json,sys; print("\n".join(json.load(open(sys.argv[1]))["services"]))' \
                "$FAKE_COMPOSE_JSON"
        fi ;;
    "exec -e" | "exec "*)
        [[ " $* " == *" psql "* ]] && printf '%s\n' "${FAKE_PSQL_ROWS:-}"
        exit 0 ;;
    "run --rm")
        # The live-data marker probe: no marker (1) unless FAKE_MARKER_RC says otherwise.
        [[ " $* " == *"/.opentranscribe-live-data "* ]] && exit "${FAKE_MARKER_RC:-1}"
        exit "${FAKE_RUN_RC:-0}" ;;
esac
exit 0
"""

_PRELUDE = r"""
set -euo pipefail
REPO_ROOT="{repo}"
TEST_ROOT="{root}"
FROM_VERSION=v0.6.1 TO_VERSION=v0.7.0 LOCAL_IMAGE_TAG=v0.7.0 TEST_BACKEND_PORT=5174
TEST_LABEL="com.opentranscribe.release-test=upgrade"
export FAKE_DOCKER_LOG="{root}/docker.log"
as_fail=0
as_record() {{
    printf 'ROW|%s|%s|%s\n' "$1" "$2" "${{3:-}}"
    [[ "$1" == FAIL ]] && as_fail=$((as_fail + 1))
    return 0
}}
as_assert_eq() {{
    if [[ "$2" == "$3" ]]; then as_record PASS "$1"; else as_record FAIL "$1" "want=$2 got=$3"; fi
}}
gr_log() {{ :; }}
gr_ok() {{ :; }}
gr_warn() {{ echo "WARN $*" >&2; }}
gr_die() {{ echo "DIE $*"; exit 1; }}
gr_register_exit_check() {{ :; }}
gr_assert_not_repo_cwd() {{ :; }}
gr_assert_target_is_test_database() {{ :; }}
ac_wait_for_health() {{ :; }}
source "{lib}/guardrails-stock-volumes.sh"
RB_MEDIA_ROWS_SQL="SELECT id, filename, status FROM media_file ORDER BY id;"
source "{lib}/upgrade-variants.sh"
"""


def run_variants(
    tmp_path: Path, script: str, *, check: bool = True, **extra: str
) -> subprocess.CompletedProcess[str]:
    """Source the variants library with stubs and a fake docker, then run ``script``."""
    bindir = tmp_path / "bin"
    bindir.mkdir(exist_ok=True)
    docker = bindir / "docker"
    docker.write_text(_FAKE_DOCKER, encoding="utf-8")
    docker.chmod(0o755)
    env = {
        "PATH": f"{bindir}:/usr/bin:/bin",
        "HOME": str(tmp_path),
        "FAKE_PROJECT": "opentranscribe",
    }
    env.update(extra)
    prelude = _PRELUDE.format(repo=RELEASE_TESTS.parents[1], root=tmp_path, lib=LIB)
    done = subprocess.run(
        ["bash", "-c", prelude + script],
        capture_output=True,
        text=True,
        timeout=60,
        env=env,
        check=False,
    )
    if check:
        assert done.returncode == 0, done.stdout + done.stderr
    return done


def docker_calls(tmp_path: Path) -> list[str]:
    """Every argument line the fake docker was called with, in order."""
    log = tmp_path / "docker.log"
    return log.read_text(encoding="utf-8").splitlines() if log.exists() else []


def fake_manager(tmp_path: Path, name: str, *, stop_rc: int = 0, start_rc: int = 0) -> Path:
    """A directory whose ``opentranscribe.sh`` answers stop and start with the given exit codes."""
    stage = tmp_path / name
    stage.mkdir(parents=True, exist_ok=True)
    manager = stage / "opentranscribe.sh"
    manager.write_text(
        "#!/bin/bash\n"
        f'case "$1" in stop) exit {stop_rc} ;; start) exit {start_rc} ;; *) exit 0 ;; esac\n',
        encoding="utf-8",
    )
    manager.chmod(0o755)
    return stage


def write_record(path: Path) -> Path:
    """A phase-06c record naming a snapshot for every volume in VOLUMES."""
    path.write_text(
        "".join(f"{v}\tot-reltest-preupgrade-{v}\n" for v in VOLUMES.split()), encoding="utf-8"
    )
    return path
