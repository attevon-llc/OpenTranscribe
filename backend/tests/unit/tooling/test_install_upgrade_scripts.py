"""The scripts a USER runs: install, update, and model download.

These three shell scripts are the entire product for someone who never clones the
repo, and until now nothing tested them below the level of the full release
scenarios — which take 45-120 minutes and need the live stack stopped. A typo in
an image tag or a lost unattended guard would only surface there, or in
production.

So: fast, hermetic checks of the *logic*, with no Docker, no network, and no
containers. They run in seconds as part of `release.sh verify` and CI, and the
long scenarios stay the proof that the whole thing works end to end.

Every case here corresponds to a defect that was actually found in these files:
the wrong GitHub org, a download list that had drifted from the code, a `:latest`
pin that defeated version pinning, an interactive prompt with no unattended
guard, and a downgrade with no guard rail.

Siblings: ``test_upgrade_rollback.py``, ``test_upgrade_backup_restore_arms.py`` and
``test_installer_download.py`` cover the rollback arm, the backup/restore arms and the
installer download path.
"""

from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path

import pytest

from tests.unit.support._shell_extract import COMMON
from tests.unit.support._shell_extract import DOWNLOADER
from tests.unit.support._shell_extract import INSTALLER
from tests.unit.support._shell_extract import MANAGER
from tests.unit.support._shell_extract import REPO_ROOT
from tests.unit.support._shell_extract import extract_function
from tests.unit.support._shell_extract import requires_install_scripts
from tests.unit.support._shell_extract import run_shell
from tests.unit.support._shell_extract import script_text

pytestmark = requires_install_scripts


# --------------------------------------------------------------------------- #
# All three scripts parse and lint
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("script", [INSTALLER, MANAGER, DOWNLOADER, COMMON], ids=lambda p: p.name)
def test_script_parses(script: Path):
    """A syntax error here bricks installs for everyone on that release.

    scripts/lib/common.sh joined this list in issue #613: it now carries the destructive
    backup/restore path both front ends share, and was not previously in this parametrize
    despite that.
    """
    proc = subprocess.run(["bash", "-n", str(script)], capture_output=True, text=True)
    assert proc.returncode == 0, f"{script.name} does not parse:\n{proc.stderr}"


@pytest.mark.parametrize("script", [INSTALLER, MANAGER, DOWNLOADER], ids=lambda p: p.name)
def test_no_wrong_github_org(script: Path):
    """The repo moved to attevon-llc; a stale org means every download 404s.

    opentranscribe.sh's update-full and version check both pointed at
    davidamacey/OpenTranscribe while the installer used attevon-llc, so existing
    users were fetching from a different path than fresh installs.
    """
    hits = [
        line for line in script.read_text().splitlines() if "davidamacey/OpenTranscribe" in line
    ]
    assert not hits, f"{script.name} references the old GitHub org:\n" + "\n".join(hits[:5])


# --------------------------------------------------------------------------- #
# Version pinning — the point of the whole release-pinning effort
# --------------------------------------------------------------------------- #


def test_installer_resolves_an_explicit_version():
    snippet = (
        extract_function(INSTALLER, "resolve_install_ref")
        + """
print_info(){ :; }; print_success(){ :; }; print_warning(){ :; }; print_error(){ :; }
OPENTRANSCRIBE_VERSION="v0.4.0"; OPENTRANSCRIBE_BRANCH=""
resolve_install_ref
echo "$OPENTRANSCRIBE_BRANCH|$OT_IMAGE_TAG"
"""
    )
    assert run_shell(snippet).endswith("v0.4.0|v0.4.0")


def test_installer_normalises_a_bare_semver():
    """`--version 0.4.0` must pin the same thing as `--version v0.4.0`."""
    snippet = (
        extract_function(INSTALLER, "resolve_install_ref")
        + """
print_info(){ :; }; print_success(){ :; }; print_warning(){ :; }; print_error(){ :; }
OPENTRANSCRIBE_VERSION="0.4.0"; OPENTRANSCRIBE_BRANCH=""
resolve_install_ref
echo "$OPENTRANSCRIBE_BRANCH|$OT_IMAGE_TAG"
"""
    )
    assert run_shell(snippet).endswith("v0.4.0|v0.4.0")


