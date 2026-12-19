"""A namespaced rehearsal scenario's guards and cleanup act on its namespace only (plan 7.2 proofs).

A-tiny, A-small, the older B hops and C run beside the stock chain (B newest hop, A standard),
each under `OT_SCENARIO_NS=ot-reltest-<name>`. The release-test label is per SCENARIO
(`release-test=fresh-install` on A-standard, A-tiny and A-small alike), so a label-only cleanup
of one would remove the others mid-run. These drive the REAL `lib/guardrails.sh` against a fake
`docker` that holds a small in-memory host and logs every mutating call.
"""

from __future__ import annotations

import json
import os
import socket
import subprocess
import textwrap
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[4]
LIB = REPO_ROOT / "scripts" / "release-tests" / "lib"

#: Answers the docker calls the guards make from a JSON host description; logs stop/rm calls.
FAKE_DOCKER = textwrap.dedent(
    r"""
    #!/usr/bin/env python3
    import json, os, sys
    host = json.load(open(os.environ["FAKE_HOST"]))
    log = open(os.environ["FAKE_LOG"], "a")
    args = sys.argv[1:]

    def matches(item, filters):
        for f in filters:
            key, _, value = f.partition("=")
            if key == "label":
                k, _, v = value.partition("=")
                if item.get("labels", {}).get(k) != v if v else k not in item.get("labels", {}):
                    return False
            elif key == "name" and value.lstrip("^").rstrip("$") not in item["name"]:
                return False
        return True

    def filters_of(a):
        return [a[i + 1] for i, x in enumerate(a) if x == "--filter"]

    def fmt_of(a):
        return a[a.index("--format") + 1] if "--format" in a else ""

    if args[:1] == ["ps"]:
        rows = [c for c in host["containers"] if ("-a" in args or c["running"])]
        rows = [c for c in rows if matches(c, filters_of(args))]
        for c in rows:
            print(c["id"] if "-q" in args or "-aq" in args else c["name"])
    elif args[:1] == ["inspect"]:
        c = next((c for c in host["containers"] if args[1] in (c["id"], c["name"])), None)
        if c is None:
            sys.exit(1)
        print(c.get("labels", {}).get("com.docker.compose.project", "<no value>"))
    elif args[:2] == ["volume", "ls"]:
        for v in host["volumes"]:
            if matches(v, filters_of(args)):
                print(v["name"])
    elif args[:2] == ["volume", "inspect"]:
        v = next((v for v in host["volumes"] if v["name"] == args[2]), None)
        if v is None:
            sys.exit(1)
        print(v.get("labels", {}).get("com.docker.compose.project", "<no value>"))
    elif args[:1] in (["stop"], ["rm"]) or args[:2] == ["volume", "rm"]:
        log.write(" ".join(args) + "\n")
    """
).lstrip()


def _container(cid: str, name: str, project: str, running: bool = True) -> dict:
    return {
        "id": cid,
        "name": name,
        "running": running,
        "labels": {
            "com.docker.compose.project": project,
            "com.opentranscribe.release-test": "fresh-install",
        },
    }


def _volume(name: str, project: str) -> dict:
    return {
        "name": name,
        "labels": {
            "com.docker.compose.project": project,
            "com.opentranscribe.release-test": "fresh-install",
        },
    }


#: The stock chain's A-standard, this test's A-tiny and a sibling A-small, all up at once.
PARALLEL_HOST = {
    "containers": [
        _container("s1", "opentranscribe-backend", "opentranscribe"),
        _container("t1", "ot-reltest-a-tiny-backend", "ot-reltest-a-tiny"),
        _container("m1", "ot-reltest-a-small-backend", "ot-reltest-a-small"),
    ],
    "volumes": [
        _volume("opentranscribe_postgres_data", "opentranscribe"),
        _volume("ot-reltest-a-tiny_postgres_data", "ot-reltest-a-tiny"),
        _volume("ot-reltest-a-small_postgres_data", "ot-reltest-a-small"),
    ],
}


def _run(tmp_path: Path, body: str, host: dict, namespace: str = "") -> tuple[int, str, str]:
    bindir = tmp_path / "bin"
    bindir.mkdir(exist_ok=True)
    (bindir / "docker").write_text(FAKE_DOCKER, encoding="utf-8")
    (bindir / "docker").chmod(0o755)
    (tmp_path / "host.json").write_text(json.dumps(host), encoding="utf-8")
    log = tmp_path / "docker.log"
    log.write_text("", encoding="utf-8")
    runs = tmp_path / "runs"
    runs.mkdir(exist_ok=True)
    env = {
        "PATH": f"{bindir}:{os.environ['PATH']}",
        "HOME": str(tmp_path),
        "FAKE_HOST": str(tmp_path / "host.json"),
        "FAKE_LOG": str(log),
        "OT_TEST_RUNS_DIR": str(runs),
        "REPO_ROOT": str(REPO_ROOT),
        "GR_REPO_ROOT": str(REPO_ROOT),
        "TEST_SCENARIO": "fresh-install",
        "TEST_ROOT": str(runs / "root"),
        "TEST_LABEL": "com.opentranscribe.release-test=fresh-install",
    }
    if namespace:
        env["OT_SCENARIO_NS"] = namespace
        env["TEST_PROJECT_NAME"] = namespace
    else:
        env["TEST_PROJECT_NAME"] = "ot-reltest-fresh"
    script = f'source "{LIB}/guardrails.sh"\n{body}'
    proc = subprocess.run(
        ["bash", "-c", script], capture_output=True, text=True, timeout=60, env=env, check=False
    )
    return proc.returncode, proc.stdout + proc.stderr, log.read_text(encoding="utf-8")


