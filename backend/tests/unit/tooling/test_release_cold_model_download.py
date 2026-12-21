"""Rehearsal Scenario D — model provisioning from a cold cache — must be able to FAIL.

THE BUG IT EXISTS FOR

v0.6.0 shipped `scripts/ops/download-models.py` with a `pyannote` group that exits 1 from an
empty cache on every host, CPU and GPU. Every release gate passed: the rehearsal installs
unattended, which skips the download, then seeds a warm cache. v0.8.0 provisions engine-only
(`scripts/ops/download-models.sh`: `ot-engine models pull | convert | export-whisper | verify` for
every set of `engine/models/manifest.toml`, plus the punkt_tab data), and the same hole would open
again if nothing ran that script from an empty cache.

WHAT IS TESTED HERE (no docker, no network)

* the oracle, `scripts/release-tests/lib/cold-model-download.py`, driven as bash drives it
  (subprocess): the per-unit artifact check against real directory trees built from the shipped
  manifest (wrong sizes, a missing converted output, a missing native export, a stale marker,
  a missing punkt_tab), and the verdict mapping;
* that the scenario runs the shipped script CPU-only against versioned images, with no token;
* the REAL `65-rehearse.sh` in a scratch tree: Scenario D's evidence decides its three
  criteria AND the stage's exit code, and only a passing D hands its cache to Scenario A;
* the scenario itself against a fake docker that behaves like the engine image (it writes what
  pull, convert, export-whisper and verify write), including a hung run.

The live leg (the real images, real downloads) is the scenario itself.
"""

from __future__ import annotations

import importlib.util
import json
import shutil
import subprocess
import sys
import tomllib
from collections.abc import Callable
from pathlib import Path
from types import ModuleType

import pytest
import yaml

pytestmark = pytest.mark.unit

REPO_ROOT = Path(__file__).resolve().parents[4]
ORACLE = REPO_ROOT / "scripts" / "release-tests" / "lib" / "cold-model-download.py"
SCENARIO = REPO_ROOT / "scripts" / "release-tests" / "test-cold-model-download.sh"
MANIFEST = REPO_ROOT / "engine" / "models" / "manifest.toml"
REHEARSE_SH = REPO_ROOT / "scripts" / "release" / "65-rehearse.sh"
CRITERIA_LIB_SH = REPO_ROOT / "scripts" / "release" / "criteria-lib.sh"
CRITERIA_YAML = REPO_ROOT / "scripts" / "release" / "release-criteria.yaml"

COLD_CRITERIA = (
    "cold-cache-model-download",
    "cold-cache-weights-present",
)

#: A provisioning run that failed (rc 1) and logged three error lines.
FAILED_RUN_TSV = "provision\t1\t47\t3\n"
CLEAN_RUN_TSV = "provision\t0\t612\t0\n"


def _oracle_module() -> ModuleType:
    spec = importlib.util.spec_from_file_location("cold_model_download", ORACLE)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _oracle(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(ORACLE), *args], capture_output=True, text=True, timeout=60
    )


def _manifest() -> dict:
    return tomllib.loads(MANIFEST.read_text())


# ─── artifact verification against real trees ──────────────────────────────


