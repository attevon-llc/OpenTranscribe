"""Where a Dockerfile may live and what it is called (layout decision D8, the path rule).

Docker's own default is a file named ``Dockerfile``; a variant is told apart by its name, and
an ignore file named after a Dockerfile sits beside it and wins over the context's
``.dockerignore`` (https://docs.docker.com/build/concepts/dockerfile/,
https://docs.docker.com/build/concepts/context/). This repo's rule on top of that:

* a component's Dockerfile sits at the top of the component and is ``Dockerfile.<variant>``
  (``prod`` is the shipped image), so ``ls <component>`` shows every image it builds;
* the Dockerfile of a test image sits beside the test that uses it, as a plain ``Dockerfile``
  in ``deploy/compose/dev/<name>/`` or ``deploy/helm/tests/<name>/``;
* a ``<Dockerfile name>.dockerignore`` exists only beside the Dockerfile it is named after.

The content rules (plan 11, CTR-3, "How each standard is checked") read each Dockerfile with a
small parser of the instruction grammar in the Dockerfile reference
(https://docs.docker.com/reference/dockerfile/): continuation lines joined, comments dropped,
stages found by their ``AS`` name, never by their position.

* every external image (``FROM``, ``COPY --from=<image>``, ``RUN --mount=from=<image>`` and
  the ``# syntax=`` frontend) is ``image:tag@sha256:<index digest>``, the same digest for every
  use of one image in a file;
* ``ADD`` of a URL carries ``--checksum``; for a Git URL it is the full 40-hex commit
  (``ADD --checksum`` for Git sources: Dockerfile frontend 1.16.0, moby/buildkit#5975);
* every target stage someone builds ends as a non-root ``USER``, or carries a
  ``# non-root exempt: <reason>`` comment in that stage;
* every named stage is used and every ``ARG`` is read;
* every absolute path a runtime stage's ``CMD``, ``ENTRYPOINT`` or ``HEALTHCHECK`` runs is put
  there by a ``COPY`` of a tracked file (or another stage's tree).
"""

from __future__ import annotations

import posixpath
import re
import subprocess
from collections.abc import Sequence
from dataclasses import dataclass
from dataclasses import field
from functools import cache
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[4]

_COMPONENT = re.compile(r"^[^/]+/Dockerfile\.[a-z][a-z0-9-]*$")
_TEST_IMAGE = re.compile(r"^deploy/(compose/dev|helm/tests)/[^/]+/Dockerfile$")
_IGNORE_SUFFIX = ".dockerignore"

#: A Dockerfile that breaks the rule and is already scheduled to go, with the reason. An entry
#: whose file is gone fails `test_every_exemption_still_names_a_tracked_dockerfile`.
EXEMPT = {
    "frontend/ffmpeg-wasm-build/Dockerfile": (
        "the WebAssembly core build; it becomes the ffmpeg-wasm-export target of "
        "frontend/Dockerfile.prod and this file is deleted"
    ),
}


def is_dockerfile(path: str) -> bool:
    """True for a Dockerfile by name: ``Dockerfile``, ``Dockerfile.x`` or ``x.Dockerfile``."""
    name = path.rsplit("/", 1)[-1]
    if name.endswith(_IGNORE_SUFFIX):
        return False
    return name == "Dockerfile" or name.startswith("Dockerfile.") or name.endswith(".Dockerfile")


def path_finding(path: str) -> str | None:
    """Why ``path`` breaks the path rule, or None when it follows it."""
    if _COMPONENT.match(path) or _TEST_IMAGE.match(path):
        return None
    return (
        f"{path}: a Dockerfile is <component>/Dockerfile.<variant>, or a test image's "
        "Dockerfile in deploy/compose/dev/<name>/ or deploy/helm/tests/<name>/"
    )


@cache
def _tracked() -> tuple[str, ...]:
    out = subprocess.run(
        ["git", "ls-files"], cwd=REPO, capture_output=True, text=True, check=True
    ).stdout
    return tuple(out.splitlines())


