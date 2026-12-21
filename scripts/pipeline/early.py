#!/usr/bin/env python3
"""Early checks of the test pipeline: the things that cost whole runs, found in under a minute.

Each check is one function that returns a ``Finding`` naming the fix, and each answers one
question a past run learned the slow way: a build-on-demand image whose tag no longer matches its
build context, a scanner on PATH at another version than ``scripts/lib/scan-tools.pin``, a booked
GPU that cannot be read or too few slots for the shard count, a generated prod ``.env`` the
backend refuses to boot on, host directories the rehearsal needs, a ``legs.toml`` glob that
matches no file. The ``early-check`` leg (``scripts/pipeline/legs.toml``) runs them before the
build starts; ``scripts/release/10-preflight.sh`` calls ``media`` so the fixture rule lives once.

    backend/venv/bin/python3 scripts/pipeline/early.py            # every check
    backend/venv/bin/python3 scripts/pipeline/early.py media DIR  # the fixture rule alone

Exit codes (the pipeline's standard contract): 0 every check passed, 3 a check failed.
"""

from __future__ import annotations

import dataclasses
import hashlib
import importlib
import importlib.util
import os
import re
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Callable, Mapping
from pathlib import Path
from types import ModuleType

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
EXIT_FAILED = 3

#: The pipeline's package name (scripts/pipeline is not on sys.path, see _pipeline_pkg in the tests).
PACKAGE = 'ot_pipeline'


@dataclasses.dataclass(frozen=True)
class Finding:
    """The verdict of one check: ``fix`` names what to run or set when ``ok`` is false."""

    check: str
    ok: bool
    detail: str = ''
    fix: str = ''


def _sibling(name: str) -> ModuleType:
    """``ot_pipeline.<name>``, loading the package by path when this file runs as a script."""
    if PACKAGE not in sys.modules:
        spec = importlib.util.spec_from_file_location(
            PACKAGE, HERE / '__init__.py', submodule_search_locations=[str(HERE)]
        )
        assert spec and spec.loader
        package = importlib.util.module_from_spec(spec)
        sys.modules[PACKAGE] = package
        spec.loader.exec_module(package)
    return importlib.import_module(f'{PACKAGE}.{name}')


# --- (a) images the overlays build on demand ------------------------------------------------------

#: ``opentranscribe-<name>:<upstream version>-<8 hex of the build context>``
_HASHED_IMAGE = re.compile(r'^(opentranscribe-[\w.-]+):([\w.]+)-([0-9a-f]{8})$')
_ON_DEMAND_SERVICES = re.compile(r'for svc in ([\w -]+); do')


def context_digest(context: Path, chars: int = 8) -> str:
    """A stable digest of every file in a docker build context.

    Names are hashed with contents, so a rename is a change; files are visited in sorted order. The
    whole context counts, not just the Dockerfile: anything a ``COPY`` pulls in is baked in.
    """
    digest = hashlib.sha256()
    for path in sorted(p for p in context.rglob('*') if p.is_file()):
        digest.update(path.relative_to(context).as_posix().encode())
        digest.update(b'\0')
        digest.update(path.read_bytes())
        digest.update(b'\0')
    return digest.hexdigest()[:chars]


def check_on_demand_images(repo: Path = REPO) -> Finding:
    """Every overlay image named by a build-context hash carries the hash of its context.

    Compose builds a service that has both ``build:`` and ``image:`` only while that tag is absent
    locally, so a tag that does not change with its context never rebuilds (a stale Keycloak made
    ``up --wait`` time out with no hint). ``--local-images`` builds the service by name, so the name
    must also be in ``scripts/lib/image-source.sh``'s list of dev-only builds.
    """
    import yaml

    named = _ON_DEMAND_SERVICES.search((repo / 'scripts/lib/image-source.sh').read_text('utf-8'))
    built_by_local_images = set(named.group(1).split()) if named else set()
    files = [repo / 'docker-compose.yml', *sorted((repo / 'deploy/compose').rglob('*.yml'))]
    seen, problems, fixes = 0, [], []
    for path in files:
        services = (yaml.safe_load(path.read_text('utf-8')) or {}).get('services') or {}
        for name, svc in services.items():
            image, build = svc.get('image'), svc.get('build')
            match = _HASHED_IMAGE.match(image) if isinstance(image, str) and build else None
            if not match:
                continue
            seen += 1
            rel = path.relative_to(repo)
            context = build if isinstance(build, str) else build.get('context', '.')
            root = (repo / context).resolve()
            if not root.is_dir():
                problems.append(f'{rel}: {name} builds {context}, which is not a directory')
                continue
            want = context_digest(root)
            if match.group(3) != want:
                problems.append(
                    f'{rel}: {name} is tagged {image}, its build context hashes to {want}'
                )
                fixes.append(f'image: {match.group(1)}:{match.group(2)}-{want}  in {rel}')
            if name not in built_by_local_images:
                problems.append(
                    f'{name} is not in the on-demand build list of scripts/lib/image-source.sh'
                )
                fixes.append(
                    f'add {name} to the `for svc in ...` list of scripts/lib/image-source.sh'
                )
    if not seen:
        return Finding(
            'images',
            False,
            'no overlay names a build-on-demand image: the check guards nothing',
            'fix the overlay scan in scripts/pipeline/early.py',
        )
    if problems:
        return Finding('images', False, '; '.join(problems), '; '.join(fixes))
    return Finding('images', True, f'{seen} build-on-demand image tag(s) match their build context')