def _sparse(path: Path, size: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("wb") as handle:
        handle.truncate(size)


def _default_set_names(manifest: dict) -> list[str]:
    """The sets `ot-engine models list` names: not optional and no acceptance table."""
    return [
        name
        for name, model_set in manifest["sets"].items()
        if not model_set.get("optional") and "acceptance" not in model_set
    ]


def _provision_engine(cache: Path, manifest: dict, only: list[str] | None = None) -> None:
    """What pull, convert, export-whisper and verify leave under <cache>/engine.

    ``only`` names the sets a run provisioned; none means every set of the manifest.
    """
    root = cache / "engine"
    marker: dict = {"schema": 1, "sets": {}}
    for name, model_set in manifest["sets"].items():
        if only is not None and name not in only:
            continue
        directory = root / model_set["dir"] / model_set["revision"]
        for entry in [*model_set["files"], *model_set.get("converted", [])]:
            _sparse(directory / entry["name"], entry["size"])
        marker["sets"][name] = {
            "revision": model_set["revision"],
            "manifest_digest": "d",
            "verified_at": 1,
            "files": {},
        }
        if name.endswith("-native"):
            layout = root / "whisper-native" / name.removesuffix("-native") / model_set["revision"]
            for part in ("manifest.json", "weights.safetensors", "tokenizer.json"):
                _sparse(layout / part, 8)
    (root / "engine-provision.json").write_text(json.dumps(marker))


def _complete_cache(root: Path, only: list[str] | None = None) -> Path:
    oracle = _oracle_module()
    cache = root / "cache"
    _provision_engine(cache, _manifest(), only)
    for res in oracle.NLTK_RESOURCES:
        d = cache / "nltk_data" / res
        d.mkdir(parents=True)
        (d / "data.txt").write_text("x")
    return cache


def _verify(cache: Path, units: list[str], optional_sets: str = "") -> tuple[int, dict]:
    proc = _oracle(
        "verify",
        "--cache",
        str(cache),
        "--manifest",
        str(MANIFEST),
        "--units",
        ",".join(units),
        "--optional-sets",
        optional_sets,
    )
    rows = {}
    for line in proc.stdout.splitlines():
        unit, verdict, detail = line.split("\t")
        rows[unit] = (verdict, detail)
    return proc.returncode, rows


def test_a_complete_cache_passes_every_unit(tmp_path: Path) -> None:
    rc, rows = _verify(_complete_cache(tmp_path), ["engine", "nltk"])
    assert rc == 0, rows
    assert {v for v, _ in rows.values()} == {"pass"}


def test_a_default_install_is_checked_for_exactly_the_sets_it_provisions(tmp_path: Path) -> None:
    manifest = _manifest()
    default = _default_set_names(manifest)
    left_out = sorted(set(manifest["sets"]) - set(default))
    assert "whisper-tiny-native" in left_out, "an optional set is not provisioned by default"
    assert "nemotron-speech-streaming-en-0_6b" in left_out, "a licensed set is not either"
    rc, rows = _verify(_complete_cache(tmp_path, only=default), ["engine", "nltk"])
    assert rc == 0, rows
    assert rows["engine"] == ("pass", "")


def test_a_set_named_in_the_optional_sets_variable_is_checked_too(tmp_path: Path) -> None:
    default = _default_set_names(_manifest())
    cache = _complete_cache(tmp_path, only=default)
    rc, rows = _verify(cache, ["engine"], optional_sets="whisper-tiny-native")
    assert rc == 1, rows
    assert "whisper-tiny-native" in rows["engine"][1], rows
    assert "whisper-base-native" not in rows["engine"][1], "only the named set is demanded"
    named = _complete_cache(tmp_path / "named", only=[*default, "whisper-tiny-native"])
    rc, rows = _verify(named, ["engine"], optional_sets="whisper-tiny-native")
    assert rc == 0, rows


def test_all_demands_every_optional_and_licensed_set(tmp_path: Path) -> None:
    manifest = _manifest()
    default = _default_set_names(manifest)
    rc, rows = _verify(_complete_cache(tmp_path, only=default), ["engine"], optional_sets="all")
    assert rc == 1, rows
    for name in sorted(set(manifest["sets"]) - set(default)):
        assert name in rows["engine"][1], (name, rows)
    rc, rows = _verify(_complete_cache(tmp_path / "all"), ["engine"], optional_sets="all")
    assert rc == 0, rows


def test_the_oracle_knows_exactly_the_units_the_scenario_checks() -> None:
    oracle = _oracle_module()
    assert set(oracle.KNOWN_UNITS) == {"engine", "nltk"}
    assert "--units engine,nltk" in SCENARIO.read_text()


def _first_set(manifest: dict, suffix: str = "") -> tuple[str, dict]:
    """The first set a default install provisions whose name ends in ``suffix``."""
    default = _default_set_names(manifest)
    return next((n, s) for n, s in manifest["sets"].items() if n in default and n.endswith(suffix))


def _truncate_a_pulled_file(cache: Path) -> None:
    name, model_set = _first_set(_manifest())
    path = (
        cache / "engine" / model_set["dir"] / model_set["revision"] / model_set["files"][0]["name"]
    )
    path.write_bytes(b"cut short")


def _remove_the_converted_output(cache: Path) -> None:
    gliner = _manifest()["sets"]["gliner-pii"]
    (cache / "engine" / "gliner-pii" / gliner["revision"] / "model.safetensors").unlink()


def _remove_the_native_export(cache: Path) -> None:
    name, model_set = _first_set(_manifest(), "-native")
    layout = cache / "engine" / "whisper-native" / name.removesuffix("-native")
    shutil.rmtree(layout)


def _stale_marker(cache: Path) -> None:
    marker_path = cache / "engine" / "engine-provision.json"
    marker = json.loads(marker_path.read_text())
    marker["sets"]["diar"]["revision"] = "0" * 40
    marker_path.write_text(json.dumps(marker))


DAMAGE: dict[str, tuple[str, Callable[[Path], None], str]] = {
    "pulled-file-wrong-size": ("engine", _truncate_a_pulled_file, "not the pinned size"),
    "converted-output-missing": ("engine", _remove_the_converted_output, "model.safetensors"),
    "native-export-missing": ("engine", _remove_the_native_export, "exported layout lacks"),
    "marker-at-another-revision": ("engine", _stale_marker, "no verified marker entry"),
    "marker-missing": (
        "engine",
        lambda c: (c / "engine" / "engine-provision.json").unlink(),
        "nothing was verified",
    ),
    "nltk-missing": (
        "nltk",
        lambda c: shutil.rmtree(c / "nltk_data/tokenizers/punkt_tab"),
        "punkt_tab missing",
    ),
}


@pytest.mark.parametrize("case", sorted(DAMAGE))
def test_each_kind_of_damage_fails_exactly_its_own_unit(tmp_path: Path, case: str) -> None:
    unit, damage, needle = DAMAGE[case]
    cache = _complete_cache(tmp_path)
    damage(cache)
    rc, rows = _verify(cache, ["engine", "nltk"])
    assert rc == 1, rows
    assert rows[unit][0] == "fail", rows[unit]
    assert needle in rows[unit][1], rows[unit]
    others = {u: v for u, (v, _) in rows.items() if u != unit}
    assert set(others.values()) == {"pass"}, f"damage to {unit} leaked into {others}"


def test_the_gliner_conversion_is_part_of_what_the_oracle_demands() -> None:
    gliner = _manifest()["sets"]["gliner-pii"]
    assert [c["name"] for c in gliner["converted"]] == ["model.safetensors"]


def test_verify_cannot_check_a_missing_cache_manifest_or_unknown_unit(tmp_path: Path) -> None:
    missing = _oracle(
        "verify", "--cache", str(tmp_path / "nope"), "--manifest", str(MANIFEST), "--units", "nltk"
    )
    assert missing.returncode == 3
    cache = _complete_cache(tmp_path)
    no_manifest = _oracle(
        "verify", "--cache", str(cache), "--manifest", str(tmp_path / "x.toml"), "--units", "nltk"
    )
    assert no_manifest.returncode == 3
    rc, rows = _verify(cache, ["nltk", "brand-new-unit"])
    assert rc == 3
    assert rows["brand-new-unit"][0] == "fail"


# ─── verdict mapping ────────────────────────────────────────────────────────


def _evidence(root: Path, *, groups_tsv: str | None, provenance: str = "verified img") -> Path:
    root.mkdir(parents=True, exist_ok=True)
    (root / "provenance.txt").write_text(provenance + "\n")
    if groups_tsv is not None:
        (root / "groups.tsv").write_text(groups_tsv)
    return root


def _outcome(root: Path, criterion: str) -> tuple[str, str]:
    proc = _oracle("outcome", "--root", str(root), "--criterion", criterion)
    assert proc.returncode == 0, proc.stderr
    verdict, detail = proc.stdout.rstrip("\n").split("\t", 1)
    return verdict, detail


def test_a_failed_run_is_a_failure_that_names_it(tmp_path: Path) -> None:
    verdict, detail = _outcome(_evidence(tmp_path / "d", groups_tsv=FAILED_RUN_TSV), "download")
    assert verdict == "fail"
    assert "provision(rc=1, 3 error line(s))" in detail


def test_a_clean_run_on_verified_images_passes(tmp_path: Path) -> None:
    assert _outcome(_evidence(tmp_path / "d", groups_tsv=CLEAN_RUN_TSV), "download")[0] == "pass"


def test_a_run_that_exits_zero_with_errors_logged_fails(tmp_path: Path) -> None:
    logged = "provision\t0\t612\t2\n"
    verdict, detail = _outcome(_evidence(tmp_path / "d", groups_tsv=logged), "download")
    assert verdict == "fail"
    assert "provision(rc=0, 2 error line(s))" in detail


def test_a_run_that_never_reported_is_not_measured(tmp_path: Path) -> None:
    verdict, detail = _outcome(_evidence(tmp_path / "d", groups_tsv="other\t0\t3\t0\n"), "download")
    assert verdict == "not-measured"
    assert "provision" in detail


def test_weights_pass_only_when_both_units_were_checked(tmp_path: Path) -> None:
    root = _evidence(tmp_path / "d", groups_tsv=None)
    (root / "artifacts.tsv").write_text("engine\tpass\t\n")
    verdict, detail = _outcome(root, "weights")
    assert verdict == "not-measured" and "nltk" in detail
    (root / "artifacts.tsv").write_text("engine\tpass\t\nnltk\tpass\t\n")
    assert _outcome(root, "weights")[0] == "pass"
    (root / "artifacts.tsv").write_text("engine\tfail\tgliner-pii: missing\nnltk\tpass\t\n")
    assert _outcome(root, "weights") == ("fail", "engine: gliner-pii: missing")


def test_an_unverified_image_can_fail_but_never_pass(tmp_path: Path) -> None:
    unverified = "UNVERIFIED (image override): davidamacey/x:v0.8.0"
    passing = _evidence(tmp_path / "a", groups_tsv=CLEAN_RUN_TSV, provenance=unverified)
    failing = _evidence(tmp_path / "b", groups_tsv=FAILED_RUN_TSV, provenance=unverified)
    assert _outcome(passing, "download")[0] == "not-measured"
    assert _outcome(failing, "download")[0] == "fail"


@pytest.mark.parametrize("criterion", ["download", "weights"])
def test_missing_or_empty_evidence_is_not_measured(tmp_path: Path, criterion: str) -> None:
    root = _evidence(tmp_path / "d", groups_tsv=None)
    assert _outcome(root, criterion)[0] == "not-measured"
    name = {"download": "groups.tsv", "weights": "artifacts.tsv"}
    (root / name[criterion]).write_text("")
    assert _outcome(root, criterion)[0] == "not-measured"


def test_the_scenario_runs_the_shipped_script_cpu_only_against_versioned_images() -> None:
    code = "\n".join(line.split("#", 1)[0] for line in SCENARIO.read_text().splitlines())
    assert 'bash "$DOWNLOADER_SH" "$CACHE"' in code, "Scenario D must run download-models.sh itself"
    assert 'PATH="$SHIM_DIR:$PATH"' in code, "containers go through the labelling shim"
    assert "--gpus" not in code, "Scenario D must never request a GPU"
    assert "HUGGINGFACE_TOKEN" not in code, "the engine's sets are ungated: no token is passed"
    assert "opentranscribe-backend:${LOCAL_IMAGE_TAG}" in code
    assert "opentranscribe-engine:${LOCAL_IMAGE_TAG}" in code
    assert ":latest" not in code


def test_the_scenario_checks_the_manifest_the_engine_image_embeds() -> None:
    code = SCENARIO.read_text()
    assert 'MANIFEST="$REPO_ROOT/engine/models/manifest.toml"' in code
    assert '--manifest "$MANIFEST" --units engine,nltk' in code
    assert '--optional-sets "${OT_ENGINE_OPTIONAL_SETS:-}"' in code, (
        "the oracle must be told which optional sets the provisioning run was asked for"
    )


def test_rehearse_declares_and_records_every_scenario_d_criterion() -> None:
    doc = yaml.safe_load(CRITERIA_YAML.read_text())
    declared = {c["id"]: c["severity"] for c in doc["stages"]["rehearse"]["criteria"]}
    for cid in COLD_CRITERIA:
        assert declared.get(cid) == "blocking", (cid, declared)
    code = REHEARSE_SH.read_text()
    # D runs before the serial loop that starts Scenario A (rehearse-scenarios.sh orders D first).
    assert code.index("# --- BEGIN cold-cache-scenario ---") < code.index(
        'rh_run_scenario "$scenario_id"'
    )


# ─── the REAL 65-rehearse.sh, in a scratch tree ─────────────────────────────


#: `docker version` answers amd64, so Scenario H's image lookup matches legs.tsv.
_DOCKER_VERSION_STUB = '#!/bin/bash\n[ "$1" = version ] && echo amd64\nexit 0\n'


def copy_rehearse_support(repo: Path) -> None:
    """Copy the real helper files 65-rehearse.sh sources into a scratch repo."""
    real = REPO_ROOT
    for rel in (
        "scripts/lib/stock-port-owners.sh",
        "scripts/lib/fresh-stack-claim.sh",
        "scripts/lib/port-blocks.sh",
        "scripts/lib/port_blocks.py",
        "scripts/lib/gpu_slots.py",
        "scripts/release/rehearse-scenarios.sh",
        "scripts/release-tests/lib/scenario-names.sh",
        "scripts/release-tests/lib/footprint-row.sh",
        "scripts/release-tests/lib/main-checkout.sh",
        "deploy/helm/tests/lib/release-images.sh",
    ):
        dest = repo / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(real / rel, dest)
    # The stage's host-residue check (RH-1) runs the real guardrails against the real daemon; these
    # scratch trees fake docker with a catch-all, so they get a clean-host stand-in. The check itself
    # is driven against a stateful fake daemon in test_rehearse_stage_preflight.py.
    preflight = repo / "scripts/release-tests/rehearse-preflight.sh"
    preflight.write_text("#!/bin/bash\nexit 0\n")
    preflight.chmod(0o755)


def seed_rehearse_evidence(repo: Path, version: str) -> None:
    """Stand in for what the build stage and Scenarios A and H leave behind.

    65-rehearse.sh reads a footprint record per footprint for THIS commit (written by Scenario A)
    and the build stage's legs.tsv plus the two Scenario H installers. The scenario stubs here
    write none of them, so the criteria added for footprints and the Helm chart would fail.
    """
    release = repo / ".release" / version
    release.mkdir(parents=True, exist_ok=True)
    commit = subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "--short", "HEAD"],
        capture_output=True,
        text=True,
        check=False,
    ).stdout.strip()
    rows = ["footprint\tcontainers\tidle_mem_mb\tclip_seconds\tcommit"]
    rows += [f"{fp}\t3\t100\t5\t{commit}" for fp in ("tiny", "small", "standard")]
    (release / "footprints.tsv").write_text("\n".join(rows) + "\n")
    (release / "legs.tsv").write_text(
        "".join(
            f"{c}\tcap\tlinux/amd64\tlocal/{c}:{version}\n"
            for c in ("backend", "engine", "frontend")
        )
    )
    helm = repo / "deploy" / "helm" / "tests"
    helm.mkdir(parents=True, exist_ok=True)
    for name in ("install-cpu.sh", "install-gpu.sh"):
        (helm / name).write_text("#!/bin/bash\nexit 0\n")
        (helm / name).chmod(0o755)