@pytest.mark.unit
def test_namespaced_ownership_filter_keeps_only_its_namespace(tmp_path: Path) -> None:
    ids = "s1\nt1\nm1"
    rc, out, _ = _run(
        tmp_path,
        f"printf '{ids}\\n' | gr_keep_own_project container",
        PARALLEL_HOST,
        "ot-reltest-a-tiny",
    )
    assert rc == 0, out
    assert out.split() == ["t1"], out


@pytest.mark.unit
def test_stock_ownership_filter_never_reaches_a_namespace(tmp_path: Path) -> None:
    rc, out, _ = _run(
        tmp_path, "printf 's1\\nt1\\nm1\\n' | gr_keep_own_project container", PARALLEL_HOST
    )
    assert rc == 0, out
    assert out.split() == ["s1"], out


@pytest.mark.unit
def test_namespaced_teardown_removes_only_its_namespace(tmp_path: Path) -> None:
    rc, out, log = _run(tmp_path, "gr_cleanup 0", PARALLEL_HOST, "ot-reltest-a-tiny")
    removed = log.split()
    assert "t1" in removed and "ot-reltest-a-tiny_postgres_data" in removed, (out, log)
    for other in ("s1", "m1", "opentranscribe_postgres_data", "ot-reltest-a-small_postgres_data"):
        assert other not in removed, (other, log)
    assert "opentranscribe-backend" not in log and "opentranscribe_" not in log, log


@pytest.mark.unit
def test_stock_teardown_leaves_every_namespace_alone(tmp_path: Path) -> None:
    _, out, log = _run(tmp_path, "gr_cleanup 0", PARALLEL_HOST)
    removed = log.split()
    assert "s1" in removed, (out, log)
    assert not {"t1", "m1"} & set(removed), log
    assert "ot-reltest-a-tiny_postgres_data" not in removed, log
    assert "ot-reltest-a-small_postgres_data" not in removed, log


@pytest.mark.unit
def test_namespaced_preflight_ignores_the_running_stock_chain(tmp_path: Path) -> None:
    host = {"containers": [PARALLEL_HOST["containers"][0]], "volumes": []}
    rc, out, _ = _run(tmp_path, "gr_check_container_names", host, "ot-reltest-a-tiny")
    assert rc == 0, out
    rc, out, _ = _run(tmp_path, "gr_check_container_names", host)
    assert rc != 0 and "opentranscribe-backend" in out, "the stock guard must still refuse"


@pytest.mark.unit
def test_namespaced_preflight_refuses_its_own_leftover(tmp_path: Path) -> None:
    rc, out, _ = _run(tmp_path, "gr_check_container_names", PARALLEL_HOST, "ot-reltest-a-tiny")
    assert rc != 0 and "ot-reltest-a-tiny-backend" in out, out
    assert "ot-reltest-a-small-backend" not in out, "a sibling namespace is not this run's leftover"


@pytest.mark.unit
def test_namespaced_name_collision_set_is_the_namespace(tmp_path: Path) -> None:
    host = {
        "containers": [
            _container("s1", "opentranscribe-postgres", "opentranscribe"),
            _container("t1", "ot-reltest-a-tiny-postgres", "elsewhere"),
        ],
        "volumes": [],
    }
    rc, out, _ = _run(tmp_path, 'gr_colliding_container_names "-a"', host, "ot-reltest-a-tiny")
    assert rc == 0, out
    assert out.split() == ["ot-reltest-a-tiny-postgres"], out


@pytest.mark.unit
def test_two_namespaced_scenarios_on_one_block_are_refused(tmp_path: Path) -> None:
    """The second scenario given the first's block finds its ports bound and refuses."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as held:
        held.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        held.bind(("127.0.0.1", 0))
        held.listen()
        port = held.getsockname()[1]
        offset = port - 5173
        if offset < 0:
            pytest.fail(f"the kernel handed out port {port}, below the stock range")
        body = f"sc_export_port_block {offset}; TEST_PORTS=''; gr_check_ports_free"
        rc, out, _ = _run(tmp_path, body, {"containers": [], "volumes": []}, "ot-reltest-a-tiny")
    assert rc != 0 and str(port) in out, out


@pytest.mark.unit
def test_namespaced_ownership_stamp_is_per_namespace(tmp_path: Path) -> None:
    rc, out, _ = _run(
        tmp_path, 'echo "$GR_OWNED_STAMP"', {"containers": [], "volumes": []}, "ot-reltest-c"
    )
    assert rc == 0 and out.strip().endswith(".owned-stock-resources-ot-reltest-c"), out
    rc, out, _ = _run(tmp_path, 'echo "$GR_OWNED_STAMP"', {"containers": [], "volumes": []})
    assert out.strip().endswith(".owned-stock-resources"), out