def test_installer_branch_mode_is_unpinned_and_says_so():
    """--branch is a testing escape hatch and must announce that it is not pinned."""
    snippet = (
        extract_function(INSTALLER, "resolve_install_ref")
        + """
print_info(){ :; }; print_success(){ :; }; print_error(){ :; }
print_warning(){ echo "WARN:$*"; }
OPENTRANSCRIBE_VERSION=""; OPENTRANSCRIBE_BRANCH="master"
resolve_install_ref
echo "RESULT:$OPENTRANSCRIBE_BRANCH|$OT_IMAGE_TAG"
"""
    )
    out = run_shell(snippet)
    assert "RESULT:master|latest" in out
    assert "WARN:" in out, "an unpinned install must warn that it is not reproducible"


def test_installer_never_silently_falls_back_to_master():
    """A failed release lookup must be a hard error, not a quiet unpinned install.

    Falling back to master would reintroduce exactly the un-reproducible install
    that pinning exists to remove — and it would do it invisibly.
    """
    source = INSTALLER.read_text()
    fn = extract_function(INSTALLER, "resolve_install_ref")
    assert "exit 1" in fn, "resolve_install_ref must fail hard when it cannot resolve a release"
    assert "--version vX.Y.Z" in fn, "the failure must tell the user how to proceed"
    # And the flags it names must actually exist.
    assert "--version)" in source and "--branch)" in source


def test_downloader_uses_the_deployments_pinned_image():
    """Model downloads must use the version the deployment runs, not :latest.

    This was hardcoded to :latest. Model requirements change between releases, so
    a pinned v0.5.0 install would have fetched whatever :latest was that day —
    and on an air-gapped box, the wrong set means a hard failure at runtime.
    """
    # SCRIPT_DIR is normally set once at the top of download-models.sh (real invocations
    # always run the whole file); the isolated function here needs it injected the same
    # way. resolve_downloader_image() calls read_env_value() (scripts/lib/common.sh), not
    # scripts/lib/env_reader.py directly (issue #590/#581) -- source common.sh so the
    # extracted function body has it, exactly as download-models.sh itself does and as
    # test_downloader_reads_the_tag_from_a_deployment_env already does below.
    script_dir_prelude = f'SCRIPT_DIR="{REPO_ROOT / "scripts"}"\nsource {COMMON}\n'
    fn = extract_function(DOWNLOADER, "resolve_downloader_image")

    pinned = run_shell(
        script_dir_prelude + fn + "\nREPO_ROOT=/nonexistent\nresolve_downloader_image\n",
        env={"OT_IMAGE_TAG": "v0.5.0"},
    )
    assert pinned.endswith("opentranscribe-backend:v0.5.0")

    unset = run_shell(
        script_dir_prelude + fn + "\nREPO_ROOT=/nonexistent\nresolve_downloader_image\n"
    )
    assert unset.endswith("opentranscribe-backend:latest"), "must stay backward-compatible"


def test_downloader_reads_the_tag_from_a_deployment_env(tmp_path: Path):
    """An installed deployment keeps .env beside the compose files, not one level up."""
    (tmp_path / ".env").write_text("OT_IMAGE_TAG=v0.4.1\n")
    # resolve_downloader_image() now calls read_env_value() (scripts/lib/common.sh), not
    # scripts/lib/env_reader.py directly (issue #590/#581) -- source common.sh so the
    # extracted function body has it, exactly as download-models.sh itself does.
    script_dir_prelude = f'SCRIPT_DIR="{REPO_ROOT / "scripts"}"\nsource {COMMON}\n'
    out = run_shell(
        script_dir_prelude
        + extract_function(DOWNLOADER, "resolve_downloader_image")
        + "\nREPO_ROOT=/nonexistent\nresolve_downloader_image\n",
        cwd=tmp_path,
    )
    assert out.endswith("opentranscribe-backend:v0.4.1")