def _scratch(tmp_path: Path, cold_body: str) -> tuple[Path, Path]:
    repo = tmp_path / "repo"
    release_dir = repo / "scripts" / "release"
    tests_dir = repo / "scripts" / "release-tests"
    (tests_dir / "lib").mkdir(parents=True)
    release_dir.mkdir(parents=True)
    shutil.copy(REHEARSE_SH, release_dir / "65-rehearse.sh")
    shutil.copy(CRITERIA_LIB_SH, release_dir / "criteria-lib.sh")
    shutil.copy(CRITERIA_LIB_SH.with_name("live-stack-lib.sh"), release_dir / "live-stack-lib.sh")
    shutil.copy(
        CRITERIA_LIB_SH.with_name("rehearse-local-source.sh"),
        release_dir / "rehearse-local-source.sh",
    )
    shutil.copy(CRITERIA_YAML, release_dir / "release-criteria.yaml")
    shutil.copy(ORACLE, tests_dir / "lib" / "cold-model-download.py")
    shutil.copy(ORACLE.with_name("test-runs-dir.sh"), tests_dir / "lib" / "test-runs-dir.sh")
    copy_rehearse_support(repo)
    seed_rehearse_evidence(repo, "v9.9.9")
    markers = tmp_path / "markers"
    markers.mkdir()
    (tests_dir / "test-lite-mode.sh").write_text("#!/bin/bash\nexit 0\n")
    (tests_dir / "test-offline-install.sh").write_text("#!/bin/bash\nexit 0\n")
    # Like the real one, it names its source releases for --list-sources (65-rehearse.sh runs one
    # Scenario B per source: no source listed is a B that was not measured).
    (tests_dir / "test-upgrade.sh").write_text(
        '#!/bin/bash\ncase " $* " in *" --list-sources "*) echo v9.9.8 ;; esac\nexit 0\n'
    )
    (tests_dir / "test-fresh-install.sh").write_text(
        f'#!/bin/bash\necho "seed=${{OT_COLD_CACHE_SEED:-}} args=$*" >> {markers}/fresh.log\nexit 0\n'
    )
    (tests_dir / "test-cold-model-download.sh").write_text(
        f'#!/bin/bash\necho "ran $*" >> {markers}/cold.log\n{cold_body}\n'
    )
    for script in tests_dir.glob("*.sh"):
        script.chmod(0o755)
    (release_dir / "65-rehearse.sh").chmod(0o755)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "docker").write_text(_DOCKER_VERSION_STUB)
    (bin_dir / "docker").chmod(0o755)
    return repo, markers


