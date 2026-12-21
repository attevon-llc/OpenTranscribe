"""scripts/pipeline/early.py: the checks that stop a run before the build, each with a case that must fail."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path
from typing import Any

import pytest

from tests.unit.tooling._pipeline_pkg import PIPELINE
from tests.unit.tooling._pipeline_pkg import ROOT
from tests.unit.tooling._pipeline_pkg import load
from tests.unit.tooling._pipeline_pkg import write_table

early = load("early")


# --- (a) build-on-demand images --------------------------------------------------------------------


def _overlay_repo(tmp_path: Path, *, tag_suffix: str | None, listed: bool = True) -> Path:
    """A repo with one overlay that builds ``./ctx`` and names it by the hash of that context."""
    repo = tmp_path / "repo"
    (repo / "ctx").mkdir(parents=True)
    (repo / "ctx/Dockerfile").write_text("FROM scratch\n")
    (repo / "deploy/compose").mkdir(parents=True)
    (repo / "scripts/lib").mkdir(parents=True)
    (repo / "docker-compose.yml").write_text("services: {}\n")
    digest = tag_suffix or early.context_digest(repo / "ctx")
    (repo / "deploy/compose/o.yml").write_text(
        f"services:\n  kc:\n    build:\n      context: ./ctx\n    image: opentranscribe-kc-test:1.2.3-{digest}\n"
    )
    names = "frontend docs kc" if listed else "frontend docs"
    (repo / "scripts/lib/image-source.sh").write_text(f"for svc in {names}; do\n  :\ndone\n")
    return repo


def test_images_match_their_build_context(tmp_path: Path) -> None:
    found = early.check_on_demand_images(_overlay_repo(tmp_path, tag_suffix=None))
    assert found == early.Finding(
        "images", True, "1 build-on-demand image tag(s) match their build context"
    )


def test_a_stale_image_tag_is_named_with_the_tag_to_set(tmp_path: Path) -> None:
    repo = _overlay_repo(tmp_path, tag_suffix="deadbeef")
    found = early.check_on_demand_images(repo)
    want = early.context_digest(repo / "ctx")
    assert not found.ok and "deadbeef" in found.detail
    assert f"opentranscribe-kc-test:1.2.3-{want}" in found.fix


def test_an_image_the_local_images_start_never_builds_is_refused(tmp_path: Path) -> None:
    found = early.check_on_demand_images(_overlay_repo(tmp_path, tag_suffix=None, listed=False))
    assert not found.ok and "image-source.sh" in found.fix


def test_a_repo_with_no_on_demand_image_is_not_a_pass(tmp_path: Path) -> None:
    repo = _overlay_repo(tmp_path, tag_suffix=None)
    (repo / "deploy/compose/o.yml").write_text("services: {}\n")
    assert not early.check_on_demand_images(repo).ok


def test_the_real_overlays_pass() -> None:
    found = early.check_on_demand_images(ROOT)
    assert found.ok is True and found.detail.endswith("match their build context"), found


# --- (b) scanner pins ------------------------------------------------------------------------------

PIN = "trivy_version=1.0.0\ngrype_version=2.0.0\nsyft_version=3.0.0\nhadolint_version=4.0.0\n"


def _bins(root: Path, versions: dict[str, str], directory: str = "bin") -> dict[Path, str]:
    """Fake executables named like the scanners; the probe maps each file to a version."""
    out = {}
    for tool, version in versions.items():
        path = root / directory / tool
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("")
        path.chmod(0o755)
        out[path] = version
    return out


def _scan(tmp_path: Path, installed: dict[Path, str], path: str, **env: str):
    pin = tmp_path / "scan-tools.pin"
    pin.write_text(PIN)
    return early.check_scanner_pins(
        pin,
        {"PATH": path, "HOME": str(tmp_path / "home"), **env},
        probe=lambda _tool, binary: installed.get(binary),
    )


def test_scanners_at_the_pinned_versions_pass(tmp_path: Path) -> None:
    good = _bins(
        tmp_path, {"trivy": "1.0.0", "grype": "2.0.0", "syft": "3.0.0", "hadolint": "4.0.0"}
    )
    found = _scan(tmp_path, good, str(tmp_path / "bin"))
    assert (
        found.detail == "trivy 1.0.0, grype 2.0.0, syft 3.0.0, hadolint 4.0.0" and found.ok is True
    )


def test_a_scanner_at_another_version_names_the_dir_that_holds_the_pin(tmp_path: Path) -> None:
    wrong = _bins(
        tmp_path, {"trivy": "1.0.0", "grype": "2.9.9", "syft": "3.0.0", "hadolint": "4.0.0"}, "old"
    )
    right = _bins(tmp_path, {"grype": "2.0.0"}, "pinned")
    path = f"{tmp_path / 'old'}:{tmp_path / 'pinned'}"
    found = _scan(tmp_path, {**wrong, **right}, path)
    assert not found.ok and "grype 2.9.9" in found.detail and "pins 2.0.0" in found.detail
    assert found.fix == f"PATH={tmp_path / 'pinned'}:$PATH"


def test_a_missing_pin_gets_the_install_line(tmp_path: Path) -> None:
    wrong = _bins(
        tmp_path, {"trivy": "1.0.0", "grype": "9.9.9", "syft": "3.0.0", "hadolint": "4.0.0"}, "old"
    )
    found = _scan(tmp_path, wrong, str(tmp_path / "old"))
    assert not found.ok
    assert "SCAN_TOOLS_BIN=" in found.fix and "security-scan.sh install" in found.fix
    assert f"grep -vx {tmp_path / 'old'}" in found.fix


def test_a_scanner_that_is_not_installed_fails(tmp_path: Path) -> None:
    some = _bins(tmp_path, {"trivy": "1.0.0", "grype": "2.0.0", "syft": "3.0.0"})
    found = _scan(tmp_path, some, str(tmp_path / "bin"))
    assert not found.ok and "hadolint not found" in found.detail


def test_the_install_line_targets_the_dir_the_pipeline_puts_first(tmp_path: Path) -> None:
    """Pre-review 2026-12-21 F11: newer grype and syft in /usr/local/bin made early-check fail and
    the whole round NOT-RUN; the pins held only through a hand-set PATH prefix. ot-pipeline now
    prepends the repo's pinned scanner dir itself, so that dir is the install target."""
    wrong = _bins(
        tmp_path, {"trivy": "1.0.0", "grype": "9.9.9", "syft": "3.0.0", "hadolint": "4.0.0"}, "old"
    )
    repo = tmp_path / "repo"
    pin = tmp_path / "scan-tools.pin"
    pin.write_text(PIN)
    found = early.check_scanner_pins(
        pin,
        {"PATH": str(tmp_path / "old"), "HOME": str(tmp_path / "home")},
        probe=lambda _tool, binary: wrong.get(binary),
        repo=repo,
    )
    assert not found.ok
    assert f"SCAN_TOOLS_BIN={repo / early.PINNED_SCANNERS}" in found.fix, found.fix
    assert "ot-pipeline puts it first on PATH" in found.fix, found.fix