def test_no_hardcoded_latest_backend_image_in_user_scripts():
    """Any remaining `:latest` pin silently defeats a pinned install."""
    offenders = {}
    for script in (INSTALLER, MANAGER, DOWNLOADER):
        hits = [
            line.strip()
            for line in script.read_text().splitlines()
            if re.search(r"opentranscribe-backend:latest", line)
            and not line.lstrip().startswith("#")
        ]
        if hits:
            offenders[script.name] = hits
    assert not offenders, f"hardcoded :latest backend image: {offenders}"


# --------------------------------------------------------------------------- #
# Unattended safety — a blocked prompt hangs an install with no explanation
# --------------------------------------------------------------------------- #


def test_installer_guards_every_interactive_section():
    """`read ... </dev/tty` bypasses redirection, so each needs an explicit guard."""
    source = INSTALLER.read_text()
    tty_reads = len(re.findall(r"read .*</dev/tty", source))
    guards = len(re.findall(r"is_unattended", source))
    assert tty_reads > 0
    assert guards >= 8, (
        f"{tty_reads} interactive reads but only {guards} is_unattended references — "
        "an unguarded prompt hangs an unattended install forever"
    )


def test_downloader_prompts_only_for_a_licence_on_a_terminal():
    """The model downloader is invoked by the installer and by the release harness.

    It is idempotent (a pull skips files already on disk with the pinned hash), so it has no
    "skip the download?" question to ask, and a stdin `read` would hang an unattended run for
    good. The one question it may ask is whether to install an optional licensed engine set
    (plan D15): it reads that answer from the terminal device, never from stdin, and only when
    stdin and stderr are terminals and OPENTRANSCRIBE_UNATTENDED is unset. Every other `read`
    takes its input from a here-string (the comma-separated model list), or from fd 3 fed by one
    (the `models list --gated` loop, so the containers it starts keep the terminal), never from
    stdin.
    """
    lines = [
        line
        for line in DOWNLOADER.read_text().splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    ]
    reads = [i for i, line in enumerate(lines) if re.search(r"(^|[;&|\s])read\s", line)]
    prompts = [i for i in reads if "</dev/tty" in lines[i]]
    assert prompts, "the licensed-set prompt is gone: update this test with it"
    for i in prompts:
        guard = next(lines[j] for j in range(i, -1, -1) if re.match(r"\s*(el)?if\b", lines[j]))
        assert "OPENTRANSCRIBE_UNATTENDED" in guard and "tty" in guard, guard
    for i in set(reads) - set(prompts):
        loop_fed_by_here_string = "read -r -u 3 " in lines[i] and any(
            line.strip() == 'done 3<<<"$gated"' for line in lines[i:]
        )
        assert "<<<" in lines[i] or loop_fed_by_here_string, (
            f"download-models.sh must not read stdin: {lines[i].strip()}"
        )


# --------------------------------------------------------------------------- #
# The downloader's documentation must match what it downloads
# --------------------------------------------------------------------------- #


def test_the_downloader_provisions_the_engine_and_nltk_and_nothing_else():
    """v0.8.0 has no Python ML pipeline: the wrapper feeds the engine and the NLTK corpora only.

    A group of the old Python downloader coming back (a model for a stack that no longer runs)
    would be a download nobody reads, so it is named here to fail the moment it returns.
    """
    code = DOWNLOADER.read_text().lower()
    for step in ("models pull", "models convert", "models export-whisper", "models verify"):
        assert step in code, f"download-models.sh never runs `ot-engine {step}`"
    assert "nltk" in code
    for dead in ("pyannote", "whisperx", "sentence-transformers", "wav2vec2", "diar-native"):
        assert dead not in code, f"download-models.sh still mentions the removed `{dead}` group"
    assert "huggingface_token" not in code, "the engine's sets are ungated: no token is required"


# --------------------------------------------------------------------------- #
# Upgrade path
# --------------------------------------------------------------------------- #


def test_update_full_is_manifest_driven():
    """A hardcoded list is what let update-full miss docker-compose.yml."""
    source = MANAGER.read_text()
    assert "release-manifest.txt" in source


def test_both_update_paths_share_the_phased_restart():
    """update-full previously did a bare `up -d`.

    That is the path compose can abandon mid-migration — and update-full is the
    command people run when crossing releases, so it is the MORE likely of the two
    to be running a long Alembic chain.
    """
    source = MANAGER.read_text()
    assert source.count("perform_phased_restart") >= 3, (
        "expected one definition plus a call from both update and update-full"
    )