def _rehearse(repo: Path, env_extra: dict[str, str] | None = None) -> tuple[int, dict, str]:
    env = {
        "PATH": f"{repo.parent / 'bin'}:/usr/bin:/bin",
        "OT_TEST_RUNS_DIR": str(repo.parent / "test-runs"),
        "RELEASE_VERSION": "v9.9.9",
        "JSON_OUT": "true",
        "TO_BRANCH": "master",
        "OT_HELM_GPU_UUID": "GPU-test",
        "COLD_CACHE_ROOT": str(repo.parent / "coldcache"),
        # Scenario O builds its package from a provisioned cache; these runs are about D, not O.
        "OFFLINE_MODEL_CACHE_SOURCE": str(repo.parent / "offline-cache"),
        **(env_extra or {}),
    }
    proc = subprocess.run(
        [str(repo / "scripts/release/65-rehearse.sh"), "v9.9.9"],
        cwd=repo,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )
    payload = json.loads(proc.stdout.strip().splitlines()[-1])
    return proc.returncode, {c["id"]: c for c in payload["criteria"]}, proc.stderr


_WRITE_EVIDENCE = """
mkdir -p "$TEST_ROOT"
printf 'provision\\t{run_rc}\\t1\\t0\\n' > "$TEST_ROOT/groups.tsv"
printf 'engine\\tpass\\t\\nnltk\\tpass\\t\\n' > "$TEST_ROOT/artifacts.tsv"
echo "verified img" > "$TEST_ROOT/provenance.txt"
exit {rc}
"""


