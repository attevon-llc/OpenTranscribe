"""A shared model cache that is missing a subdirectory must be REPAIRED, and say so.

WHAT WENT WRONG

`mc_seed_subdir` opened with a bare ``[[ -d "$src" ]] || return 0``. A caller asking for a
subdirectory the source did not have got silence and a `gr_ok "model cache seeded"` line.

MEASURED 2026-09-07, on this host's real shared rehearsal cache
(`/mnt/nvm/opentranscribe-test-runs/.shared-model-cache`): `.seeded-from-live` dated
2026-08-10, **a model subdirectory missing entirely**, while the live cache held its weights.
`test-fresh-install.sh` and `test-lite-mode.sh` both listed it in their `mc_seed_cache` call,
so both silently started with nothing and paid a cold download at first start — over the
network, mid-rehearsal, on the exact path the pre-seeding exists to remove.

Two causes, and fixing either alone leaves the other:

* the silence (`mc_seed_subdir` now warns);
* the repair was PRIVATE to `test-upgrade.sh`, hand-rolled for one subdir alone, inside its
  own reuse branch — so the two scenarios that consume the shared cache could never fix it,
  and the next subdir added would have repeated the story verbatim. It is now
  `mc_topup_from_live`, generalised over a subdir list and called from all three phase-03s.

These tests run the real `lib/model-cache.sh` against real trees on disk. A grep would pass
against a helper that does nothing — which is precisely the state being fixed.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from tests.unit.support._shell_extract import script_text

REPO_ROOT = Path(__file__).resolve().parents[4]
LIB_DIR = REPO_ROOT / "scripts" / "release-tests" / "lib"
MODEL_CACHE_LIB = LIB_DIR / "model-cache.sh"
SCENARIOS = {
    "test-upgrade.sh": REPO_ROOT / "scripts" / "release-tests" / "test-upgrade.sh",
    "test-fresh-install.sh": REPO_ROOT / "scripts" / "release-tests" / "test-fresh-install.sh",
    "test-lite-mode.sh": REPO_ROOT / "scripts" / "release-tests" / "test-lite-mode.sh",
}


_GR_STUBS = (
    'gr_log(){ echo "LOG: $*" >&2; }; gr_ok(){ echo "OK: $*" >&2; }; '
    'gr_warn(){ echo "WARN: $*" >&2; }; '
    'gr_die(){ echo "DIE: $*" >&2; exit 1; }; '
)


def _run_lib(snippet: str) -> subprocess.CompletedProcess[str]:
    script = f"set -uo pipefail\n{_GR_STUBS}\nsource {MODEL_CACHE_LIB}\n{snippet}\n"
    return subprocess.run(
        ["bash", "-c", script], capture_output=True, text=True, timeout=120, check=False
    )


def _populate(root: Path, sub: str, *, files: int = 2) -> Path:
    d = root / sub
    d.mkdir(parents=True, exist_ok=True)
    for i in range(files):
        (d / f"weight{i}.onnx").write_text(f"payload {sub} {i}\n", encoding="utf-8")
    return d


@pytest.mark.unit
def test_a_missing_source_subdir_is_warned_about_not_swallowed(tmp_path: Path) -> None:
    """The silence is the bug: every caller reported a successful seed."""
    live = tmp_path / "live"
    shared = tmp_path / "shared"
    _populate(live, "huggingface")
    shared.mkdir()

    proc = _run_lib(f'mc_seed_subdir "{live}" "{shared}" "engine"')

    assert proc.returncode == 0, proc.stderr
    assert "WARN:" in proc.stderr, (
        f"a subdir the source does not have must be announced — it changes the run's "
        f"duration and its network dependence:\n{proc.stderr}"
    )
    assert "engine" in proc.stderr, proc.stderr


@pytest.mark.unit
def test_topup_fills_an_absent_subdir(tmp_path: Path) -> None:
    live = tmp_path / "live"
    shared = tmp_path / "shared"
    _populate(live, "engine")
    _populate(shared, "huggingface")

    proc = _run_lib(f'mc_topup_from_live "{live}" "{shared}" huggingface engine')

    assert proc.returncode == 0, proc.stderr
    copied = sorted(p.name for p in (shared / "engine").iterdir())
    assert copied == ["weight0.onnx", "weight1.onnx"], f"{copied}\n{proc.stderr}"


@pytest.mark.unit
def test_topup_treats_an_empty_subdir_as_missing(tmp_path: Path) -> None:
    """This is the state that actually occurred, and a `-d` test reports it as present.

    Every caller runs `mkdir -p` over the whole subdir list before seeding, so the shell of a
    never-populated directory always exists. A repair keyed on `[[ -d ]]` would have declared
    the real shared cache healthy on every run for four weeks.
    """
    live = tmp_path / "live"
    shared = tmp_path / "shared"
    _populate(live, "engine")
    (shared / "engine").mkdir(parents=True)

    proc = _run_lib(f'mc_topup_from_live "{live}" "{shared}" engine')

    assert proc.returncode == 0, proc.stderr
    assert (shared / "engine" / "weight0.onnx").is_file(), (
        f"an empty directory is a missing subdir, not a seeded one:\n{proc.stderr}"
    )


@pytest.mark.unit
def test_topup_leaves_an_already_populated_subdir_alone(tmp_path: Path) -> None:
    """Must-stay-clean: a top-up that re-copies everything is a multi-GB no-op every run."""
    live = tmp_path / "live"
    shared = tmp_path / "shared"
    _populate(live, "huggingface")
    _populate(shared, "huggingface")
    existing = shared / "huggingface" / "weight0.onnx"
    existing.write_text("do not overwrite me\n", encoding="utf-8")

    proc = _run_lib(f'mc_topup_from_live "{live}" "{shared}" huggingface')

    assert proc.returncode == 0, proc.stderr
    assert existing.read_text(encoding="utf-8") == "do not overwrite me\n", proc.stderr
    assert "topped up" not in proc.stderr, proc.stderr


@pytest.mark.unit
def test_topup_never_writes_to_the_live_cache(tmp_path: Path) -> None:
    """The live cache is this host's WORKING model directory. It is a read-only source."""
    live = tmp_path / "live"
    shared = tmp_path / "shared"
    _populate(live, "engine")
    shared.mkdir()
    before = {p.name: p.read_text(encoding="utf-8") for p in (live / "engine").iterdir()}

    _run_lib(f'mc_topup_from_live "{live}" "{shared}" engine pyannote')

    after = {p.name: p.read_text(encoding="utf-8") for p in (live / "engine").iterdir()}
    assert after == before, "the live cache must not be modified by a top-up"


