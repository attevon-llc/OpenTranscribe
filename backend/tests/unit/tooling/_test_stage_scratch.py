"""A scratch repository that runs the REAL release ``test`` stage (``60-test.sh``) with every runner stubbed.

The stage, its criteria, the fresh-stack library, the shard library, the GPU-slot and port-block
registries and the engine profiles the slot registry reads are the real files; ``opentr.sh``, the test runners, ``stack-images.py``, the stack
target and ``docker``/``nvidia-smi``/``curl``/``ps`` are stubs that append one line per call to
``calls.log`` (argv plus the environment a shard's slice travels in). Shared by the golden
``OT_TEST_SHARDS=1`` test and the sharded-stage tests.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path

REPO = Path(__file__).resolve().parents[4]
VERSION = "v9.9.9"

#: The environment each stub logs beside its argv.
LOGGED_ENV = (
    "COMPOSE_PROJECT_NAME",
    "E2E_FRONTEND_URL",
    "OT_GATE_START_FLAGS",
    "FRESH_STACK_DEFER_FIRST_RUN",
    "ENGINE_GPU_DEVICE_ID",
    "OT_ENGINE__GPU__VRAM_BUDGET_MB",
    "OT_ENGINE_GPU_PROFILE",
    "ENGINE_RESERVED_EXTERNAL_MB",
    "GATE_PHASES",
    "GATE_LIVE_SPLIT",
    "E2E_PHASES",
    "E2E_SPLIT",
)

_LOG_LINE = (
    'printf "%s %s |%s\\n" "$(basename "$0")" "$*" "'
    + "".join(f" {v}=${{{v}:-}}" for v in LOGGED_ENV)
    + '" >>"$CALLS_LOG"'
)

# With SPANS_LOG set, a stub also appends `<start> <end> <its call line>` when it ends, and every
# call but a `--print-overlay-flags` probe lasts STUB_SPAN_S seconds: wide enough that two steps
# the stage lets run at once are seen overlapping.
_SPAN_START = (
    'span_start="$(date +%s.%N)"; [[ -n "${SPANS_LOG:-}" ]] && sleep "${STUB_SPAN_S:-0.4}"'
)
_SPAN_END = (
    '[[ -n "${SPANS_LOG:-}" ]] && printf "%s %s %s %s |%s\\n" "$span_start" "$(date +%s.%N)" '
    '"$(basename "$0")" "$*" "'
    + "".join(f" {v}=${{{v}:-}}" for v in LOGGED_ENV)
    + '" >>"$SPANS_LOG"'
)

# run-dev-tests.sh: answers --print-overlay-flags, exits $STUB_RC_<slice> and, for a split slice,
# writes the shard manifests and junit the shard verdict reads (STUB_OVERLAP plants a duplicate).
_RUN_DEV_TESTS = (
    """#!/bin/bash
for a in "$@"; do [[ "$a" == --print-overlay-flags ]] && { echo "--with-mock-llm --with-mock-asr"; exit 0; }; done
"""
    + _LOG_LINE
    + "\n"
    + _SPAN_START
    + """
[[ -n "${STUB_NOISE:-}" ]] && echo "stack-target: project=otfresh-rel-9-9-9 source=project 1 2"
ids=(t1 t2 t3 t4)
write() {  # <dir> <name> <group>/<splits>
    mkdir -p "$1"; printf '%s\\n' "${ids[@]}" >"$1/$2.full.manifest"
    local g="${3%/*}"; : >"$1/$2.manifest"
    for ((n = g - 1; n < 4; n += 2)); do echo "${ids[n]}" >>"$1/$2.manifest"; done
    [[ -n "${STUB_OVERLAP:-}" && "$g" == 2 ]] && echo t1 >>"$1/$2.manifest"
}
[[ -n "${GATE_LIVE_SPLIT:-}" ]] && write "$OT_ARTIFACTS_DIR/backend" integration "$GATE_LIVE_SPLIT"
if [[ -n "${E2E_SPLIT:-}" ]]; then
    write "$OT_ARTIFACTS_DIR/e2e" e2e-phase1 "$E2E_SPLIT"
    printf '<testsuites><testsuite skipped="%s" tests="2"/></testsuites>' "${STUB_SKIPPED:-0}" \\
        >"$OT_ARTIFACTS_DIR/e2e/e2e-phase1.xml"
fi
"""
    + _SPAN_END
    + """
exit "${STUB_RC:-0}"
"""
)

_PLAIN = "#!/bin/bash\n" + _LOG_LINE + "\n" + _SPAN_START + "\n" + _SPAN_END + "\nexit 0\n"

_STACK_TARGET = """
st_target() { ST_PROJECT="otfresh-$2"; }
st_require() { :; }
"""

_TESTED_LEGS = "tested_images_are_built_legs() { return 0; }\n"

_STACK_IMAGES = """#!/usr/bin/env python3
import sys
out = sys.argv[sys.argv.index('--out') + 1]
open(out, 'w').write('backend\\tsha256:1\\n')
"""

_DOCKER = """#!/bin/bash
case "$1 $2" in
    "version "*) echo amd64 ;;
    "volume inspect") echo "map[device:tmpfs type:tmpfs]" ;;