def test_a_failing_run_fails_the_stage_even_when_the_scenario_exits_zero(
    tmp_path: Path,
) -> None:
    repo, markers = _scratch(tmp_path, _WRITE_EVIDENCE.format(run_rc=1, rc=0))
    rc, criteria, stderr = _rehearse(repo)
    assert rc == 1, stderr
    assert criteria["cold-cache-model-download"]["outcome"] == "fail"
    assert "provision(rc=1)" in criteria["cold-cache-model-download"]["detail"]
    assert criteria["cold-cache-model-download"]["severity"] == "blocking"
    assert (markers / "fresh.log").read_text().startswith("seed= "), (
        "a failed cold download must not be handed to Scenario A as its model cache"
    )


def test_a_passing_cold_download_seeds_scenario_a(tmp_path: Path) -> None:
    repo, markers = _scratch(tmp_path, _WRITE_EVIDENCE.format(run_rc=0, rc=0))
    rc, criteria, stderr = _rehearse(repo)
    assert rc == 0, stderr
    assert {criteria[c]["outcome"] for c in COLD_CRITERIA} == {"pass"}
    seed = str(tmp_path / "coldcache" / "cache")
    assert f"seed={seed} " in (markers / "fresh.log").read_text()
    assert (markers / "cold.log").read_text().strip() == "ran --yes"