@pytest.mark.unit
def test_every_dockerfile_sits_at_the_top_of_its_component() -> None:
    dockerfiles = [p for p in _tracked() if is_dockerfile(p)]
    assert len(dockerfiles) >= 8, f"the search found too few Dockerfiles: {dockerfiles}"
    findings = [f for p in dockerfiles if p not in EXEMPT and (f := path_finding(p))]
    assert not findings, "\n".join(findings)


@pytest.mark.unit
def test_every_component_with_a_dockerfile_ships_a_prod_one() -> None:
    components = {p.split("/", 1)[0] for p in _tracked() if _COMPONENT.match(p)}
    assert components, "no component Dockerfile was found"
    missing = sorted(c for c in components if f"{c}/Dockerfile.prod" not in _tracked())
    assert not missing, f"no Dockerfile.prod at the top of: {missing}"


@pytest.mark.unit
def test_every_ignore_file_sits_beside_the_dockerfile_it_is_named_after() -> None:
    tracked = set(_tracked())
    ignores = [
        p for p in tracked if p.endswith(_IGNORE_SUFFIX) and p.rsplit("/", 1)[-1] != _IGNORE_SUFFIX
    ]
    orphans = sorted(p for p in ignores if p.removesuffix(_IGNORE_SUFFIX) not in tracked)
    assert not orphans, f"ignore files with no Dockerfile beside them: {orphans}"


@pytest.mark.unit
def test_every_exemption_still_names_a_tracked_dockerfile() -> None:
    stale = sorted(set(EXEMPT) - set(_tracked()))
    assert not stale, f"remove these entries from EXEMPT, the files are gone: {stale}"
    assert all(path_finding(p) for p in EXEMPT), "an exempt file already follows the rule"


@pytest.mark.unit
@pytest.mark.parametrize(
    "path",
    [
        "engine/docker" + "/Dockerfile",
        "engine/docker" + "/Dockerfile.kernel-builder",
        "docs-site" + "/Dockerfile",
        "docker/keycloak" + "/Dockerfile",
        "backend/prod.Dockerfile",
        "backend/Dockerfile.Prod",
        "deploy/compose/dev/keycloak/Dockerfile.prod",
        "Dockerfile",
    ],
)
def test_the_rule_rejects_a_misplaced_or_misnamed_dockerfile(path: str) -> None:
    assert is_dockerfile(path)
    assert path_finding(path) is not None


@pytest.mark.unit
@pytest.mark.parametrize(
    "path",
    [
        "engine/Dockerfile.prod",
        "engine/Dockerfile.kernel-builder",
        "docs-site/Dockerfile.prod",
        "deploy/compose/dev/keycloak/Dockerfile",
        "deploy/helm/tests/smoke/Dockerfile",
    ],
)
def test_the_rule_accepts_the_two_allowed_places(path: str) -> None:
    assert is_dockerfile(path)
    assert path_finding(path) is None


# --- content rules (CTR-3) ---------------------------------------------------------------

_DIGEST = re.compile(r"@sha256:[0-9a-f]{64}$")
_GIT_COMMIT = re.compile(r"^[0-9a-f]{40}$")
_ARG_REF = r"\$(?:\{{)?{name}\b"
_EXEMPT_MARK = re.compile(r"^#\s*non-root exempt:\s*(\S.*)$")

#: Images built from this checkout, never pulled: a digest would freeze the image under test.
FIRST_PARTY = re.compile(r"^(?:davidamacey/)?opentranscribe-[a-z-]+:[\w.-]+$")

#: Dockerfile -> the stages that are build targets (the default build is its last stage, named
#: here as well). The non-root rule applies to each; a stage not listed must be used by another.
TARGETS: dict[str, tuple[str, ...]] = {
    "backend/Dockerfile.prod": ("lite", "cuda"),
    "backend/Dockerfile.test": ("gate",),
    "deploy/compose/dev/keycloak/Dockerfile": ("runtime",),
    "docs-site/Dockerfile.prod": ("runtime",),
    "engine/Dockerfile.kernel-builder": ("kernel-builder",),
    "engine/Dockerfile.prod": ("runtime", "runtime-cpu", "ffmpeg-test-export"),
    "frontend/Dockerfile.dev": ("dev",),
    "frontend/Dockerfile.prod": ("runtime",),
    "frontend/ffmpeg-wasm-build/Dockerfile": ("exportor",),
}

