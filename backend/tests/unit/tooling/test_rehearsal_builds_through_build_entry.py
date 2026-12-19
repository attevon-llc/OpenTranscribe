"""A rehearsal scenario builds a missing image through the ONE build entry, never `docker build` (RH-5).

Scenarios A, B and C each kept a private `docker build` (and `engine-image-build.sh`) fallback for a
tag the build stage had not produced. That was a second build definition beside Bake
(`scripts/build/docker-bake.hcl`): its build args, target and labels could drift from the release's,
and a missing engine tag compiled the engine again by a different route. A missing tag now goes to
`scripts/build/docker-build-push.sh <component>` with the arguments `40-build.sh`'s `build_leg` uses
for the host leg. Every scenario also proves the images it runs are the build stage's own legs
(`.release/<v>/legs.tsv`) by image ID when that record exists, and Scenario A checks its engine.

Each phase is driven for real, against a fake `docker` and a fake build entry in a scratch REPO_ROOT,
so the host's daemon and images never answer.
"""

from __future__ import annotations

import re
import subprocess
import textwrap
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

REPO_ROOT = Path(__file__).resolve().parents[4]
TESTS_DIR = REPO_ROOT / "scripts" / "release-tests"
GUARDRAILS = TESTS_DIR / "lib" / "guardrails.sh"
FRESH = TESTS_DIR / "test-fresh-install.sh"
UPGRADE_SETUP = TESTS_DIR / "lib" / "upgrade-phases-setup.sh"
LITE = TESTS_DIR / "test-lite-mode.sh"
TAG = "v9.9.9"

#: A fake daemon: `image inspect` answers for the tags listed in $FAKE_PRESENT (one per line, with
#: the ID and revision label beside it), `version` names the platform, and anything that would
#: build an image is recorded and refused.
_FAKE_DOCKER = r"""#!/bin/bash
echo "docker $*" >> "$FAKE_LOG"
case "$1" in
  version) echo linux/amd64; exit 0 ;;
  build|buildx|builder) echo "BUILD $*" >> "$FAKE_LOG"; exit 97 ;;
  image)
    [[ "$2" == inspect ]] || exit 0
    ref="$3"
    row="$(awk -v r="$ref" '$1 == r' "$FAKE_PRESENT" 2>/dev/null)"
    [[ -n "$row" ]] || { echo "Error: No such image: $ref" >&2; exit 1; }
    if [[ "$*" == *'.Id'* ]]; then
      awk '{print $2}' <<<"$row"
    elif [[ "$*" == *revision* ]]; then
      awk '{print $3}' <<<"$row"
    else
      echo '[{}]'
    fi
    exit 0 ;;
esac
exit 0
"""

#: The one build entry, faked: records the call and its environment, then "builds" the bare tag the
#: real entry's local mode writes (build_tag_args: repo:VERSION and the leg tag).
_FAKE_ENTRY = r"""#!/bin/bash
echo "ENTRY $* PLATFORMS=${PLATFORMS:-} BUILD_MODE=${BUILD_MODE:-} PUSH_LATEST=${PUSH_LATEST:-} SKIP_SECURITY_SCAN=${SKIP_SECURITY_SCAN:-} VERSION=${VERSION:-} CWD=$PWD" >> "$FAKE_LOG"
repo="$(awk -F'\t' -v c="$1" '$1 == c {print $2}' "$FAKE_REPOS")"
echo "${repo}:${VERSION} sha256:built-$1 $FAKE_HEAD" >> "$FAKE_PRESENT"
"""


def _list_repos() -> str:
    """The real component -> repository table the build stage reads, so the fake cannot drift."""
    return subprocess.run(
        [str(REPO_ROOT / "scripts/security/security-scan.sh"), "list-repos"],
        capture_output=True,
        text=True,
        check=True,
        timeout=120,
    ).stdout


