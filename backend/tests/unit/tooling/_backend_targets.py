"""The two images of ``backend/Dockerfile.prod`` as the text a reader of one image would see.

The file has two build targets, ``cuda`` (the default, last stage) and ``lite``, both
``FROM runtime-base`` (Docker docs, "Multi-stage builds": with ``--target`` BuildKit "only
builds the stages that the target stage depends on"). Tests written when each image had its
own Dockerfile read "the last stage" as the runtime. :func:`target_text` gives them that view:
the other target's stage is dropped and the target's ``FROM runtime-base`` chain is folded into
one stage, so the last ``FROM`` starts everything the image runs.
"""

from __future__ import annotations

import re
from pathlib import Path

DOCKERFILE = Path(__file__).resolve().parents[3] / "Dockerfile.prod"
TARGETS = ("cuda", "lite")
#: Test-facing name of each target's image, the old file name kept for readable ids.
NAMES = {"cuda": "Dockerfile.prod", "lite": "Dockerfile.lite"}

_FROM = re.compile(r"^FROM\s+(?:--platform=\S+\s+)?(\S+)(?:\s+AS\s+(\S+))?", re.IGNORECASE)


def _stages(text: str) -> list[tuple[str | None, str, list[str]]]:
    """``(name, base, lines)`` per stage; lines before the first ``FROM`` form a nameless chunk."""
    stages: list[tuple[str | None, str, list[str]]] = [(None, "", [])]
    for line in text.splitlines(keepends=True):
        m = _FROM.match(line)
        if m:
            stages.append((m.group(2), m.group(1), [line]))
        else:
            stages[-1][2].append(line)
    return stages


def target_text(target: str, text: str | None = None) -> str:
    """Dockerfile text of *target* with its stage chain folded into its root stage."""
    assert target in TARGETS, target
    text = DOCKERFILE.read_text(encoding="utf-8") if text is None else text
    stages = _stages(text)
    by_name = {name: (base, lines) for name, base, lines in stages if name}
    chain = [target]
    while chain[-1] in by_name and by_name[chain[-1]][0] in by_name:
        chain.append(by_name[chain[-1]][0])
    root = chain[-1]
    folded = "".join(by_name[root][1])
    for name in reversed(chain[:-1]):
        folded += "".join(by_name[name][1][1:])
    out: list[str] = []
    for maybe_name, _base, lines in stages:
        if maybe_name in chain[:-1] or (maybe_name in TARGETS and maybe_name not in chain):
            continue
        out.append(folded if maybe_name == root else "".join(lines))
    return "".join(out)