def test_a_scenario_that_measured_nothing_is_a_precondition_not_a_pass(tmp_path: Path) -> None:
    repo, _ = _scratch(tmp_path, "exit 0")
    rc, criteria, stderr = _rehearse(repo)
    assert rc == 3, stderr
    assert {criteria[c]["outcome"] for c in COLD_CRITERIA} == {"not-measured"}
    assert {criteria[c]["status"] for c in COLD_CRITERIA} == {"fail"}


_WEIGHTS_FAIL = _WRITE_EVIDENCE.replace(
    "printf 'engine\\tpass\\t\\nnltk\\tpass\\t\\n'",
    "printf 'engine\\tfail\\tgliner-pii: missing model.safetensors\\nnltk\\tpass\\t\\n'",
)


def test_a_cache_that_failed_the_weights_check_is_never_handed_to_scenario_a(
    tmp_path: Path,
) -> None:
    assert _WEIGHTS_FAIL != _WRITE_EVIDENCE
    repo, markers = _scratch(tmp_path, _WEIGHTS_FAIL.format(run_rc=0, rc=0))
    rc, criteria, stderr = _rehearse(repo)
    assert rc == 1, stderr
    assert criteria["cold-cache-model-download"]["outcome"] == "pass"
    assert criteria["cold-cache-weights-present"]["outcome"] == "fail"
    assert (markers / "fresh.log").read_text().startswith("seed= ")


def test_scenario_d_runs_before_the_live_stack_is_stopped(tmp_path: Path) -> None:
    """D binds nothing, so its ~10 minutes must not be downtime for the live stack."""
    repo, markers = _scratch(tmp_path, _WRITE_EVIDENCE.format(run_rc=0, rc=0))
    order = markers / "order.log"
    stopped = tmp_path / "stopped"
    (repo / "scripts/release-tests/test-cold-model-download.sh").write_text(
        f"#!/bin/bash\necho cold >> {order}\n" + _WRITE_EVIDENCE.format(run_rc=0, rc=0)
    )
    (repo / "opentr.sh").write_text(
        f'#!/bin/bash\necho "opentr $1" >> {order}\n[[ "$1" == stop ]] && touch {stopped}\nexit 0\n'
    )
    (repo / "opentr.sh").chmod(0o755)
    # The live stack is "up" until opentr.sh stop has run.
    (tmp_path / "bin" / "docker").write_text(
        f'#!/bin/bash\nif [[ "$1" == ps && "$*" == *compose.project* && ! -e {stopped} ]]; then\n'
        "  echo live-backend\nfi\nexit 0\n"
    )
    env_extra = {"RELEASE_AUTO_STOP_STACK": "true"}
    rc, _, stderr = _rehearse(repo, env_extra)
    lines = order.read_text().split()
    assert "cold" in lines and "stop" in lines, (lines, stderr)
    assert lines.index("cold") < lines.index("stop"), lines


# ─── the scenario script itself, against a fake docker ──────────────────────