esac
exit 0
"""

_CURL = """#!/bin/bash
case "$*" in *_cluster/settings*) echo '{}' ;; *_settings*) echo '{}' ;; esac
exit 0
"""


def _fresh_port_tables() -> str:
    """The FRESH_*_PORT_VARS arrays of the real opentr.sh, which the libraries parse."""
    text = (REPO / "opentr.sh").read_text(encoding="utf-8")
    blocks = re.findall(r"^FRESH_[A-Z_]*PORT_VARS=\(\n.*?^\)\n", text, re.M | re.S)
    assert blocks, "opentr.sh no longer holds FRESH_*_PORT_VARS"
    return "".join(blocks)


def _write(path: Path, text: str, mode: int = 0o755) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    path.chmod(mode)


def scratch_stage(tmp_path: Path, stage_text: str | None = None) -> Path:
    """Build the scratch repo; ``stage_text`` replaces 60-test.sh (e.g. an older revision)."""
    root = tmp_path / "repo"
    rel = root / "scripts" / "release"
    for name in (
        "criteria-lib.sh",
        "fresh-stack-lib.sh",
        "release-criteria.yaml",
        "test-shards.sh",
    ):
        if (REPO / "scripts" / "release" / name).exists():
            _write(rel / name, (REPO / "scripts" / "release" / name).read_text(encoding="utf-8"))
    stage = stage_text or (REPO / "scripts/release/60-test.sh").read_text(encoding="utf-8")
    # No Postgres listens in a unit test: the one probe that needs a socket answers yes.
    probe = '! (exec 3<>/dev/tcp/127.0.0.1/"$POSTGRES_PORT") 2>/dev/null'
    assert probe in stage, "fixture is stale: the Postgres probe moved"
    _write(rel / "60-test.sh", stage.replace(probe, "false"))
    _write(rel / "tested-legs-lib.sh", _TESTED_LEGS)
    lib = root / "scripts" / "lib"
    for name in (
        "model-cache-dir.sh",
        "fresh-stack-claim.sh",
        "gpu-slots.sh",
        "gpu_slots.py",
        "host_churn.py",
        "port-blocks.sh",
        "port_blocks.py",
    ):
        if (REPO / "scripts" / "lib" / name).exists():
            _write(lib / name, (REPO / "scripts" / "lib" / name).read_text(encoding="utf-8"))
    # gpu_slots.py reads the lazy profile's budget from the shipped profile files.
    profiles = REPO / "engine" / "config" / "profiles"
    for profile in profiles.glob("*.toml"):
        _write(
            root / "engine" / "config" / "profiles" / profile.name,
            profile.read_text(encoding="utf-8"),
            0o644,
        )
    _write(lib / "stack-target.sh", _STACK_TARGET)
    _write(root / "opentr.sh", _PLAIN + "\n" + _fresh_port_tables())
    test = root / "scripts" / "test"
    _write(test / "run-dev-tests.sh", _RUN_DEV_TESTS)
    _write(test / "run-auth-e2e.sh", _PLAIN)
    _write(test / "e2e" / "run-e2e-first-run.sh", _PLAIN)
    _write(test / "e2e" / "run-e2e.sh", 'E2E_SKIP_CEILING="${E2E_SKIP_CEILING:-1}"\n')
    _write(test / "stack-images.py", _STACK_IMAGES)
    _write(
        root / "scripts" / "guards" / "check_shard_coverage.py",
        (REPO / "scripts" / "guards" / "check_shard_coverage.py").read_text(encoding="utf-8"),
    )
    _write(root / ".release" / VERSION / "legs.tsv", "backend\tamd64\tsha256:1\n", 0o644)
    pbin = tmp_path / "pbin"
    _write(pbin / "docker", _DOCKER)
    _write(pbin / "curl", _CURL)
    _write(pbin / "ps", '#!/bin/bash\necho "    1     0 /sbin/init"\n')
    # A unit test never reads the host's GPUs: the slots come from OT_TEST_SHARD_CARDS, and a read
    # that slips through fails here instead of passing on whatever the host reports. STUB_GPUS (the
    # `--query-gpu` rows, `\n` separated) answers for a test that plants the cards itself; no
    # compute app then runs on them. The shebang is load-bearing: Python's subprocess skips a PATH
    # entry that fails with ENOEXEC and runs the next `nvidia-smi`, the host's (the stub used to
    # have none, so gpu_slots.py read the real cards).
    _write(
        pbin / "nvidia-smi",
        "#!/bin/bash\n"
        'if [[ -n "${STUB_GPUS:-}" ]]; then\n'
        '    case "$*" in *query-gpu*) printf "%b\\n" "$STUB_GPUS" ;; esac\n'
        "    exit 0\n"
        "fi\n"
        'echo "nvidia-smi: not available in a unit test" >&2\nexit 9\n',
    )
    (tmp_path / "loadavg").write_text("1.00 1.00 1.00 1/1 1\n")
    return root


def run_stage(
    tmp_path: Path, env: dict[str, str] | None = None, stage_text: str | None = None
) -> tuple[subprocess.CompletedProcess[str], list[str], Path]:
    """Run the scratch stage; returns the process, the call log lines and the scratch root."""
    root = scratch_stage(tmp_path, stage_text)
    calls = tmp_path / "calls.log"
    calls.touch()
    keep = ("HOME", "LANG", "TERM")
    full = {
        **{k: os.environ[k] for k in keep if k in os.environ},
        "PATH": f"{tmp_path / 'pbin'}:{os.path.dirname(shutil.which('python3') or '/usr/bin/python3')}:/usr/bin:/bin",
        "CALLS_LOG": str(calls),
        "RELEASE_TEST_LOADAVG_FILE": str(tmp_path / "loadavg"),
        "FRESH_STACK_CLAIMS_DIR": str(tmp_path / "claims"),
        "RELEASE_TEST_FAST_VOLUMES": "",
        **(env or {}),
    }
    proc = subprocess.run(
        ["bash", "scripts/release/60-test.sh", VERSION],
        cwd=root,
        capture_output=True,
        text=True,
        env=full,
        timeout=300,
        check=False,
    )
    return proc, calls.read_text().splitlines(), root
