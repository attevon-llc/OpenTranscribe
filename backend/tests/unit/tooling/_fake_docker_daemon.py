"""A stateful fake ``docker`` daemon on PATH for the release-harness shell tests.

``state.json`` holds containers, volumes and networks with their compose project and labels; the
fake answers the ``ps``/``stop``/``rm``/``volume``/``network``/``run`` calls ``lib/guardrails.sh``
and ``lib/stack-ownership.sh`` make, refuses what the real daemon refuses (``rm`` of a running
container, ``volume rm`` of a held volume) and logs every call. The live-data marker probe
(``docker run ... -v VOL:/probe:ro ... test -e``) answers from the volume's ``marker`` field;
``inspect --format`` answers a ``.Config.Labels`` lookup from the container's labels and project, and
``port`` lists a container's optional ``ports``.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[4]
GUARDRAILS = REPO / "scripts" / "release-tests" / "lib" / "guardrails.sh"
RT_LABEL = "com.opentranscribe.release-test"
BASH = shutil.which("bash") or "/bin/bash"

# The fake daemon: state.json holds containers {name: {project, labels, volumes, running}},
# volumes {name: {project, labels, marker}} and networks {name: project}. Every call is logged.
FAKE_DOCKER = r"""#!__PY__
import json, os, sys, time
state_path = os.environ["FAKE_DOCKER_STATE"]
with open(os.environ["FAKE_DOCKER_LOG"], "a") as log:
    log.write(" ".join(sys.argv[1:]) + "\n")
def load():
    with open(state_path) as f:
        return json.load(f)
def save(s):
    tmp = state_path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(s, f)
    os.replace(tmp, state_path)
def filters(argv):
    out, i = [], 0
    while i < len(argv):
        if argv[i] == "--filter":
            out.append(argv[i + 1]); i += 2
        else:
            i += 1
    return out
def label_ok(labels, project, flt):
    for f in flt:
        if not f.startswith("label="):
            continue
        kv = f[len("label="):]
        if "=" in kv:
            k, v = kv.split("=", 1)
            if k == "com.docker.compose.project":
                if project != v: return False
            elif labels.get(k) != v: return False
        elif kv != "com.docker.compose.project" and kv not in labels:
            return False
    return True
a = sys.argv[1:]
s = load()
if a[0] == "version":
    print("linux/amd64"); sys.exit(0)
if a[0] == "info":
    print("/var/lib/docker"); sys.exit(0)
if a[0] == "ps":
    allc = "-a" in a or "-aq" in a
    flt = filters(a)
    for name, c in sorted(s["containers"].items()):
        if not allc and not c["running"]:
            continue
        if not label_ok(c["labels"], c["project"], flt):
            continue
        vol = [f[len("volume="):] for f in flt if f.startswith("volume=")]
        if vol and vol[0] not in c["volumes"]:
            continue
        if any(f.startswith("name=") for f in flt):
            continue
        print(name)
    sys.exit(0)
if a[0] == "stop":
    time.sleep(float(os.environ.get("FAKE_DOCKER_STOP_DELAY", "0")))
    s = load()
    for n in a[1:]:
        if n in s["containers"]:
            s["containers"][n]["running"] = False
    save(s); sys.exit(0)
if a[0] == "rm":
    rc = 0
    for n in a[1:]:
        if n.startswith("-"): continue
        c = s["containers"].get(n)
        if c is None or c["running"]:
            rc = 1; continue
        del s["containers"][n]
    save(s); sys.exit(rc)
if a[0] == "inspect":
    c = s["containers"].get(a[1])
    if c is None: sys.exit(1)
    fmt = a[a.index("--format") + 1] if "--format" in a else ""
    if 'index .Config.Labels "' in fmt:
        key = fmt.split('index .Config.Labels "', 1)[1].split('"', 1)[0]
        value = c["project"] if key == "com.docker.compose.project" else c["labels"].get(key)
        print(value or "<no value>")
        sys.exit(0)
    print(f"/{a[1]} state={'running' if c['running'] else 'exited'} exit=0 restarts=0 oom=false error=")
    sys.exit(0)
if a[0] == "port":
    c = s["containers"].get(a[1])
    if c is None: sys.exit(1)
    for p in c.get("ports", []):
        print(f"{p}/tcp -> 0.0.0.0:{p}")
    sys.exit(0)
if a[0] == "logs":
    print("log of " + a[-1]); sys.exit(0)
if a[0] == "volume":
    sub = a[1]
    if sub == "ls":
        flt = filters(a)
        for name, v in sorted(s["volumes"].items()):
            if label_ok(v["labels"], v["project"], flt):
                print(name)
        sys.exit(0)
    if sub == "inspect":
        v = s["volumes"].get(a[2])
        if v is None: sys.exit(1)
        fmt = a[a.index("--format") + 1] if "--format" in a else ""
        if "com.opentranscribe.release-test" in fmt:
            print(v["labels"].get("com.opentranscribe.release-test", "<no value>"))
        elif "com.docker.compose.project" in fmt:
            print(v["project"])
        sys.exit(0)
    if sub == "rm":
        n = a[2]
        if n not in s["volumes"]: sys.exit(1)
        if any(n in c["volumes"] for c in s["containers"].values()):
            print(f"volume {n} is in use", file=sys.stderr); sys.exit(1)
        del s["volumes"][n]; save(s); sys.exit(0)