#: Dockerfile -> its build context relative to the repo, where that is not the file's folder.
CONTEXTS: dict[str, str] = {"engine/Dockerfile.prod": "."}

_ROOT_USERS = {"root", "0"}
_SYSTEM_DIRS = ("/bin/", "/sbin/", "/usr/bin/", "/usr/sbin/")


@dataclass
class Instruction:
    line: int
    keyword: str
    args: str
    comments: list[str] = field(default_factory=list)


@dataclass
class Stage:
    name: str | None
    base: str
    line: int
    body: list[Instruction] = field(default_factory=list)


@dataclass
class Dockerfile:
    path: str
    syntax: str | None
    global_args: dict[str, str]
    stages: list[Stage]

    def stage(self, name: str) -> Stage | None:
        return next((s for s in self.stages if s.name == name), None)

    def require(self, name: str) -> Stage:
        stage = self.stage(name)
        assert stage is not None, f"{self.path}: no stage named {name}"
        return stage

    @property
    def stage_names(self) -> set[str]:
        return {s.name for s in self.stages if s.name}


def parse(path: str, text: str) -> Dockerfile:
    """Instructions grouped by stage; a stage's comments are kept for the exemption marks."""
    syntax = None
    instructions: list[Instruction] = []
    pending: list[str] = []
    carry = ""
    start = 0
    for n, raw in enumerate(text.splitlines(), 1):
        stripped = raw.strip()
        if not carry and n <= 3 and (m := re.match(r"^#\s*syntax\s*=\s*(\S+)", stripped)):
            syntax = m.group(1)
            continue
        if stripped.startswith("#"):
            pending.append(stripped)
            continue
        if not stripped and not carry:
            continue
        if not carry:
            start = n
        if stripped.endswith("\\"):
            carry += stripped[:-1] + " "
            continue
        logical = carry + stripped
        carry = ""
        keyword, _, args = logical.partition(" ")
        instructions.append(Instruction(start, keyword.upper(), args.strip(), pending))
        pending = []
    global_args: dict[str, str] = {}
    stages: list[Stage] = []
    for ins in instructions:
        if ins.keyword == "FROM":
            words = [w for w in ins.args.split() if not w.startswith("--platform")]
            name = words[2] if len(words) >= 3 and words[1].upper() == "AS" else None
            stages.append(Stage(name, words[0], ins.line, [ins]))
        elif not stages:
            if ins.keyword == "ARG":
                key, _, default = ins.args.partition("=")
                global_args[key.strip()] = default.strip().strip('"')
        else:
            stages[-1].body.append(ins)
    return Dockerfile(path, syntax, global_args, stages)


def _resolve(ref: str, args: dict[str, str]) -> str:
    return re.sub(r"\$\{?(\w+)\}?", lambda m: args.get(m.group(1), m.group(0)), ref)


def _flag(args: str, name: str) -> str | None:
    m = re.search(rf"(?:^|\s)--{name}=(\S+)", args)
    return m.group(1) if m else None


def external_refs(df: Dockerfile) -> list[tuple[int, str]]:
    """(line, reference) of every image the file pulls, the syntax frontend included."""
    local = df.stage_names | {"scratch"}
    refs: list[tuple[int, str]] = [(1, df.syntax)] if df.syntax else []
    for stage in df.stages:
        base = _resolve(stage.base, df.global_args)
        if base not in local:
            refs.append((stage.line, base))
        for ins in stage.body[1:]:
            sources = []
            if ins.keyword == "COPY" and (src := _flag(ins.args, "from")):
                sources.append(src)
            if ins.keyword == "RUN":
                sources += re.findall(r"--mount=\S*?\bfrom=([^,\s]+)", ins.args)
            refs += [(ins.line, s) for s in sources if s not in local]
    return refs