@pytest.mark.unit
def test_topped_up_small_engine_files_are_real_copies(tmp_path: Path) -> None:
    """The engine's small files stay real copies on the top-up path too.

    Only >= 1 MiB files are hard-linked (see test_release_engine_cache_links.py); these
    fixtures are tiny, so every one must be its own inode.
    """
    live = tmp_path / "live"
    shared = tmp_path / "shared"
    _populate(live, "engine")
    shared.mkdir()

    proc = _run_lib(f'mc_topup_from_live "{live}" "{shared}" engine')

    assert proc.returncode == 0, proc.stderr
    links = [p.stat().st_nlink for p in (shared / "engine").iterdir()]
    assert links and all(n == 1 for n in links), (
        f"topped-up engine files are multiply linked to the LIVE cache: {links}"
    )


@pytest.mark.unit
def test_a_live_cache_that_does_not_exist_warns_and_does_not_abort(tmp_path: Path) -> None:
    """A checkout with no models/ directory must still be able to run a rehearsal."""
    shared = tmp_path / "shared"
    shared.mkdir()

    proc = _run_lib(f'mc_topup_from_live "{tmp_path}/nope" "{shared}" engine')

    assert proc.returncode == 0, proc.stderr
    assert "WARN:" in proc.stderr, proc.stderr


@pytest.mark.unit
@pytest.mark.parametrize("name", sorted(SCENARIOS))
def test_every_scenario_repairs_the_shared_cache(name: str) -> None:
    """All three phase-03s, so whichever runs FIRST repairs it for the other two.

    Only `test-upgrade.sh` could before, and it is the one scenario that does NOT copy the
    shared cache per-run — so the two that do consumed a cache nothing they ran could fix.
    """
    path = SCENARIOS[name]
    text = script_text(path)

    # test-upgrade.sh repairs it through mc_prepare_shared_cache (its persistent cache's whole
    # lifecycle, which tops up on every reuse; exercised below).
    assert "mc_topup_from_live " in text or "mc_prepare_shared_cache " in text, (
        f"{name} seeds from the shared model cache but can never repair it"
    )
    assert "engine" in text, f"{name} must top up the engine's model sets"