class Host:
    """A scratch REPO_ROOT with the fake entry, a fake docker on PATH and the image table."""

    def __init__(self, tmp_path: Path, present: dict[str, str] | None = None) -> None:
        self.root = tmp_path / "repo"
        self.bindir = tmp_path / "bin"
        self.log = tmp_path / "calls.log"
        self.present = tmp_path / "present.txt"
        self.repos = tmp_path / "repos.tsv"
        for d in (self.root / "scripts/build", self.root / "scripts/security", self.bindir):
            d.mkdir(parents=True, exist_ok=True)
        subprocess.run(["git", "init", "-q", str(self.root)], check=True, timeout=60)
        subprocess.run(
            ["git", "-C", str(self.root), "-c", "user.email=t@t", "-c", "user.name=t"]
            + ["commit", "-q", "--allow-empty", "-m", "init"],
            check=True,
            timeout=60,
        )
        self.head = subprocess.run(
            ["git", "-C", str(self.root), "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            check=True,
            timeout=60,
        ).stdout.strip()
        self.repos.write_text(_list_repos(), encoding="utf-8")
        self._exe(self.bindir / "docker", _FAKE_DOCKER)
        self._exe(self.root / "scripts/build/docker-build-push.sh", _FAKE_ENTRY)
        self._exe(
            self.root / "scripts/security/security-scan.sh", f'#!/bin/bash\ncat "{self.repos}"\n'
        )
        rows = [f"{ref} {image_id} {self.head}" for ref, image_id in (present or {}).items()]
        self.present.write_text("".join(f"{r}\n" for r in rows), encoding="utf-8")
        self.log.write_text("", encoding="utf-8")

    @staticmethod
    def _exe(path: Path, body: str) -> None:
        path.write_text(body, encoding="utf-8")
        path.chmod(0o755)

    def run(self, body: str, **env: str) -> subprocess.CompletedProcess[str]:
        exports = "\n".join(f'export {k}="{v}"' for k, v in env.items())
        harness = textwrap.dedent(f"""
            set -uo pipefail
            export TEST_SCENARIO=probe TEST_PROJECT_NAME=ot-reltest-probe
            export TEST_ROOT="{self.root.parent}/testroot" TEST_PORTS=""
            export TEST_LABEL=com.opentranscribe.release-test=probe
            export REPO_ROOT="{self.root}"
            export PATH="{self.bindir}:$PATH"
            export FAKE_LOG="{self.log}" FAKE_PRESENT="{self.present}"
            export FAKE_REPOS="{self.repos}" FAKE_HEAD="{self.head}"
            mkdir -p "$TEST_ROOT"
            {exports}
            source "{GUARDRAILS}"
            trap - EXIT
        """)
        return subprocess.run(
            ["bash", "-c", harness + body],
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )

    def calls(self) -> list[str]:
        return self.log.read_text(encoding="utf-8").splitlines()

    def entry_calls(self) -> list[str]:
        return [c for c in self.calls() if c.startswith("ENTRY ")]


def _phase(path: Path, name: str) -> str:
    """One phase function's source, extracted from the real scenario file."""
    text = path.read_text(encoding="utf-8")
    match = re.search(rf"^{name}\(\) \{{\n.*?^\}}\n", text, re.S | re.M)
    assert match, f"{name} not found in {path.name}"
    return match.group(0)


def _image(suffix: str) -> str:
    return f"davidamacey/opentranscribe-{suffix}:{TAG}"


# ─── the helper ─────────────────────────────────────────────────────────────


def test_an_absent_tag_calls_the_build_entry_as_the_build_stage_does(tmp_path: Path) -> None:
    host = Host(tmp_path, {_image("frontend"): "sha256:f"})
    proc = host.run(f"gr_build_missing_release_images {TAG} backend-lite frontend engine-lite")
    assert proc.returncode == 0, proc.stderr
    entries = host.entry_calls()
    assert [e.split()[1] for e in entries] == ["lite", "engine-lite"], entries
    for entry in entries:
        assert "PLATFORMS=linux/amd64 BUILD_MODE=local PUSH_LATEST=false" in entry, entry
        assert f"SKIP_SECURITY_SCAN=true VERSION={TAG} CWD={host.root}" in entry, entry
    assert not [c for c in host.calls() if c.startswith("BUILD ")], host.calls()


def test_present_tags_build_nothing(tmp_path: Path) -> None:
    """CONTROL: a helper that always built would pass the test above."""
    host = Host(tmp_path, {_image(s): f"sha256:{s}" for s in ("backend", "frontend")})
    proc = host.run(f"gr_build_missing_release_images {TAG} backend frontend")
    assert proc.returncode == 0, proc.stderr
    assert host.entry_calls() == []


def test_an_entry_that_leaves_no_tag_is_fatal(tmp_path: Path) -> None:
    host = Host(tmp_path)
    Host._exe(host.root / "scripts/build/docker-build-push.sh", "#!/bin/bash\nexit 0\n")
    proc = host.run(f"gr_build_missing_release_images {TAG} docs; echo REACHED")
    assert proc.returncode != 0 and "REACHED" not in proc.stdout
    assert "left no" in proc.stderr, proc.stderr


# ─── the three scenario phases ──────────────────────────────────────────────

_PHASES = [
    (FRESH, "phase_01_build_local_images", ["backend", "frontend", "engine", "docs"]),
    (UPGRADE_SETUP, "phase_01_build_local_images", ["backend", "frontend", "engine"]),
    (UPGRADE_SETUP, "phase_01b_build_docs_image", ["docs"]),
    (LITE, "phase_01_build_lite_images", ["lite", "frontend", "engine-lite"]),
]


@pytest.mark.parametrize(("path", "phase", "components"), _PHASES)
def test_each_scenario_builds_missing_tags_through_the_entry_only(
    tmp_path: Path, path: Path, phase: str, components: list[str]
) -> None:
    """Every tag absent: each is built by the entry, once, and `docker build` is never reached."""
    host = Host(tmp_path)
    body = _phase(path, phase) + f"\nLOCAL_IMAGE_TAG={TAG}\nUSE_HUB_IMAGES=false\n{phase}\n"
    host.run(body)
    assert not [c for c in host.calls() if c.startswith("BUILD ")], (
        f"{path.name}:{phase} still builds with a private `docker build`:\n"
        + "\n".join(host.calls())
    )
    assert sorted(e.split()[1] for e in host.entry_calls()) == sorted(components), host.calls()


def test_no_scenario_keeps_a_second_build_definition() -> None:
    for path in (FRESH, UPGRADE_SETUP, LITE):
        text = path.read_text(encoding="utf-8")
        assert not re.search(r"^\s*docker build\b", text, re.M), path.name
        assert "engine-image-build.sh" not in re.sub(r"^\s*#.*$", "", text, flags=re.M), path.name


# ─── the images are the build stage's own legs ──────────────────────────────


def _legs(host: Host, rows: dict[str, str]) -> Path:
    legs = host.root / ".release" / TAG / "legs.tsv"
    legs.parent.mkdir(parents=True, exist_ok=True)
    lines = [
        f"x\tdavidamacey/opentranscribe-{s}\tlinux/amd64\tdavidamacey/opentranscribe-{s}:{TAG}-x-amd64\t{i}"
        for s, i in rows.items()
    ]
    legs.write_text("".join(f"{line}\n" for line in lines), encoding="utf-8")
    return legs


_CHECK = (
    f"if gr_assert_release_images_are_the_code_under_test {TAG} backend engine; "
    "then echo RESULT=ACCEPTED; else echo RESULT=REFUSED; fi"
)


def test_images_equal_to_legs_tsv_are_accepted(tmp_path: Path) -> None:
    host = Host(tmp_path, {_image("backend"): "sha256:b", _image("engine"): "sha256:e"})
    _legs(host, {"backend": "sha256:b", "engine": "sha256:e"})
    proc = host.run(_CHECK)
    assert "RESULT=ACCEPTED" in proc.stdout, proc.stderr


def test_an_image_that_is_not_the_recorded_leg_is_refused(tmp_path: Path) -> None:
    host = Host(tmp_path, {_image("backend"): "sha256:b", _image("engine"): "sha256:rebuilt"})
    _legs(host, {"backend": "sha256:b", "engine": "sha256:e"})
    proc = host.run(_CHECK)
    assert "RESULT=ACCEPTED" not in proc.stdout
    assert "sha256:rebuilt" in proc.stderr and "legs.tsv" in proc.stderr, proc.stderr


def test_a_component_missing_from_legs_tsv_is_refused(tmp_path: Path) -> None:
    host = Host(tmp_path, {_image("backend"): "sha256:b", _image("engine"): "sha256:e"})
    _legs(host, {"backend": "sha256:b"})
    proc = host.run(_CHECK)
    assert "RESULT=ACCEPTED" not in proc.stdout
    assert "no linux/amd64 leg" in proc.stderr, proc.stderr


def test_no_legs_tsv_is_said_and_the_revision_check_still_decides(tmp_path: Path) -> None:
    host = Host(tmp_path, {_image("backend"): "sha256:b", _image("engine"): "sha256:e"})
    proc = host.run(_CHECK)
    assert "RESULT=ACCEPTED" in proc.stdout, proc.stderr
    assert "no build-stage record" in proc.stdout + proc.stderr


def test_scenario_a_attributes_its_engine_image() -> None:
    calls = re.findall(
        r"gr_assert_release_images_are_the_code_under_test (.*)", FRESH.read_text(encoding="utf-8")
    )
    assert calls and all("engine" in c.split() for c in calls), calls