def pin_finding(ref: str) -> str | None:
    """Why ``ref`` is not ``image:tag@sha256:<digest>``, or None."""
    if FIRST_PARTY.match(ref):
        return None
    if not _DIGEST.search(ref):
        return "no @sha256 digest"
    name = ref.split("@", 1)[0]
    if ":" not in name.rsplit("/", 1)[-1]:
        return "a digest with no readable tag"
    return None


def add_finding(args: str) -> str | None:
    """Why an ``ADD`` breaks the fetched-source rule, or None."""
    src = next((w for w in args.split() if not w.startswith("--")), "")
    if not re.match(r"^(https?://|git@|git://)", src):
        return None
    checksum = _flag(args, "checksum")
    is_git = ".git" in src or src.startswith(("git@", "git://"))
    if checksum is None:
        return f"ADD {src} has no --checksum"
    if is_git and not _GIT_COMMIT.match(checksum):
        return f"ADD {src} --checksum={checksum} is not a full 40-hex commit"
    if not is_git and not checksum.startswith("sha256:"):
        return f"ADD {src} --checksum={checksum} is not sha256:<hex>"
    return None


def user_finding(stage: Stage, ancestors: Sequence[Stage] = ()) -> str | None:
    """Why a target stage does not end non-root, or None (also None when exempt with a reason).

    A stage built ``FROM`` another stage of the file inherits its ``USER``, so *ancestors*
    (nearest first, as :func:`_chain` lists them after the stage itself) are read too.
    """
    if any(_EXEMPT_MARK.match(c) for ins in stage.body for c in ins.comments):
        return None
    lineage = [*reversed(ancestors), stage]
    users = [ins.args.split()[0] for s in lineage for ins in s.body if ins.keyword == "USER"]
    if not users:
        return "sets no USER"
    if users[-1].split(":", 1)[0] in _ROOT_USERS:
        return f"ends as USER {users[-1]}"
    return None


def unused_stages(df: Dockerfile) -> list[str]:
    referenced: set[str] = set(TARGETS.get(df.path, ()))
    for stage in df.stages:
        referenced.add(stage.base)
        for ins in stage.body[1:]:
            if src := _flag(ins.args, "from"):
                referenced.add(src)
            referenced |= set(re.findall(r"\bfrom=([^,\s]+)", ins.args))
    return sorted(df.stage_names - referenced)


def unread_args(df: Dockerfile, text_of_copied: dict[str, str]) -> list[str]:
    """ARGs nothing reads: not the file after the declaration, nor a file the stage copies in."""
    lines = (REPO / df.path).read_text(encoding="utf-8").splitlines()
    unread = []
    for stage in [None, *df.stages]:
        body = stage.body if stage else []
        declared = (
            [(n, a) for n, a in ((i.line, i.args) for i in body if i.keyword == "ARG")]
            if stage
            else [(0, f"{k}={v}") for k, v in df.global_args.items()]
        )
        for line, arg in declared:
            name = arg.split("=", 1)[0].strip()
            after = "\n".join(ln for ln in lines[line:] if not ln.lstrip().startswith("#"))
            if re.search(_ARG_REF.format(name=re.escape(name)), after):
                continue
            if any(name in text for text in text_of_copied.values()):
                continue
            unread.append(f"{df.path}:{line}: ARG {name}")
    return unread


def _copied_sources(df: Dockerfile) -> dict[str, str]:
    """Text of every context file a COPY names (the scripts a RUN may hand an ARG to)."""
    base = _context(df)
    found: dict[str, str] = {}
    for stage in df.stages:
        for ins in stage.body:
            if ins.keyword != "COPY" or _flag(ins.args, "from"):
                continue
            words = [w for w in ins.args.split() if not w.startswith("--")]
            for src in words[:-1]:
                path = base / src
                if path.is_file():
                    found[str(path)] = path.read_text(encoding="utf-8", errors="replace")
    return found


def _exec_paths(args: str) -> list[str]:
    """Absolute paths in the exec (JSON) form of CMD / ENTRYPOINT / HEALTHCHECK CMD."""
    m = re.search(r"\[(.*)\]", args)
    if not m:
        return []
    return [w for w in re.findall(r'"([^"]*)"', m.group(1)) if w.startswith("/")]