# --- (b) the pinned scanners ----------------------------------------------------------------------

#: The scanners scripts/lib/scan-tools.pin pins, and how each prints its version.
_SCANNERS: dict[str, tuple[tuple[str, ...], re.Pattern[str]]] = {
    'trivy': (('--version',), re.compile(r'^Version:\s*(\S+)', re.M)),
    'grype': (('version',), re.compile(r'^Version:\s*(\S+)', re.M)),
    'syft': (('version',), re.compile(r'^Version:\s*(\S+)', re.M)),
    'hadolint': (('--version',), re.compile(r'v?(\d+\.\d+\.\d+)')),
}


#: The repo's own pinned scanners (git-ignored). ot-pipeline puts this dir first on every leg's PATH,
#: so a newer grype or syft elsewhere on PATH (/usr/local/bin) cannot fail the scan leg or this check.
PINNED_SCANNERS = '.claude/tmp/scan-tools/bin'


def with_pinned_scanners(env: Mapping[str, str], repo: Path = REPO) -> dict[str, str]:
    """``env`` with the repo's pinned scanner dir first on PATH when that dir exists."""
    out = dict(env)
    pinned = str(repo / PINNED_SCANNERS)
    dirs = [d for d in out.get('PATH', '').split(os.pathsep) if d]
    if Path(pinned).is_dir() and dirs[:1] != [pinned]:
        out['PATH'] = os.pathsep.join([pinned, *(d for d in dirs if d != pinned)])
    return out


def _probe_version(tool: str, binary: Path) -> str | None:
    """The version ``binary`` reports, or None when it cannot be run."""
    args, pattern = _SCANNERS[tool]
    try:
        done = subprocess.run(
            [str(binary), *args], capture_output=True, text=True, timeout=20, check=False
        )
    except (OSError, subprocess.SubprocessError):
        return None
    found = pattern.search(done.stdout + done.stderr)
    return found.group(1) if found else None


def _pins(text: str) -> dict[str, str]:
    return {
        m.group(1): m.group(2)
        for m in re.finditer(r'^(trivy|grype|syft|hadolint)_version=(\S+)$', text, re.M)
    }