# ── Rehearsal run 2 (2026-12-10): Scenario A started a stack with no engine models ──────────
#
# Three defects, one outcome: the engine registered no recogniser or diarizer, the backend
# refused every file with FAILED_PRECONDITION, and A died after its 1800 s wait.
#   * A took Scenario D's cold cache only when it had `huggingface/`; D is engine-only now, so
#     A never took it.
#   * `mc_live_cache_dir` was `${REPO_ROOT}/models`, and a rehearsal runs from a worktree, which
#     has no `models/`: A and C could not top up the shared cache, B (an absolute literal) could.
#   * Nothing checked the engine models before `start`.


def _git(*args: str, cwd: Path) -> None:
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True)


@pytest.mark.unit
def test_live_cache_dir_from_a_worktree_is_the_main_checkout(tmp_path: Path) -> None:
    main = tmp_path / "main"
    main.mkdir()
    _git("init", "-q", cwd=main)
    _git(
        "-c",
        "user.email=t@t",
        "-c",
        "user.name=t",
        "commit",
        "-q",
        "--allow-empty",
        "-m",
        "x",
        cwd=main,
    )
    worktree = main / ".claude" / "worktrees" / "lane"
    _git("worktree", "add", "-q", "--detach", str(worktree), cwd=main)

    proc = _run_lib(f'unset MC_LIVE_CACHE_DIR; REPO_ROOT="{worktree}" mc_live_cache_dir')

    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip() == f"{main.resolve()}/models", (
        "a worktree has no models/ of its own; the live cache is the MAIN checkout's"
    )


@pytest.mark.unit
def test_live_cache_dir_from_the_main_checkout_is_its_own_models(tmp_path: Path) -> None:
    main = tmp_path / "main"
    main.mkdir()
    _git("init", "-q", cwd=main)

    proc = _run_lib(f'unset MC_LIVE_CACHE_DIR; REPO_ROOT="{main}" mc_live_cache_dir')

    assert proc.stdout.strip() == f"{main.resolve()}/models", proc.stderr


@pytest.mark.unit
@pytest.mark.parametrize("name", sorted(SCENARIOS))
def test_every_scenario_resolves_the_live_cache_through_the_helper(name: str) -> None:
    text = script_text(SCENARIOS[name])

    assert "/mnt/nvm/repos/transcribe-app/models" not in text, (
        f"{name} hardcodes one host's live cache instead of calling mc_live_cache_dir"
    )
    assert "$(mc_live_cache_dir)" in text or "mc_prepare_shared_cache " in text, (
        f"{name} must top up from mc_live_cache_dir"
    )


def _cold_cache(root: Path, *, marker: bool) -> Path:
    cache = root / "cache"
    (cache / "nltk_data" / "tokenizers" / "punkt_tab").mkdir(parents=True)
    (cache / "engine").mkdir(parents=True)
    if marker:
        (cache / "engine" / "engine-provision.json").write_text('{"sets": {}}', encoding="utf-8")
    return cache


@pytest.mark.unit
def test_a_verified_cold_cache_without_huggingface_is_usable(tmp_path: Path) -> None:
    """D provisions engine + punkt_tab only; that is a complete cold cache."""
    cache = _cold_cache(tmp_path, marker=True)

    proc = _run_lib(f'mc_cold_seed_usable "{cache}" && echo USABLE')

    assert proc.stdout.strip() == "USABLE", proc.stderr


@pytest.mark.unit
def test_a_cold_cache_with_no_verify_marker_is_not_usable(tmp_path: Path) -> None:
    cache = _cold_cache(tmp_path, marker=False)

    proc = _run_lib(f'mc_cold_seed_usable "{cache}" && echo USABLE || echo REFUSED')

    assert proc.stdout.strip() == "REFUSED", proc.stderr


@pytest.mark.unit
def test_fresh_install_takes_the_cold_seed_by_its_engine_marker() -> None:
    text = SCENARIOS["test-fresh-install.sh"].read_text(encoding="utf-8")

    assert 'mc_cold_seed_usable "$OT_COLD_CACHE_SEED"' in text, (
        "Scenario A must decide whether D's cache is usable by D's own output"
    )
    assert "OT_COLD_CACHE_SEED}/huggingface" not in text, (
        "D's cache has no huggingface/; keying on it made A ignore D every time"
    )