def _chain(df: Dockerfile, stage: Stage) -> list[Stage]:
    chain = [stage]
    while (parent := df.stage(chain[-1].base)) is not None:
        chain.append(parent)
    return chain


def run_path_findings(df: Dockerfile) -> list[str]:
    """Each absolute path a target runs must come from a COPY into the stage chain."""
    findings = []
    for name in TARGETS.get(df.path, ()):
        stage = df.stage(name)
        if stage is None:
            continue
        chain = _chain(df, stage)
        runs = [
            p
            for st in chain
            for ins in st.body
            if ins.keyword in {"CMD", "ENTRYPOINT", "HEALTHCHECK"}
            for p in _exec_paths(ins.args)
        ]
        for path in runs:
            if path.startswith(_SYSTEM_DIRS):
                continue
            if not _copied_into(df, chain, path):
                findings.append(f"{df.path} stage {name}: runs {path}, which no COPY puts there")
    return findings


def _context(df: Dockerfile) -> Path:
    return REPO / CONTEXTS[df.path] if df.path in CONTEXTS else (REPO / df.path).parent


def _copied_into(df: Dockerfile, chain: list[Stage], path: str) -> bool:
    base = _context(df)
    workdir = "/"
    for st in reversed(chain):
        for ins in st.body:
            if ins.keyword == "WORKDIR":
                workdir = posixpath.join(workdir, ins.args)
            if ins.keyword not in {"COPY", "ADD"}:
                continue
            words = [w for w in ins.args.split() if not w.startswith("--")]
            dest = posixpath.normpath(posixpath.join(workdir, words[-1]))
            if not (path == dest or path.startswith(dest + "/")):
                continue
            if _flag(ins.args, "from"):
                return True
            rel = path[len(dest) :].lstrip("/")
            for src in words[:-1]:
                # `COPY a.sh /x/a.sh` (rel empty) or `COPY dir/ /x/` and `COPY . /x` (rel inside).
                if (base / src / rel if rel else base / src).is_file():
                    return True
                if rel and (base / src / Path(rel).name).is_file() and not (base / src).is_dir():
                    return True
    return False


@cache
def _dockerfiles() -> dict[str, Dockerfile]:
    return {
        p: parse(p, (REPO / p).read_text(encoding="utf-8")) for p in _tracked() if is_dockerfile(p)
    }


@pytest.mark.unit
def test_every_external_image_is_pinned_by_a_tagged_index_digest() -> None:
    findings = [
        f"{path}:{line}: {ref}: {why}"
        for path, df in _dockerfiles().items()
        for line, ref in external_refs(df)
        if (why := pin_finding(ref))
    ]
    assert not findings, "write each as image:tag@sha256:<index digest>:\n" + "\n".join(findings)


@pytest.mark.unit
def test_every_use_of_one_image_in_a_file_carries_the_same_digest() -> None:
    findings = []
    for path, df in _dockerfiles().items():
        seen: dict[str, set[str]] = {}
        for _, ref in external_refs(df):
            name, _, digest = ref.partition("@")
            seen.setdefault(name, set()).add(digest)
        findings += [f"{path}: {n}: {sorted(d)}" for n, d in seen.items() if len(d) > 1]
    assert not findings, "\n".join(findings)


@pytest.mark.unit
def test_every_fetched_source_is_pinned() -> None:
    findings = [
        f"{path}:{ins.line}: {why}"
        for path, df in _dockerfiles().items()
        for stage in df.stages
        for ins in stage.body
        if ins.keyword == "ADD" and (why := add_finding(ins.args))
    ]
    assert not findings, "\n".join(findings)


@pytest.mark.unit
def test_the_target_table_names_every_dockerfile_and_real_stages() -> None:
    assert set(TARGETS) == set(_dockerfiles()), "TARGETS must name every tracked Dockerfile"
    missing = [
        f"{path}: {name}"
        for path, names in TARGETS.items()
        for name in names
        if _dockerfiles()[path].stage(name) is None
    ]
    assert not missing, f"target stages with no `FROM ... AS <name>`: {missing}"