_FAKE_DOCKER = r"""#!/usr/bin/env python3
# A docker that behaves like the engine and backend images for what download-models.sh and the
# scenario ask of them. `models pull` writes the set's pinned files (sparse), `convert` the
# converted outputs, `export-whisper` the native layout, `verify` the marker entry.
import json, os, sys, time, tomllib
from pathlib import Path
a = sys.argv[1:]
if a and a[0] == "run" and "" in a:
    # Real docker reads an empty argument as the image reference and refuses the run.
    print("docker: invalid reference format", file=sys.stderr); sys.exit(125)
if not a or a[0] in ("stop", "ps", "pull"):
    sys.exit(0)
if a[:2] == ["image", "inspect"]:
    print("sha256:fake"); sys.exit(0)
if a[0] != "run":
    sys.exit(0)
name = a[a.index("--name") + 1] if "--name" in a else ""
mounts = {}
for i, tok in enumerate(a):
    if tok == "-v":
        src, dst = a[i + 1].split(":")[:2]
        mounts[dst] = Path(src)
log = Path(os.environ["FAKE_LOG"])
manifest = tomllib.loads(Path(os.environ["FAKE_MANIFEST"]).read_text())

def sparse(path, size):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("wb") as fh:
        fh.truncate(size)

if "models" in a:
    k = a.index("models")
    sub = a[k + 1]
    arg = a[k + 3] if len(a) > k + 3 else ""
    with log.open("a") as fh:
        fh.write(f"models {sub} {arg}\n")
    if os.environ.get("FAKE_HANG") == sub:
        time.sleep(60)
    if os.environ.get("FAKE_FAIL") == f"{sub}:{arg}":
        print("[engine] simulated failure", file=sys.stderr); sys.exit(1)
    root = mounts["/models/engine"]
    if sub == "list":
        flag = a[k + 2] if len(a) > k + 2 else ""
        sets = manifest["sets"]
        licensed = [n for n, v in sets.items() if "acceptance" in v]
        optional = [n for n, v in sets.items() if v.get("optional") and "acceptance" not in v]
        if flag == "--gated":
            print("\n".join(f"{n}\tlicence@000000000000\tpending" for n in licensed))
        elif flag == "--optional":
            print("\n".join(optional))
        else:
            print("\n".join(n for n in sets if n not in licensed and n not in optional))
        sys.exit(0)
    if sub == "export-whisper":
        revision = manifest["sets"][arg + "-native"]["revision"]
        for part in ("manifest.json", "weights.safetensors", "tokenizer.json"):
            sparse(root / "whisper-native" / arg / revision / part, 8)
        sys.exit(0)
    model_set = manifest["sets"][arg]
    directory = root / model_set["dir"] / model_set["revision"]
    if sub == "pull":
        for entry in model_set["files"]:
            sparse(directory / entry["name"], entry["size"])
    elif sub == "convert":
        for entry in model_set.get("converted", []):
            sparse(directory / entry["name"], entry["size"])
    elif sub == "verify":
        marker_path = root / "engine-provision.json"
        marker = json.loads(marker_path.read_text()) if marker_path.exists() else {"schema": 1, "sets": {}}
        marker["sets"][arg] = {"revision": model_set["revision"], "manifest_digest": "d",
                               "verified_at": 1, "files": {}}
        marker_path.write_text(json.dumps(marker))
    sys.exit(0)

nltk = mounts.get("/nltk_data")
suffix = name.split("-", 4)[-1] if name else "download-models"
with log.open("a") as fh:
    fh.write(suffix + "\n")
if suffix == "download-models":
    (nltk / "tokenizers/punkt_tab").mkdir(parents=True, exist_ok=True)
    (nltk / "tokenizers/punkt_tab" / "data.txt").write_text("x")
sys.exit(0)
"""


def _run_scenario(
    tmp_path: Path, cwd: Path | None = None, **env_extra: str
) -> tuple[int, Path, str]:
    bin_dir = tmp_path / "fakebin"
    bin_dir.mkdir(exist_ok=True)
    (bin_dir / "docker").write_text(_FAKE_DOCKER)
    (bin_dir / "docker").chmod(0o755)
    root = tmp_path / "ot-reltest-coldcache-run"
    env = {
        "PATH": f"{bin_dir}:/usr/bin:/bin",
        "HOME": str(tmp_path),
        "TEST_ROOT": str(root),
        "OT_RELEASE_TEST_ALLOW_PATH": "1",
        "DOWNLOADER_IMAGE": "fake/backend:v9.9.9",
        "OT_ENGINE_IMAGE": "fake/engine:v9.9.9",
        "FAKE_LOG": str(tmp_path / "docker.log"),
        "FAKE_MANIFEST": str(MANIFEST),
        **env_extra,
    }
    proc = subprocess.run(
        [str(SCENARIO), "--yes"], env=env, capture_output=True, text=True, timeout=180, cwd=cwd
    )
    return proc.returncode, root, proc.stdout + proc.stderr