_TINY_MANIFEST = """schema = 1

[sets.diar]
revision = "r1"
dir = "speakrs"

[[sets.diar.files]]
name = "w.bin"
size = 4
"""


def _require(tmp_path: Path, cache: Path) -> subprocess.CompletedProcess[str]:
    manifest = tmp_path / "manifest.toml"
    manifest.write_text(_TINY_MANIFEST, encoding="utf-8")
    return _run_lib(
        f'REPO_ROOT="{REPO_ROOT}" MC_ENGINE_MANIFEST="{manifest}" '
        f'mc_require_engine_models "{cache}"; echo "REACHED rc=$?"'
    )


@pytest.mark.unit
def test_require_engine_models_dies_on_an_unprovisioned_cache(tmp_path: Path) -> None:
    cache = tmp_path / "models"
    (cache / "engine").mkdir(parents=True)

    proc = _require(tmp_path, cache)

    assert proc.returncode == 1 and "REACHED" not in proc.stdout, proc.stdout + proc.stderr
    assert "DIE:" in proc.stderr and "not provisioned" in proc.stderr, proc.stderr
    assert "engine-provision.json" in proc.stderr, "the oracle's finding must reach the operator"


@pytest.mark.unit
def test_require_engine_models_passes_a_verified_cache(tmp_path: Path) -> None:
    cache = tmp_path / "models"
    _provisioned(cache)

    proc = _require(tmp_path, cache)

    assert "REACHED rc=0" in proc.stdout, proc.stdout + proc.stderr


@pytest.mark.unit
@pytest.mark.parametrize("name", sorted(SCENARIOS))
def test_every_scenario_checks_engine_models_before_starting(name: str) -> None:
    text = script_text(SCENARIOS[name])
    assert "mc_require_engine_models " in text or "mc_prepare_shared_cache " in text, (
        f"{name} must fail fast on unprovisioned engine models, not after its transcription wait"
    )


def _provisioned(cache: Path) -> None:
    sets = cache / "engine" / "speakrs" / "r1"
    sets.mkdir(parents=True)
    (sets / "w.bin").write_bytes(b"1234")
    (cache / "engine" / "engine-provision.json").write_text(
        '{"sets": {"diar": {"revision": "r1"}}}', encoding="utf-8"
    )


def _prepare(tmp_path: Path, live: Path, shared: Path) -> subprocess.CompletedProcess[str]:
    manifest = tmp_path / "manifest.toml"
    manifest.write_text(_TINY_MANIFEST, encoding="utf-8")
    return _run_lib(
        f'REPO_ROOT="{REPO_ROOT}" MC_ENGINE_MANIFEST="{manifest}" MC_LIVE_CACHE_DIR="{live}" '
        f'mc_prepare_shared_cache "{shared}"; echo "REACHED rc=$?"'
    )


@pytest.mark.unit
def test_prepare_shared_cache_seeds_once_then_requires_engine_models(tmp_path: Path) -> None:
    live = tmp_path / "live"
    _populate(live, "huggingface")
    _provisioned(live)
    shared = tmp_path / "shared"

    proc = _prepare(tmp_path, live, shared)

    assert "REACHED rc=0" in proc.stdout, proc.stdout + proc.stderr
    assert (shared / ".seeded-from-live").is_file()
    assert (shared / "engine" / "speakrs" / "r1" / "w.bin").read_bytes() == b"1234"


@pytest.mark.unit
def test_prepare_shared_cache_tops_up_a_reused_cache(tmp_path: Path) -> None:
    live = tmp_path / "live"
    _provisioned(live)
    shared = tmp_path / "shared"
    _populate(shared, "huggingface")
    (shared / ".seeded-from-live").touch()

    proc = _prepare(tmp_path, live, shared)

    assert "REACHED rc=0" in proc.stdout, proc.stdout + proc.stderr
    assert (shared / "engine" / "engine-provision.json").is_file(), proc.stderr


@pytest.mark.unit
def test_prepare_shared_cache_dies_when_neither_side_has_engine_models(tmp_path: Path) -> None:
    live = tmp_path / "live"
    _populate(live, "huggingface")
    shared = tmp_path / "shared"

    proc = _prepare(tmp_path, live, shared)

    assert proc.returncode == 1 and "REACHED" not in proc.stdout, proc.stdout + proc.stderr
    assert "not provisioned" in proc.stderr, proc.stderr