def test_a_pin_in_the_repo_dir_off_path_names_that_dir(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    wrong = _bins(
        tmp_path, {"trivy": "1.0.0", "grype": "9.9.9", "syft": "3.0.0", "hadolint": "4.0.0"}, "old"
    )
    right = _bins(repo, {"grype": "2.0.0"}, early.PINNED_SCANNERS)
    pin = tmp_path / "scan-tools.pin"
    pin.write_text(PIN)
    found = early.check_scanner_pins(
        pin,
        {"PATH": str(tmp_path / "old"), "HOME": str(tmp_path / "home")},
        probe=lambda _tool, binary: {**wrong, **right}.get(binary),
        repo=repo,
    )
    assert found.fix == f"PATH={repo / early.PINNED_SCANNERS}:$PATH", found.fix


def test_the_pipeline_puts_the_repo_pinned_scanners_first_on_path(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    env = {"PATH": "/usr/local/bin:/usr/bin"}
    assert early.with_pinned_scanners(env, repo) == env, "no dir, no change"
    pinned = repo / early.PINNED_SCANNERS
    pinned.mkdir(parents=True)
    got = early.with_pinned_scanners(env, repo)
    assert got["PATH"] == f"{pinned}:/usr/local/bin:/usr/bin"
    assert early.with_pinned_scanners(got, repo)["PATH"] == got["PATH"], "never twice"
    assert env["PATH"] == "/usr/local/bin:/usr/bin", "the input is not changed"


def test_every_leg_inherits_the_pinned_scanner_path(monkeypatch: pytest.MonkeyPatch) -> None:
    cli = load("cli")
    monkeypatch.setenv("PATH", "/usr/local/bin:/usr/bin")
    seen: dict[str, str] = {}

    def fake(env: dict[str, str], repo: Path | None = None) -> dict[str, str]:
        seen.update(env)
        return {**env, "PATH": "X"}

    monkeypatch.setattr(early, "with_pinned_scanners", fake)
    env = cli._leg_env(type("Args", (), {"store_durations": False})())
    assert env["PATH"] == "X" and seen["PATH"] == "/usr/local/bin:/usr/bin"


def test_the_pin_file_parser_reads_the_real_pin() -> None:
    pins = early._pins((ROOT / "scripts/lib/scan-tools.pin").read_text())
    assert set(pins) == {"trivy", "grype", "syft", "hadolint"}


# --- (c) GPU slot plan -----------------------------------------------------------------------------

SMALL_CARD = "1, GPU-aaaa, 12288\n"
BIG_CARDS = "1, GPU-aaaa, 12288\n2, GPU-bbbb, 49140\n"


def _gpus(csv: str, apps: str = ""):
    return lambda: (csv, apps)


def test_enough_slots_for_the_requested_shards_pass() -> None:
    """GPU 1 holds one stack and the A6000 two pinned and one lazy: four shards fit."""
    env = {"OT_GPU_BOOKED": "1,2", "OT_TEST_SHARDS": "4"}
    found = early.check_gpu_slot_plan(env, _gpus(BIG_CARDS))
    assert found.ok is True and found.detail.startswith("4 slot(s) for 4 shard(s)"), found


def test_more_shards_than_slots_is_refused_with_the_count_that_fits() -> None:
    found = early.check_gpu_slot_plan(
        {"OT_GPU_BOOKED": "1", "OT_TEST_SHARDS": "4"}, _gpus(SMALL_CARD)
    )
    assert not found.ok and "4 shard(s)" in found.detail and "1 slot(s)" in found.detail
    assert "OT_TEST_SHARDS=1" in found.fix


def test_unreadable_gpus_are_a_failure_not_zero_use() -> None:
    def broken() -> tuple[str, str]:
        raise OSError("no nvidia-smi")

    found = early.check_gpu_slot_plan({"OT_GPU_BOOKED": "1"}, broken)
    assert not found.ok and "could be read" in found.detail


def test_a_booked_gpu_0_without_the_relay_reference_is_refused() -> None:
    found = early.check_gpu_slot_plan({"OT_GPU_BOOKED": "0"}, _gpus("0, GPU-z, 24576\n"))
    assert not found.ok and "OT_GPU0_RELAY_REF" in found.detail


def test_a_booked_card_the_host_lacks_is_refused() -> None:
    found = early.check_gpu_slot_plan({"OT_GPU_BOOKED": "3"}, _gpus(SMALL_CARD))
    assert not found.ok and "no GPU 3" in found.detail


def test_the_planned_slot_override_needs_no_gpu() -> None:
    def broken() -> tuple[str, str]:
        raise AssertionError("must not read the GPUs")

    env = {"OT_PIPELINE_GPU_SLOTS": "1:1,2:2", "OT_TEST_SHARDS": "2"}
    found = early.check_gpu_slot_plan(env, broken)
    assert found.ok is True and found.detail.startswith("3 slot(s) for 2 shard(s)"), found


# --- (d) generated prod environment ----------------------------------------------------------------


def test_the_generated_prod_env_passes_the_backend_validator() -> None:
    found = early.check_prod_env_generator(ROOT)
    assert found.ok is True and "passes _validate_production_secrets" in found.detail, found


def test_a_generator_that_leaves_a_default_is_named_by_the_validator(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    real = early.generate_prod_env

    def weak(dest: Path, example: Path | None = None, repo: Path = ROOT) -> dict[str, str]:
        return {**real(dest, example, repo), "FLOWER_PASSWORD": "flower"}

    monkeypatch.setattr(early, "generate_prod_env", weak)
    found = early.check_prod_env_generator(ROOT)
    assert not found.ok and "Insecure FLOWER_PASSWORD" in found.detail


# --- (e) host directories --------------------------------------------------------------------------


def _media(directory: Path, *, audio: bool = True, video: bool = True) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    if audio:
        (directory / "a.mp3").write_bytes(b"x")
    if video:
        (directory / "v.mp4").write_bytes(b"x")
    return directory


def test_set_directories_with_media_pass(tmp_path: Path) -> None:
    runs = tmp_path / "runs"
    runs.mkdir()
    env = {"OT_TEST_RUNS_DIR": str(runs), "TEST_MEDIA_DIR": str(_media(tmp_path / "media"))}
    found = early.check_test_dirs(env)
    assert found.ok is True and found.detail == f"runs {runs}, media {env['TEST_MEDIA_DIR']}"


def test_unset_directories_are_named_with_the_fix() -> None:
    found = early.check_test_dirs({})
    assert not found.ok
    assert (
        "OT_TEST_RUNS_DIR is not set" in found.detail
        and "TEST_MEDIA_DIR is not set" in found.detail
    )
    assert "provision-test-media.sh" in found.fix


def test_media_without_a_video_is_refused(tmp_path: Path) -> None:
    runs = tmp_path / "runs"
    runs.mkdir()
    env = {
        "OT_TEST_RUNS_DIR": str(runs),
        "TEST_MEDIA_DIR": str(_media(tmp_path / "m", video=False)),
    }
    found = early.check_test_dirs(env)
    assert not found.ok and "no video under 5 MB" in found.detail


def test_a_relative_runs_dir_is_refused(tmp_path: Path) -> None:
    env = {"OT_TEST_RUNS_DIR": "runs", "TEST_MEDIA_DIR": str(_media(tmp_path / "m"))}
    assert "absolute" in early.check_test_dirs(env).detail


def test_the_media_rule_is_what_preflight_runs(tmp_path: Path) -> None:
    """10-preflight.sh calls ``early.py media``: the same rule, one implementation."""
    good, bad = _media(tmp_path / "good"), tmp_path / "missing"

    def run(directory: Path) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["python3", str(PIPELINE / "early.py"), "media", str(directory)],
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )

    assert run(good).returncode == 0
    refused = run(bad)
    assert refused.returncode == 3 and "no fixtures" in refused.stdout


# --- (f) input globs -------------------------------------------------------------------------------


def _glob_repo(tmp_path: Path, glob: str) -> tuple[Path, Path]:
    repo = tmp_path / "repo"
    (repo / "tool").mkdir(parents=True)
    (repo / "tool/run.sh").write_text("true\n")
    for args in (["init", "-q"], ["add", "-A"]):
        subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True, timeout=60)
    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-qm", "i"],
        cwd=repo,
        check=True,
        capture_output=True,
        timeout=60,
    )
    legs = write_table(
        tmp_path / "legs.toml",
        f"""
        [[leg]]
        id = "a"
        command = "true"
        modes = ["check"]
        expected_s = 1
        timeout_s = 10
        inputs = "L2"
        input_globs = ["{glob}"]
        """,
    )
    return repo, legs