def test_a_cold_run_provisions_every_set_and_its_evidence_is_a_clean_pass_modulo_provenance(
    tmp_path: Path,
) -> None:
    rc, root, out = _run_scenario(tmp_path)
    # The image override makes the run UNVERIFIED, so the oracle can never call it a pass.
    assert rc == 3, out
    assert _outcome(root, "download")[0] == "not-measured"
    row = (root / "groups.tsv").read_text().split("\t")
    assert row[:2] == ["provision", "0"], row
    artifacts = (root / "artifacts.tsv").read_text()
    assert artifacts == "engine\tpass\t\nnltk\tpass\t\n", artifacts
    calls = (tmp_path / "docker.log").read_text().splitlines()
    manifest = _manifest()
    default = _default_set_names(manifest)
    for name in default:
        for sub in ("pull", "convert", "verify"):
            assert f"models {sub} {name}" in calls, (sub, name)
    for name in set(manifest["sets"]) - set(default):
        assert f"models pull {name}" not in calls, f"{name} is not part of a default install"
    assert "models export-whisper whisper-large-v3-turbo" in calls
    assert "models export-whisper whisper-tiny" not in calls


def test_a_cold_run_on_a_gpu_host_never_touches_the_card(tmp_path: Path) -> None:
    """Scenario D is CPU only, but the download's tuning step asks only for ``nvidia-smi``."""
    smi = tmp_path / "fakebin" / "nvidia-smi"
    smi.parent.mkdir()
    smi.write_text("#!/bin/bash\nexit 0\n")
    smi.chmod(0o755)
    rc, _, out = _run_scenario(tmp_path)
    assert rc == 3, out
    calls = (tmp_path / "docker.log").read_text().splitlines()
    assert not [c for c in calls if c.startswith("models tune")], calls


def test_an_optional_set_the_run_was_asked_for_is_provisioned_and_checked(tmp_path: Path) -> None:
    rc, root, out = _run_scenario(tmp_path, OT_ENGINE_OPTIONAL_SETS="whisper-tiny-native")
    assert rc == 3, out
    assert (root / "artifacts.tsv").read_text() == "engine\tpass\t\nnltk\tpass\t\n"
    calls = (tmp_path / "docker.log").read_text().splitlines()
    assert "models pull whisper-tiny-native" in calls
    assert "models export-whisper whisper-tiny" in calls
    assert "models pull whisper-base-native" not in calls


def test_the_operators_env_file_does_not_choose_the_scenarios_models(tmp_path: Path) -> None:
    """Pre-flight R3: download-models.sh reads .env for an empty WHISPER_MODEL,
    OT_ENGINE_OPTIONAL_SETS or OT_ENGINE_INT8_MODELS. A host .env naming a model the loopback mirror
    does not serve made D depend on this machine's settings; the scenario pins its own."""
    host = tmp_path / "host"
    host.mkdir()
    (host / ".env").write_text(
        "WHISPER_MODEL=tiny\nOT_ENGINE_OPTIONAL_SETS=whisper-base-native\nOT_ENGINE_INT8_MODELS=all\n"
    )
    rc, root, out = _run_scenario(tmp_path, cwd=host)
    assert rc == 3, out
    calls = (tmp_path / "docker.log").read_text().splitlines()
    assert "models pull whisper-tiny-native" not in calls, "WHISPER_MODEL came from .env"
    assert "models pull whisper-base-native" not in calls, "OT_ENGINE_OPTIONAL_SETS came from .env"
    exports = [c for c in calls if c.startswith("models export-whisper ")]
    assert exports == ["models export-whisper whisper-large-v3-turbo"], (
        f"one FP16 export of the default model, no INT8 copy from .env: {exports}"
    )


def test_a_set_that_fails_to_pull_fails_the_run_and_is_named(tmp_path: Path) -> None:
    rc, root, out = _run_scenario(tmp_path, FAKE_FAIL="pull:gender")
    assert rc == 1, out
    row = (root / "groups.tsv").read_text().split("\t")
    assert row[:2] == ["provision", "1"], row
    assert int(row[3]) >= 1, "the script's [ERROR] lines are counted"
    assert _outcome(root, "download")[0] == "fail"
    assert (root / "artifacts.tsv").read_text().startswith("engine\tfail\t")


def test_a_reused_root_is_refused_before_anything_runs(tmp_path: Path) -> None:
    root = tmp_path / "ot-reltest-coldcache-run"
    (root / "groups").mkdir(parents=True)
    (root / "groups" / "provision.row").write_text("provision\t0\t1\t0\n")
    rc, _, out = _run_scenario(tmp_path)
    assert rc == 3, out
    assert "not empty" in out
    assert not (tmp_path / "docker.log").exists(), "a container ran against a warm root"


def test_a_hung_pull_hits_its_deadline_and_fails(tmp_path: Path) -> None:
    rc, root, out = _run_scenario(tmp_path, FAKE_HANG="pull", OT_COLD_CACHE_PROVISION_TIMEOUT_S="2")
    assert rc == 1, out
    row = (root / "groups.tsv").read_text().split("\t")
    assert row[:2] == ["provision", "124"], row
    assert _outcome(root, "download")[0] == "fail"