def check_scanner_pins(
    pin_file: Path | None = None,
    env: Mapping[str, str] | None = None,
    probe: Callable[[str, Path], str | None] = _probe_version,
    repo: Path = REPO,
) -> Finding:
    """Each scanner the scan stage uses is the one version ``scan-tools.pin`` names.

    ``scan-tools.sh`` refuses a tool on PATH at another version, so a stale ``grype`` on
    ``/usr/local/bin`` fails the scan leg after the whole build. The fix names a directory that
    already holds the pinned version (``PATH=<dir>:$PATH``) or the exact install line, which
    installs into the repo's :data:`PINNED_SCANNERS` dir that ot-pipeline puts first on PATH.
    """
    env = os.environ if env is None else env
    pins = _pins((pin_file or REPO / 'scripts/lib/scan-tools.pin').read_text('utf-8'))
    path_dirs = [d for d in env.get('PATH', '').split(os.pathsep) if d]
    home = Path(env.get('HOME', str(Path.home())))
    pinned = str(repo / PINNED_SCANNERS)
    extra = [
        pinned,
        env.get('SCAN_TOOLS_BIN', ''),
        str(home / '.local/bin'),
        '/usr/local/bin',
        str(home / 'bin'),
    ]
    searched = list(dict.fromkeys([*path_dirs, *(d for d in extra if d)]))
    problems, fixes = [], []
    for tool, want in pins.items():
        on_path = shutil.which(tool, path=env.get('PATH', ''))
        have = probe(tool, Path(on_path)) if on_path else None
        if have == want:
            continue
        problems.append(f'{tool} {have or "not found"} on PATH, scan-tools.pin pins {want}')
        holder = next(
            (
                d
                for d in searched
                if (Path(d) / tool).is_file() and probe(tool, Path(d) / tool) == want
            ),
            None,
        )
        if holder:
            fixes.append(f'PATH={holder}:$PATH')
            continue
        wrong = str(Path(on_path).parent) if on_path else ''
        strip = (
            f'PATH="$(echo "$PATH" | tr : "\\n" | grep -vx {wrong} | paste -sd:)" ' if wrong else ''
        )
        fixes.append(
            f'mkdir -p {pinned} && {strip}SCAN_TOOLS_BIN={pinned} scripts/security/security-scan.sh'
            f' install (installs the pins into {pinned}; ot-pipeline puts it first on PATH)'
        )
    if problems:
        return Finding('scanners', False, '; '.join(problems), ' | '.join(dict.fromkeys(fixes)))
    return Finding('scanners', True, f'{", ".join(f"{t} {v}" for t, v in pins.items())}')


# --- (c) the GPU slot plan ------------------------------------------------------------------------


def check_gpu_slot_plan(
    env: Mapping[str, str] | None = None,
    query: Callable[[], tuple[str, str]] | None = None,
) -> Finding:
    """The booked GPUs are readable and hold at least ``OT_TEST_SHARDS`` engine slots.

    Uses the run's own adapter (``cli.gpu_pool``, which sizes slots by ``scripts/lib/gpu_slots.py``),
    so the verdict is the pool the scheduler will build. ``OT_PIPELINE_GPU_SLOTS`` overrides, as in a run.
    """
    cli = _sibling('cli')
    lib = cli._gpu_slots_lib()
    run_env = dict(os.environ if env is None else env)
    run_env.setdefault('OT_GPU_BOOKED', cli.DEFAULT_BOOKED)
    read = query or cli._nvidia_smi
    shards = int(run_env.get('OT_TEST_SHARDS') or 1)
    try:
        note = (
            cli.gpu0_preflight(run_env, read, lambda: '')
            if not run_env.get('OT_PIPELINE_GPU_SLOTS')
            else None
        )
        if note:
            booked = [t.strip() for t in run_env['OT_GPU_BOOKED'].split(',')]
            run_env['OT_GPU_BOOKED'] = ','.join(t for t in booked if t and t != '0')
        slots = cli.gpu_pool({}, run_env, read).gpu_total
    except lib.CardRefusedError as exc:
        return Finding(
            'gpu-slots',
            False,
            str(exc),
            'book the card or drop it: OT_GPU_BOOKED=1,2 (GPU 0 needs OT_GPU0_RELAY_REF)',
        )
    total = sum(slots.values())
    plan = ', '.join(f'GPU {card}: {n}' for card, n in slots.items()) or 'none'
    if not slots:
        return Finding(
            'gpu-slots',
            False,
            'no booked GPU could be read (nvidia-smi failed)',
            'check `nvidia-smi`, or set OT_PIPELINE_GPU_SLOTS=<card>:<slots>,... for a planned run',
        )
    if total < shards:
        return Finding(
            'gpu-slots',
            False,
            f'{shards} shard(s) asked (OT_TEST_SHARDS), {total} slot(s) booked ({plan})',
            f'OT_TEST_SHARDS={max(total, 1)}, or book another card: OT_GPU_BOOKED=1,2',
        )
    return Finding('gpu-slots', True, f'{total} slot(s) for {shards} shard(s) ({plan})')


# --- (d) the generated prod environment -----------------------------------------------------------

_BOOT_CHECK = (
    'from app.core.startup_validation import _validate_production_secrets as check\ncheck()\n'
)