@pytest.mark.unit
def test_every_target_stage_ends_as_a_non_root_user() -> None:
    findings = [
        f"{path} stage {name}: {why}"
        for path, names in TARGETS.items()
        for name in names
        if (stage := _dockerfiles()[path].stage(name))
        and (why := user_finding(stage, _chain(_dockerfiles()[path], stage)[1:]))
    ]
    assert not findings, (
        "set a non-root USER in the stage, or write `# non-root exempt: <reason>` in it:\n"
        + "\n".join(findings)
    )


@pytest.mark.unit
def test_every_named_stage_is_used_and_every_arg_is_read() -> None:
    findings = []
    for path, df in _dockerfiles().items():
        findings += [f"{path}: stage {s} is never used" for s in unused_stages(df)]
        findings += unread_args(df, _copied_sources(df))
    assert not findings, "\n".join(findings)


@pytest.mark.unit
def test_every_file_a_target_runs_is_copied_into_its_image() -> None:
    findings = [f for df in _dockerfiles().values() for f in run_path_findings(df)]
    assert not findings, "\n".join(findings)


_PLANT = """\
# syntax=docker/dockerfile:1
ARG V=1
FROM python:3.13-slim AS builder
FROM node:26@sha256:{d} AS unused
FROM builder AS runtime
COPY --from=docker:29-cli /usr/local/bin/docker /usr/local/bin/docker
RUN --mount=type=bind,from=alpine:3,target=/x true
ADD https://example.com/a.tar.gz /a
ADD https://github.com/FFmpeg/FFmpeg.git#n5.1.4 /src
HEALTHCHECK CMD ["/app/missing.sh"]
""".format(d="a" * 64)


@pytest.mark.unit
def test_the_rules_fire_on_a_planted_dockerfile(monkeypatch: pytest.MonkeyPatch) -> None:
    df = parse("plant/Dockerfile.prod", _PLANT)
    refs = [ref for _, ref in external_refs(df)]
    assert refs == [
        "docker/dockerfile:1",
        "python:3.13-slim",
        "node:26@sha256:" + "a" * 64,
        "docker:29-cli",
        "alpine:3",
    ]
    assert [bool(pin_finding(r)) for r in refs] == [True, True, False, True, True]
    assert pin_finding("x/y@sha256:" + "a" * 64) == "a digest with no readable tag"
    adds = [add_finding(i.args) for i in df.require("runtime").body if i.keyword == "ADD"]
    assert all(adds), adds
    assert add_finding("--checksum=" + "a" * 40 + " https://github.com/x/y.git#v1 /s") is None
    assert add_finding("--checksum=sha256:" + "a" * 64 + " https://e.com/a /a") is None
    assert user_finding(df.require("runtime")) == "sets no USER"
    monkeypatch.setitem(TARGETS, df.path, ("runtime",))
    assert unused_stages(df) == ["unused"]
    monkeypatch.setattr("pathlib.Path.read_text", lambda self, **_: _PLANT, raising=True)
    assert unread_args(df, {}) == ["plant/Dockerfile.prod:0: ARG V"]
    assert run_path_findings(df) == [
        "plant/Dockerfile.prod stage runtime: runs /app/missing.sh, which no COPY puts there"
    ]


@pytest.mark.unit
def test_the_user_rule_accepts_non_root_and_a_written_exemption() -> None:
    ok = parse(
        "p/Dockerfile.x", "FROM a:1@sha256:" + "b" * 64 + " AS r\nUSER root\nUSER 1000:999\n"
    )
    assert user_finding(ok.require("r")) is None
    root = parse("p/Dockerfile.x", "FROM a AS r\nUSER 1000\nUSER 0:0\n")
    assert user_finding(root.require("r")) == "ends as USER 0:0"
    exempt = parse(
        "p/Dockerfile.x", "FROM scratch AS r\n# non-root exempt: export only\nCOPY a /a\n"
    )
    assert user_finding(exempt.require("r")) is None
    bare = parse("p/Dockerfile.x", "FROM scratch AS r\n# non-root exempt:\nCOPY a /a\n")
    assert user_finding(bare.require("r")) == "sets no USER"