def test_globs_that_match_a_tracked_file_pass(tmp_path: Path) -> None:
    repo, legs = _glob_repo(tmp_path, "tool/**")
    found = early.check_input_globs(repo, legs)
    assert found.ok is True and found.detail == "1 glob set(s) match tracked files", found


def test_a_glob_that_matches_nothing_is_named(tmp_path: Path) -> None:
    repo, legs = _glob_repo(tmp_path, "rust-toolchain*")
    found = early.check_input_globs(repo, legs)
    assert not found.ok and "rust-toolchain*" in found.detail


def test_the_real_leg_table_passes() -> None:
    found = early.check_input_globs(ROOT)
    assert found.ok is True and "glob set(s) match tracked files" in found.detail, found


# --- the runner and the leg ------------------------------------------------------------------------


def test_a_crashing_check_ends_the_run_instead_of_passing() -> None:
    def boom() -> Any:
        raise RuntimeError("kaboom")

    with pytest.raises(RuntimeError, match="kaboom"):
        early.run_all({"images": boom})


def test_the_verdict_names_the_fix_under_every_failure() -> None:
    text = early.render(
        [early.Finding("x", False, "broke", "do this"), early.Finding("y", True, "fine")]
    )
    assert "FAIL  x: broke\n      fix: do this" in text and "PASS  y: fine" in text


def test_every_check_is_in_the_run() -> None:
    assert set(early.CHECKS) == {
        "images",
        "scanners",
        "gpu-slots",
        "prod-env",
        "test-dirs",
        "input-globs",
    }


def test_the_build_waits_for_the_early_checks_in_every_mode_it_runs() -> None:
    model = load("model")
    table = model.load(PIPELINE / "legs.toml")
    assert "early-check" in table.legs["build"].deps
    assert set(table.legs["build"].modes) <= set(table.legs["early-check"].modes)
    assert not table.legs["early-check"].cacheable, (
        "it reads the host: a stored pass would hide a broken host"
    )
    assert os.access(PIPELINE / "early.py", os.R_OK)