def generate_prod_env(dest: Path, example: Path | None = None, repo: Path = REPO) -> dict[str, str]:
    """Write the generated prod ``.env`` (``et_write_prod_env``) and return its values."""
    lib = repo / 'scripts/release-tests/lib/env-template.sh'
    src = example or repo / '.env.example'
    subprocess.run(
        [
            'bash',
            '-c',
            'source "$1" && et_write_prod_env "$2" "$3"',
            'bash',
            str(lib),
            str(src),
            str(dest),
        ],
        check=True,
        capture_output=True,
        timeout=60,
    )
    values: dict[str, str] = {}
    for line in dest.read_text('utf-8').splitlines():
        if line and not line.startswith('#') and '=' in line:
            key, _, value = line.partition('=')
            values[key] = value
    return values


def boot_check(
    values: Mapping[str, str], workdir: Path, repo: Path = REPO
) -> subprocess.CompletedProcess[str]:
    """Run the backend's own hardened-boot check against ``values`` as a container sees them.

    ``workdir`` holds no ``.env``: Settings reads ``./.env`` too and treats an empty variable as
    unset, so a stray file would fill in a value a case blanked.
    """
    cwd = workdir / 'cwd'
    cwd.mkdir(exist_ok=True)
    env = {
        'PATH': os.environ.get('PATH', ''),
        'PYTHONPATH': str(repo / 'backend'),
        'PYTHONWARNINGS': 'ignore',
        # Settings creates its working directories at import; the container's /app is not on this host.
        'DATA_DIR': str(workdir / 'data'),
        'MODELS_DIR': str(workdir / 'models'),
        'TEMP_DIR': str(workdir / 'temp'),
        **values,
    }
    return subprocess.run(
        [sys.executable, '-c', _BOOT_CHECK],
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )


def check_prod_env_generator(repo: Path = REPO) -> Finding:
    """The prod ``.env`` the smoke legs generate passes the backend's hardened-boot validation."""
    with tempfile.TemporaryDirectory(prefix='ot-early-', dir=_scratch(repo)) as tmp:
        work = Path(tmp)
        try:
            values = generate_prod_env(work / 'generated.env', repo=repo)
        except (OSError, subprocess.SubprocessError) as exc:
            return Finding(
                'prod-env',
                False,
                f'et_write_prod_env failed: {exc}',
                'scripts/release-tests/lib/env-template.sh',
            )
        done = boot_check(values, work, repo)
    if done.returncode == 0:
        return Finding('prod-env', True, 'the generated .env passes _validate_production_secrets')
    last = (done.stderr.strip().splitlines() or ['no output'])[-1]
    return Finding(
        'prod-env',
        False,
        f'the backend refuses the generated .env: {last}',
        'make et_write_prod_env (scripts/release-tests/lib/env-template.sh) set the variable the validator names',
    )


def _scratch(repo: Path) -> str:
    """Scratch lives in the repo's ignored .claude/tmp, never /tmp."""
    path = repo / '.claude' / 'tmp'
    path.mkdir(parents=True, exist_ok=True)
    return str(path)


# --- (e) the host directories of the release tests ------------------------------------------------

_AUDIO = ('.mp3', '.m4a', '.mp4', '.wav', '.flac', '.ogg')
_VIDEO = ('.mp4', '.mov', '.webm', '.mkv', '.m4v')
_SMALL = 5 * 1024 * 1024


def media_problem(media_dir: Path) -> str | None:
    """Why ``media_dir`` cannot serve the rehearsal's uploads, or None.

    Both scenarios upload real media and assert a non-empty transcript, and the thumbnail check
    needs a video, each under 5 MB so the upload is quick.
    """
    if not media_dir.is_dir():
        return f'no fixtures at {media_dir} (rehearse would fail at upload)'
    small = [p for p in media_dir.iterdir() if p.is_file() and p.stat().st_size < _SMALL]
    if not any(p.suffix.lower() in _AUDIO for p in small):
        return f'{media_dir} has no media under 5 MB'
    if not any(p.suffix.lower() in _VIDEO for p in small):
        return f'{media_dir} has no video under 5 MB (the thumbnail check needs one)'
    return None