def test_downgrade_is_guarded():
    """The migration chain is one-way; images can roll back, the database cannot."""
    source = MANAGER.read_text()
    assert "--force-downgrade" in source
    assert "--rollback" in source
    assert "sort -V" in source, "semver comparison must not be a string compare (v0.10 > v0.9)"


def test_update_full_mentions_the_model_cache():
    """A release that adds a model breaks air-gapped upgrades silently otherwise."""
    source = MANAGER.read_text()
    assert "download-models.sh" in source, (
        "update-full should tell the user how to pre-fetch models a new release needs; "
        "offline deployments set HF_HUB_OFFLINE=1 and cannot lazy-download"
    )


# --------------------------------------------------------------------------- #
# Release-harness image pinning
# --------------------------------------------------------------------------- #

PROD_COMPOSE = REPO_ROOT / "deploy/compose/docker-compose.prod.yml"


UPGRADE_SCENARIO = REPO_ROOT / "scripts" / "release-tests" / "test-upgrade.sh"


FRESH_SCENARIO = REPO_ROOT / "scripts" / "release-tests" / "test-fresh-install.sh"


def test_every_prod_service_image_is_tag_pinnable():
    """One variable must pin every service, not a hand-maintained list.

    The scenarios also rewrite individual `image:` lines through
    cp_pin_image_tag, but that call takes an explicit service list which had
    already drifted — it named 11 services while deploy/compose/docker-compose.prod.yml declares
    15, missing `docs` and the three GPU worker variants. Under
    `pull_policy: never` those would have run whatever `:latest` was in the local
    cache, i.e. the PREVIOUS release: a mixed-version stack, and a rehearsal
    proving the wrong thing.
    """
    import yaml

    services = yaml.safe_load(PROD_COMPOSE.read_text()).get("services") or {}
    unpinnable = {
        name: svc["image"]
        for name, svc in services.items()
        if isinstance(svc, dict)
        and "image" in svc
        and "opentranscribe" in svc["image"]
        and "${OT_IMAGE_TAG" not in svc["image"]
    }
    assert not unpinnable, f"these service images cannot be pinned by OT_IMAGE_TAG: {unpinnable}"


def test_generated_test_env_pins_the_image_tag():
    assert "OT_IMAGE_TAG=${OT_TEST_IMAGE_TAG" in script_text(UPGRADE_SCENARIO), (
        "the release-test .env must pin OT_IMAGE_TAG or the stack mixes versions"
    )


def test_both_scenarios_export_the_tag_under_test():
    for scenario in (FRESH_SCENARIO, UPGRADE_SCENARIO):
        assert "OT_TEST_IMAGE_TAG" in scenario.read_text(), (
            f"{scenario.name} does not export the tag the env template reads"
        )


def test_upgrade_repins_the_env_for_the_new_stack():
    """The .env's OT_IMAGE_TAG must move to TO before the scenario is done.

    Copying it verbatim (and leaving it there) would leave the "upgraded" stack
    running the old images for every service outside cp_pin_image_tag's
    hardcoded pin list — an upgrade test that partly did not upgrade.

    This used to be a hand-rolled `sed` in phase 07. Issue #598 found that the
    hand-rolled rewrite never recorded `# OT_PREVIOUS_IMAGE_TAG`, so
    `opentranscribe.sh update --rollback` invoked at the end of the scenario
    exited 1 with "no previous version recorded" — the rollback tail could not
    even be attempted. Phase 08 now runs the REAL
    `./opentranscribe.sh update --version` instead, which performs the same
    move AND records the rollback bookkeeping test_upgrade_scenario_records_a_
    rollback_target and phase 12 depend on.
    """
    source = script_text(UPGRADE_SCENARIO)
    assert 'sed -i "s|^OT_IMAGE_TAG=' not in source, (
        "a hand-rolled OT_IMAGE_TAG sed is back — it does not record "
        "# OT_PREVIOUS_IMAGE_TAG, so a rollback rehearsed against it has no target"
    )
    assert './opentranscribe.sh update --version "$LOCAL_IMAGE_TAG"' in source, (
        "phase 08 must invoke the real 'update --version' path, not a bare "
        "'update' (which does not move OT_IMAGE_TAG once phase 07 stopped seding it)"
    )