if a[0] == "network":
    if a[1] == "ls":
        flt = filters(a)
        for name, proj in sorted(s["networks"].items()):
            if label_ok({}, proj, flt):
                print(name)
        sys.exit(0)
    if a[1] == "rm":
        s["networks"].pop(a[2], None); save(s); sys.exit(0)
    if a[1] == "inspect":
        sys.exit(0 if a[2] in s["networks"] else 1)
if a[0] == "run":
    # the live-data marker probe: -v VOL:/probe:ro ... test -e /probe/.opentranscribe-live-data
    vol = a[a.index("-v") + 1].split(":", 1)[0]
    v = s["volumes"].get(vol)
    if v is None: sys.exit(125)
    sys.exit(0 if v["marker"] else 1)
sys.exit(9)
"""


def stack(project: str, label: str | None, names: list[str], vols: list[str]) -> dict:
    labels = {RT_LABEL: label} if label else {}
    return {
        "containers": {
            n: {"project": project, "labels": labels, "volumes": vols, "running": True}
            for n in names
        },
        "volumes": {v: {"project": project, "labels": dict(labels), "marker": False} for v in vols},
        "networks": {f"{project}_default": project},
    }


def merge(*stacks: dict) -> dict:
    out: dict = {"containers": {}, "volumes": {}, "networks": {}}
    for st in stacks:
        for key in out:
            out[key].update(st[key])
    return out


UPGRADE_LEFTOVER = stack(
    "opentranscribe",
    "upgrade",
    ["opentranscribe-backend", "opentranscribe-postgres", "opentranscribe-ot-engine-1"],
    ["opentranscribe_postgres_data", "opentranscribe_minio_data", "opentranscribe_playback_cache"],
)


class Host:
    """A throwaway runs dir, an owners dir, a fake daemon and a bash runner."""

    def __init__(self, tmp_path: Path, state: dict) -> None:
        self.tmp = tmp_path
        self.runs = tmp_path / "runs"
        self.runs.mkdir()
        self.owners = self.runs / ".stack-owners"
        self.bindir = tmp_path / "bin"
        self.bindir.mkdir()
        fake = self.bindir / "docker"
        fake.write_text(FAKE_DOCKER.replace("__PY__", sys.executable), encoding="utf-8")
        fake.chmod(0o755)
        self.state_path = tmp_path / "state.json"
        self.state_path.write_text(json.dumps(state), encoding="utf-8")
        self.log = tmp_path / "docker.log"
        self.log.touch()
        self.repo_env = tmp_path / "repo.env"
        self.repo_env.write_text("A=1\n", encoding="utf-8")
        self.compose_dir = tmp_path / "no-compose"
        self.compose_dir.mkdir()

    @property
    def state(self) -> dict:
        data: dict = json.loads(self.state_path.read_text(encoding="utf-8"))
        return data

    def env(self, **extra: str) -> dict[str, str]:
        env = {
            **os.environ,
            "PATH": f"{self.bindir}:{os.environ['PATH']}",
            "FAKE_DOCKER_STATE": str(self.state_path),
            "FAKE_DOCKER_LOG": str(self.log),
            "OT_TEST_RUNS_DIR": str(self.runs),
            "GR_OWNERS_DIR": str(self.owners),
            "GR_OWNED_STAMP": str(self.tmp / "owned-stamp"),
            "GR_REPO_ENV": str(self.repo_env),
            "GR_REPO_ROOT": str(self.compose_dir),
            "REPO_ROOT": str(REPO),
            "OT_RELEASE_TEST_YES": "1",
        }
        for key in ("OT_RELEASE_TEST_TEARDOWN_ON_EXIT", "OT_RELEASE_TEST_RESET_VOLUMES"):
            env.pop(key, None)
        env.update(extra)
        return env

    def scenario_script(self, scenario: str, body: str) -> str:
        root = self.runs / f"ot-reltest-{scenario}-1"
        return f"""
export TEST_SCENARIO={scenario} TEST_PROJECT_NAME=ot-reltest-{scenario} TEST_ROOT={root}
export TEST_LABEL={RT_LABEL}={scenario} TEST_PORTS=""
source "{GUARDRAILS}"
# Host facts the fake daemon cannot answer; everything else in gr_preflight is the real code.
gr_check_disk_space() {{ :; }}
gr_check_ports_free() {{ :; }}
{body}
"""

    def run(self, script: str, **extra: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(  # fixed argv: bash running the repo's guardrails
            [BASH, "-c", script], env=self.env(**extra), capture_output=True, text=True, timeout=120
        )

    def record(self, project: str, *, run: str = "rehearse-dead", root: Path | None = None) -> Path:
        """An ownership record exactly as gr_claim_scenario_stack writes one, owner gone."""
        self.owners.mkdir(exist_ok=True)
        rec = self.owners / f"{project}.owner"
        rec.write_text(
            f"project={project}\nrun={run}\nscenario=upgrade\nlabel={RT_LABEL}=upgrade\n"
            f"test_root={root or ''}\npid=999999\nstarted=2026-12-10T12:17:45Z\n",
            encoding="utf-8",
        )
        (self.owners / f"{project}.lock").touch()
        return rec