# ── Pre-flight R4 (2026-12-21): two upgrade legs start on the same scheduler tick ──────────────
#
# rh-B-stock and rh-B-v0.6.0 have the same dependencies, so both ran mc_prepare_shared_cache on an
# unseeded cache at once: two seeds into one tree, and one leg's remove-then-copy of
# engine-provision.json could hide the marker from the other leg's verify. The writers now hold the
# cache's lock. A `cp` that takes a second and notes when another copy is already running makes the
# overlap certain without the lock and impossible with it.

_SLOW_CP = """#!/bin/bash
if mkdir "$CP_BUSY" 2>/dev/null; then mine=1; else mine=0; echo overlap >> "$CP_LOG"; fi
sleep 1
/bin/cp "$@"; rc=$?
[ "$mine" = 1 ] && rmdir "$CP_BUSY"
exit "$rc"
"""


@pytest.mark.unit
def test_two_legs_preparing_one_shared_cache_at_once_do_not_seed_it_together(
    tmp_path: Path,
) -> None:
    live = tmp_path / "live"
    _populate(live, "huggingface")
    _provisioned(live)
    shared = tmp_path / "shared"
    manifest = tmp_path / "manifest.toml"
    manifest.write_text(_TINY_MANIFEST, encoding="utf-8")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "cp").write_text(_SLOW_CP)
    (bin_dir / "cp").chmod(0o755)
    env = {
        "PATH": f"{bin_dir}:/usr/bin:/bin",
        "HOME": str(tmp_path),
        "CP_BUSY": str(tmp_path / "cp.busy"),
        "CP_LOG": str(tmp_path / "cp.log"),
    }
    script = (
        f"set -uo pipefail\n{_GR_STUBS}\nsource {MODEL_CACHE_LIB}\n"
        f'REPO_ROOT="{REPO_ROOT}" MC_ENGINE_MANIFEST="{manifest}" MC_LIVE_CACHE_DIR="{live}" '
        f'mc_prepare_shared_cache "{shared}"; echo "REACHED rc=$?"\n'
    )
    legs = [
        subprocess.Popen(
            ["bash", "-c", script],
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        for _ in range(2)
    ]
    outs = [leg.communicate(timeout=120) for leg in legs]

    for stdout, stderr in outs:
        assert "REACHED rc=0" in stdout, stdout + stderr
    assert not (tmp_path / "cp.log").exists(), "two legs wrote the shared cache at the same time"
    assert (shared / "engine" / "engine-provision.json").is_file()
    assert (shared / ".seeded-from-live").is_file()


def _marker_went_missing(tmp_path: Path, lib: Path) -> tuple[bool, str]:
    """Re-seed an engine tree whose marker exists while a reader watches it; True if it vanished."""
    src = tmp_path / "src"
    _provisioned(src)
    (src / "engine" / "engine-provision.json").write_text("new", encoding="utf-8")
    dst = tmp_path / "dst"
    _provisioned(dst)
    marker = dst / "engine" / "engine-provision.json"
    marker.write_text("old", encoding="utf-8")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    (bin_dir / "cp").write_text(_SLOW_CP)
    (bin_dir / "cp").chmod(0o755)
    env = {
        "PATH": f"{bin_dir}:/usr/bin:/bin",
        "CP_BUSY": str(tmp_path / "cp.busy"),
        "CP_LOG": str(tmp_path / "cp.log"),
    }
    script = (
        f"set -uo pipefail\n{_GR_STUBS}\nsource {lib}\n"
        f'mc_seed_split_subdir "{src}/engine" "{dst}/engine"\n'
    )
    seed = subprocess.Popen(["bash", "-c", script], env=env, text=True, stderr=subprocess.PIPE)
    missing = False
    while seed.poll() is None:
        missing = missing or not marker.is_file()
    _, stderr = seed.communicate(timeout=60)
    assert marker.read_text(encoding="utf-8") == "new", stderr
    return missing, stderr


@pytest.mark.unit
def test_a_reseeded_marker_is_replaced_in_one_step(tmp_path: Path) -> None:
    """A stack or verify reading the shared cache must never find engine-provision.json missing."""
    missing, stderr = _marker_went_missing(tmp_path, MODEL_CACHE_LIB)
    assert not missing, f"engine-provision.json was missing while it was re-copied: {stderr}"
    assert not list((tmp_path / "dst" / "engine").glob(".mc-publish.*")), "staging left behind"
