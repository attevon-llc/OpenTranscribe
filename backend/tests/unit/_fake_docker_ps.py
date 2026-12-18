"""The shared head of the fake ``docker`` executables the smoke-script tests put on ``PATH``.

``scripts/engine/engine-smoke.sh`` and ``scripts/test/lite-smoke.sh`` both list a compose project's containers
with ``docker ps``; the fake answers that the same way for both and each test appends the branches
(``elif a[0] == ...``) its script also calls.
"""

FAKE_DOCKER_HEAD = r"""#!/usr/bin/env python3
import json, os, sys
cs = json.load(open(os.environ["FAKE_DOCKER_MODEL"]))
st = json.load(open(os.environ["FAKE_ENGINE_STATE"])) if "FAKE_ENGINE_STATE" in os.environ else {}
a = sys.argv[1:]
if a[0] == "ps":
    proj = [x.split("=", 2)[2] for x in a if x.startswith("label=com.docker.compose.project=")]
    rows = [c for c in cs if not proj or c["project"] == proj[0]]
    fmt = a[a.index("--format") + 1] if "--format" in a else ""
    for c in rows:
        if "-q" in a:
            print(c["name"])
        elif "\t" in fmt:
            print("\t".join([c["name"], c["project"], c["service"], "running", "/w", "", "1"]))
        else:
            print(c["service"], c["name"])
"""