def test_upgrade_scenario_records_a_rollback_target():
    """`update --version` is what writes `# OT_PREVIOUS_IMAGE_TAG` (issue #598 §2.4).

    A bare `update` never writes it, so a `--rollback` invoked at the end of the
    scenario used to exit 1 with "no previous version recorded" — the rollback
    tail (phases 13-17) could not even be attempted. Phase 12 asserts the
    precondition is actually recorded in the staged .env, not merely that the
    scenario invokes the right subcommand — this test is the cheap static half.
    """
    source = script_text(UPGRADE_SCENARIO)
    assert "update --version" in source
    assert "phase_12_assert_rollback_precondition" in source
    assert "OT_PREVIOUS_IMAGE_TAG" in source


def test_installer_reads_optional_env_keys_safely():
    """`set -e` + `set -o pipefail` made an ABSENT optional .env key fatal.

    display_summary loaded values with `VAR=$(grep '^KEY=' .env | cut -d= -f2-)`.
    When the key is absent -- the normal case for LLM_PROVIDER, VLLM_BASE_URL and
    NGINX_SERVER_NAME on a default install -- grep exits 1, pipefail propagates it
    to the assignment, and set -e killed the script at the very last step of the
    install, after every image had already been pulled.

    It surfaced in the release harness only as "one-liner failed", because the
    abort happened before the function printed anything.

    Two failure modes, both closed: reads use ${VAR:-} (set -u) and go through a
    helper ending in `|| true` (set -e + pipefail).
    """
    source = INSTALLER.read_text()
    summary = source.split("\nsummary_env_val()", 1)[1].split("\nprompt_start", 1)[0]

    bare_greps = re.findall(r"=\$\(grep '\^[A-Z_]+=' \.env[^)]*\)", summary)
    assert not bare_greps, (
        f"display_summary still assigns from an unguarded grep pipeline: {bare_greps}. "
        "An absent optional key exits 1 under pipefail and set -e kills the install."
    )
    assert "summary_env_val" in summary, "expected the || true helper for optional .env reads"


def test_upgrade_tolerates_the_stale_network_race():
    """A routine `update` must not die half-way on a Docker daemon race.

    `docker compose down` removes containers then the network. The daemon
    sometimes keeps a stale endpoint record for an already-removed container, so
    network removal fails with "has active endpoints" while every container is
    gone. compose reports that as overall failure, which aborted the upgrade with
    the stack down and nothing brought back up -- and a user cannot restart the
    Docker daemon to recover.

    Hit during the v0.5.0 rehearsal at the real `opentranscribe.sh update` step.
    """
    source = MANAGER.read_text()
    assert "compose_down_for_upgrade" in source, (
        "the upgrade paths should use the race-tolerant teardown"
    )
    fn = source.split("compose_down_for_upgrade() {", 1)[1].split("\n}", 1)[0]
    assert "active endpoints" in source or "stale" in fn.lower()
    # Tolerating the race must NOT mean tolerating a real teardown failure.
    assert "ps -aq" in fn, "must verify no containers remain before continuing past a failed down"


def test_teardown_check_ignores_an_unrelated_opentranscribe_named_container(tmp_path: Path):
    """A failed ``down`` must be judged by THIS project's containers, not any ``opentranscribe-*``.

    The v0.6.0 rehearsal host runs ``opentranscribe-homepage`` (its own compose project). The old
    check took the project label off the first name-prefix match, so a ``down`` that merely lost the
    network-endpoint race was reported as "Teardown failed and 1 container(s) remain" and aborted
    the upgrade. Here ``down`` fails, the project owns nothing, and an unrelated container exists.
    """
    snippet = f"""
YELLOW=''; GREEN=''; RED=''; BLUE=''; NC=''
cd {tmp_path}
ot_drain_gpu_workers() {{ :; }}
recommend_pre_upgrade_backup() {{ :; }}
docker() {{
  if [ "$1" = compose ]; then
    case " $* " in
      *" down "*) return 1 ;;
      *" ps "*) return 0 ;;
    esac
  fi
  case " $* " in
    *"name=^opentranscribe-"*) echo opentranscribe_homepage ;;
    *"label=com.docker.compose.project=opentranscribe_homepage"*) echo abc123 ;;
  esac
  return 0
}}
{extract_function(MANAGER, "compose_down_for_upgrade")}
compose_down_for_upgrade "-f docker-compose.yml" && echo CONTINUED
"""
    out = run_shell(snippet)

    assert "Teardown failed" not in out, out
    assert "CONTINUED" in out, out