def check_test_dirs(env: Mapping[str, str] | None = None) -> Finding:
    """``OT_TEST_RUNS_DIR`` and ``TEST_MEDIA_DIR`` are set, usable, and the media is there.

    Left unset they default under ``~/.cache`` (the root disk): the rehearsal then downloads every
    model again and the fixtures are missing. A cache on another filesystem than the runs
    directory cannot be hard-linked (``scripts/release-tests/lib/model-cache.sh`` refuses it).
    """
    env = os.environ if env is None else env
    fix = 'export OT_TEST_RUNS_DIR=<dir on the big disk> TEST_MEDIA_DIR=<dir>/test-media; scripts/release-tests/provision-test-media.sh'
    problems = [
        f'{name} is not set' for name in ('OT_TEST_RUNS_DIR', 'TEST_MEDIA_DIR') if not env.get(name)
    ]
    runs = env.get('OT_TEST_RUNS_DIR', '')
    if runs and (not Path(runs).is_absolute() or Path(runs) == Path('/')):
        problems.append(f'OT_TEST_RUNS_DIR must be an absolute path other than /, got {runs}')
    elif runs and not (Path(runs).is_dir() and os.access(runs, os.W_OK)):
        problems.append(f'OT_TEST_RUNS_DIR {runs} is not a writable directory')
    cache = env.get('MODEL_CACHE_DIR', '')
    if (
        runs
        and cache
        and Path(runs).is_dir()
        and Path(cache).is_dir()
        and Path(runs).stat().st_dev != Path(cache).stat().st_dev
    ):
        problems.append(
            f'MODEL_CACHE_DIR {cache} and OT_TEST_RUNS_DIR {runs} are on different filesystems (no hard links)'
        )
    if env.get('TEST_MEDIA_DIR'):
        found = media_problem(Path(env['TEST_MEDIA_DIR']))
        if found:
            problems.append(found)
    if problems:
        return Finding('test-dirs', False, '; '.join(problems), fix)
    return Finding('test-dirs', True, f'runs {runs}, media {env["TEST_MEDIA_DIR"]}')


# --- (f) the leg table's input globs --------------------------------------------------------------


def check_input_globs(repo: Path = REPO, legs: Path | None = None) -> Finding:
    """Every ``input_globs`` entry of every L2 leg (and every ``--glob`` of a command) matches a tracked file.

    The key computation (``cache.l2_digest``) refuses a glob that matches nothing; this is that same
    refusal, run before the legs start instead of on the first leg that needs its key.
    """
    cache, model = _sibling('cache'), _sibling('model')
    table = model.load(legs or HERE / 'legs.toml')
    sets = {leg.id: list(leg.input_globs) for leg in table.legs.values() if leg.inputs == 'L2'}
    commands = {
        g for leg in table.legs.values() for g in re.findall(r'--glob="([^"]+)"', leg.command)
    }
    if commands:
        sets['--glob of a command'] = sorted(commands)
    bad = []
    for name, globs in sets.items():
        try:
            cache.l2_digest(repo, globs)
        except ValueError as exc:  # the cache module's refusal names the glob
            bad.append(f'{name}: {exc}')
    if bad:
        return Finding(
            'input-globs',
            False,
            '; '.join(bad),
            'fix the glob in scripts/pipeline/legs.toml (or restore the file it names)',
        )
    return Finding('input-globs', True, f'{len(sets)} glob set(s) match tracked files')


CHECKS: dict[str, Callable[[], Finding]] = {
    'images': check_on_demand_images,
    'scanners': check_scanner_pins,
    'gpu-slots': check_gpu_slot_plan,
    'prod-env': check_prod_env_generator,
    'test-dirs': check_test_dirs,
    'input-globs': check_input_globs,
}


def run_all(checks: Mapping[str, Callable[[], Finding]] | None = None) -> list[Finding]:
    """Run every check. One that raises ends the run with its traceback: a crash proves nothing."""
    return [check() for check in (checks or CHECKS).values()]


def render(findings: list[Finding]) -> str:
    """One line per check, the fix under every failure."""
    lines = []
    for f in findings:
        lines.append(f'{"PASS" if f.ok else "FAIL"}  {f.check}: {f.detail}')
        if not f.ok and f.fix:
            lines.append(f'      fix: {f.fix}')
    return '\n'.join(lines)


def main(argv: list[str] | None = None) -> int:
    """Run the checks (or ``media DIR``) and print the verdict."""
    args = list(sys.argv[1:] if argv is None else argv)
    if args[:1] == ['media']:
        problem = media_problem(Path(args[1]))
        if problem:
            print(problem)
        return EXIT_FAILED if problem else 0
    findings = run_all()
    print(render(findings))
    return EXIT_FAILED if any(not f.ok for f in findings) else 0


if __name__ == '__main__':
    sys.exit(main())