@pytest.mark.parametrize("has_backup", [True, False], ids=["with-backup", "no-backup"])
def test_the_upgrade_teardown_recommends_a_backup_before_anything_goes_down(
    tmp_path: Path, has_backup: bool
):
    """The upgrade migrates the database one way, and `--rollback`'s only remedy is a
    pre-upgrade backup, so the advice must be printed before `docker compose down` runs.

    Runs the REAL `compose_down_for_upgrade` (both `update` and `update-full` tear down
    through it) with `docker` and the GPU drain stubbed; the stub prints a marker for the
    teardown so the order is observable.
    """
    backups = tmp_path / "backups"
    backups.mkdir()
    if has_backup:
        (backups / "opentranscribe_backup_20261001_000000.sql").write_text("old")
        (backups / "opentranscribe_backup_20261013_000000.sql").write_text("new")
        os.utime(backups / "opentranscribe_backup_20261001_000000.sql", (1, 1))
    snippet = f"""
YELLOW=''; GREEN=''; RED=''; BLUE=''; NC=''
cd {tmp_path}
ot_drain_gpu_workers() {{ :; }}
docker() {{ echo "DOCKER $*"; return 0; }}
{extract_function(MANAGER, "recommend_pre_upgrade_backup")}
{extract_function(MANAGER, "compose_down_for_upgrade")}
compose_down_for_upgrade "-f docker-compose.yml"
"""
    out = run_shell(snippet)

    assert "./opentranscribe.sh backup" in out, out
    assert "DOCKER compose -f docker-compose.yml down" in out, out
    assert out.index("./opentranscribe.sh backup") < out.index("DOCKER compose"), out
    if has_backup:
        assert "Newest backup found: ./backups/opentranscribe_backup_20261013_000000.sql" in out
    else:
        assert "No backup found in ./backups." in out


@pytest.mark.parametrize(
    "command", ["compose_down_for_upgrade", "cmd_stop", "cmd_restart", "layout_stop_stack"]
)
def test_postgres_is_stopped_with_its_own_grace_before_a_teardown(tmp_path: Path, command: str):
    """A container made before the base file gave postgres a ``stop_grace_period`` keeps Docker's
    10 s through ``down``: the v0.7.0 upgrade rehearsal killed it mid-checkpoint and the next
    start's crash recovery failed the upgrade. Every application container stops first, so no task
    in flight loses the database under it."""
    grace = re.search(r"^OT_STOP_GRACE_DB=.*$", script_text(MANAGER), re.MULTILINE)
    assert grace
    gpu_grace = re.search(r'^: "\$\{OT_STOP_GRACE_GPU:=\d+\}"$', script_text(MANAGER), re.MULTILINE)
    assert gpu_grace
    snippet = f"""
YELLOW=''; GREEN=''; RED=''; BLUE=''; NC=''
cd {tmp_path}
check_environment() {{ :; }}
apply_deployment_pins() {{ :; }}
get_compose_files() {{ echo "-f docker-compose.yml"; }}
ensure_engine_secret() {{ :; }}
ot_drain_gpu_workers() {{ :; }}
recommend_pre_upgrade_backup() {{ :; }}
migrate_install_layout() {{ :; }}
fix_model_cache_permissions() {{ :; }}
up_wait_and_tidy() {{ :; }}
show_access_info() {{ :; }}
docker() {{
  case "$*" in
    *"ps --format"*) printf '%s\\n' "backend b1" "postgres p1" "redis r1" "minio m1" \
      "opensearch s1" "celery-nlp-worker n1" "retired-worker o1" ;;
    *) echo "DOCKER $*" >> docker.calls ;;
  esac
}}
{gpu_grace.group(0)}
{grace.group(0)}
{extract_function(MANAGER, "ot_stop_database")}
{extract_function(MANAGER, command)}
{command} "-f docker-compose.yml"
"""
    run_shell(snippet)
    calls = (tmp_path / "docker.calls").read_text().splitlines()

    apps = "DOCKER stop -t 30 b1 n1 o1"
    stop = "DOCKER compose -f docker-compose.yml stop -t 120 postgres"
    downs = [i for i, line in enumerate(calls) if " down" in line]
    assert downs and apps in calls and stop in calls, calls
    assert calls.index(apps) < calls.index(stop) < downs[0], calls


def test_upgrade_refuses_before_teardown_when_secrets_are_missing():
    """v0.5.0 enforces production secrets v0.4.x skipped -- refuse BEFORE `down`.

    Enforcement moved from fail-open to fail-closed (#284 A0.3): ENVIRONMENT now
    defaults to production, so a v0.4.x deployment that never set it skipped every
    production secret check and now gets all of them. The first symptom was the
    new backend exiting with "REDIS_PASSWORD is required in production
    environment" AFTER the stack had been torn down -- old stack stopped, new one
    refusing to boot (#410).

    The gate must therefore run before the teardown, on BOTH upgrade paths, and
    must respect the same relaxed-environment opt-out the backend uses.
    """
    source = MANAGER.read_text()
    assert "preflight_upgrade_env" in source

    fn = extract_function(MANAGER, "preflight_upgrade_env")
    assert "REDIS_PASSWORD" in extract_function(MANAGER, "preflight_check_secrets")
    assert "development" in fn, "must honour the relaxed-environment opt-out"

    # Ordering is the whole point: the check must precede the teardown. `update` and
    # `update-full` share one sequence, so gating that sequence gates both.
    sequence = extract_function(MANAGER, "run_upgrade_sequence")
    assert sequence.index("preflight_upgrade_env || exit 1") < sequence.index(
        "compose_down_for_upgrade"
    ), "the gate must run before the teardown"
    assert source.count("preflight_upgrade_env || exit 1") == 1
    for command in ("cmd_update", "cmd_update_full"):
        assert "run_upgrade_sequence" in extract_function(MANAGER, command), (
            f"{command} must be gated by the shared upgrade sequence"
        )


def test_base_compose_does_not_blank_the_baked_version():
    """The bare `- APP_VERSION` form overrode the image's baked ENV with "".

    Only opentr.sh (a git checkout) exports APP_VERSION. A real deployment runs
    opentranscribe.sh or plain `docker compose`, so Compose forwarded an EMPTY
    value and every production container reported its version as "unknown" --
    defeating the --build-arg contract one layer further out, and silently
    disabling AboutModal's version-mismatch warning (#411).

    `${APP_VERSION:-}` is equally wrong: it injects an empty string just the same.
    """
    base = (REPO_ROOT / "docker-compose.yml").read_text()
    code = "\n".join(line for line in base.splitlines() if not line.lstrip().startswith("#"))
    assert not re.search(r"^\s+- APP_VERSION\s*$", code, re.MULTILINE), (
        "base compose forwards the host's APP_VERSION, blanking the image's baked value"
    )
    assert not re.search(r"APP_VERSION:\s*\$\{APP_VERSION:-\}", code), (
        "base compose injects an empty APP_VERSION, which is the same bug"
    )

    # Dev genuinely needs it: bind-mounted source over a possibly stale image.
    override = (REPO_ROOT / "deploy/compose/dev/docker-compose.dev.yml").read_text()
    assert "APP_VERSION" in override, "dev override should still supply APP_VERSION"


def test_skip_is_not_counted_as_a_failure():
    """A deliberate "not applicable" must not read as a failing release gate.

    as_record's else-branch treated SKIP as FAIL, so a correctly hardened
    deployment that does not serve openapi.json made the route-diff check appear
    to fail.
    """
    assertions = (REPO_ROOT / "scripts" / "release-tests" / "lib" / "assertions.sh").read_text()
    assert "as_skip" in assertions, "SKIP is still counted as a failure"
