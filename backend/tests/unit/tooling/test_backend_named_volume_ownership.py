"""Every backend-image named volume must be pre-owned by appuser (diar-native perms bug).

A Docker-managed NAMED volume (unlike a host bind mount) has no path to `chown` from
outside the image: Docker initializes its ownership from whatever the image already has
at that mount point *at build time*. `Dockerfile.prod` (both targets) reserves
`/scratch/opentranscribe` this way — `RUN mkdir -p ... && chown appuser:appuser ...`
before `USER appuser` — so a freshly created volume is writable by the non-root worker
that owns the pipeline's stage-to-stage WAV handoff. Issue #661 E2 consolidated what used
to be three separate volumes/mount points (`pipeline_scratch`, `transcription-temp` at
`/tmp/transcription`, `diar-native-tmp` at `/tmp/diar-native`) onto this one volume with
two internal namespaces, created at runtime: a shared volume's mount point stays empty in
the image.

A volume mounted at a new path without a matching Dockerfile reservation was reproduced
live on a fresh `./opentr.sh reset dev` for the original `diar-native-tmp` addition: the
volume was created root-owned, and every real transcription through the diar-native
sidecar failed with a permission error on its first write. Nothing in the suite caught it
— every other test runs against an already-provisioned stack, and this bug only manifests
on a volume's FIRST creation. This test would have caught it: it derives, from the
compose files themselves, every named volume a backend-image service mounts, and checks
each target against Dockerfile.prod's actual reserved-path list.

The first version of this test only looked at mounts under ``/scratch/`` and ``/tmp/``.
``app_data`` (``/app/data``, the GDPR erasure journal) and ``audit_fallback_logs``
(``/var/log/opentranscribe``, the audit fallback log) sit outside those prefixes, so
the old ``Dockerfile.lite`` could go without reserving them and no test noticed: on a lite
install both volumes came up root-owned and the non-root app user got EACCES. The rule
is now every named volume a backend-image service mounts read-write, at any path.

References: Docker "Volumes" (https://docs.docker.com/engine/storage/volumes/, "Populate a
volume using a container": a new volume is initialised from the image's content at the
mount point, so its ownership comes from the image) and the Dockerfile reference for
``USER`` (https://docs.docker.com/reference/dockerfile/#user) and ``VOLUME``
(https://docs.docker.com/reference/dockerfile/#volume: changes made to a volume's path
after it is declared are discarded, so the directory is created and chowned BEFORE any
mount and the image never declares the volume itself).
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from tests.fixtures.compose_tree import compose_files

REPO_ROOT = Path(__file__).resolve().parents[4]
DOCKERFILE_PROD = REPO_ROOT / "backend" / "Dockerfile.prod"
DOCKERFILE_ENGINE = REPO_ROOT / "engine" / "Dockerfile.prod"

_INTERPOLATION = re.compile(r"\$\{[^}]*\}")

#: The ENGINE image's check is still scoped to pipeline scratch paths: its other volumes
#: (spool, credentials) are owned by its own entrypoint. The backend images are NOT scoped
#: this way any more: which services run the backend image decides, not the mount path
#: (`_backend_service_names`), because `/app/data` and `/var/log/opentranscribe` lie
#: outside these prefixes and went unchecked.
_PIPELINE_SCRATCH_PREFIXES = ("/scratch/", "/tmp/")  # noqa: S108 - path prefixes the test matches against; nothing is created


def _compose_services(path: Path) -> dict[str, dict]:
    import yaml

    document = yaml.safe_load(path.read_text(encoding="utf-8"))
    return dict(document.get("services") or {})


def _compose_named_volumes(path: Path) -> set[str]:
    import yaml

    document = yaml.safe_load(path.read_text(encoding="utf-8"))
    return set((document.get("volumes") or {}).keys())


def _writable_volume_mounts(service: dict) -> list[tuple[str, str]]:
    """``(source, target)`` of every read-write volume mount of *service*, short or long syntax."""
    mounts: list[tuple[str, str]] = []
    for volume in service.get("volumes") or []:
        if isinstance(volume, dict):
            if volume.get("type") == "volume" and not volume.get("read_only"):
                mounts.append((str(volume.get("source", "")), str(volume.get("target", ""))))
            continue
        clean = _INTERPOLATION.sub("", str(volume)).split("#")[0].strip()
        parts = clean.split(":")
        if len(parts) < 2:
            continue
        if len(parts) > 2 and "ro" in parts[2].split(","):
            continue
        mounts.append((parts[0].strip(), parts[1].strip()))
    return mounts


def _named_volume_mount_targets(
    service: dict, named_volumes: set[str], *, prefixes: tuple[str, ...] = ("/",)
) -> set[str]:
    """Mount targets on *service* whose source is a named volume, read-write, under *prefixes*.

    A bind mount (source starting with `/`, `.`, or `${VAR}`) is never in `named_volumes`,
    so the model-cache mounts under `/home/appuser/.cache/...` are excluded without
    needing their own rule. A read-only (`:ro`) mount is skipped too: nothing writes
    through it.
    """
    return {
        target
        for source, target in _writable_volume_mounts(service)
        if source in named_volumes and target.startswith(prefixes)
    }


def _is_engine_service(service: dict) -> bool:
    """True for a service built from, pulling or extending the engine image (engine/Dockerfile.prod)."""
    build = service.get("build")
    dockerfile = build.get("dockerfile", "") if isinstance(build, dict) else str(build or "")
    extends = service.get("extends")
    # The --gpu-scale slots (ot-engine-b, ...) carry no image: they `extends` the base engine.
    extended = str(extends.get("service", "")) if isinstance(extends, dict) else str(extends or "")
    return (
        "engine" in str(service.get("image", ""))
        or dockerfile.startswith("engine/")
        or extended == "ot-engine"
    )


def _compose_documents() -> list[tuple[dict[str, dict], set[str]]]:
    """``(services, declared named volumes)`` of EVERY docker-compose*.yml, not a fixed subset.

    A future overlay that declares and mounts its own volume must not be able to sit
    outside whatever short list this test happened to enumerate.
    """
    return [
        (_compose_services(path), _compose_named_volumes(path)) for path in compose_files(REPO_ROOT)
    ]


def _backend_service_names(documents: list[tuple[dict[str, dict], set[str]]]) -> set[str]:
    """Names of the services that run a backend image (prod, lite or the dev/bench tags).

    The base `docker-compose.yml` sets neither `image:` nor `build:` on `backend` or the
    Celery workers; an overlay supplies it (dev's override, prod, lite, bench). So the
    decision is by service NAME across all files: a name is a backend-image service when
    any file gives it an `opentranscribe-backend*` image.
    """
    return {
        name
        for services, _ in documents
        for name, service in services.items()
        if "opentranscribe-backend" in str(service.get("image", ""))
    }


def _all_backend_named_volume_targets(*, engine: bool = False) -> set[str]:
    """Read-write named-volume mount targets of the backend images (or the engine's scratch ones)."""
    documents = _compose_documents()
    backend_names = _backend_service_names(documents)
    declared = set().union(*(volumes for _, volumes in documents))
    targets: set[str] = set()
    for services, _ in documents:
        for name, service in services.items():
            if engine and _is_engine_service(service):
                targets |= _named_volume_mount_targets(
                    service, declared, prefixes=_PIPELINE_SCRATCH_PREFIXES
                )
            elif not engine and name in backend_names:
                targets |= _named_volume_mount_targets(service, declared)
    return targets


def _dockerfile_instructions(dockerfile: Path) -> list[str]:
    """Each instruction on one line: continuation lines joined, comments dropped."""
    instructions: list[str] = []
    pending = ""
    for raw in dockerfile.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not pending and (not line or line.startswith("#")):
            continue
        if pending and line.startswith("#"):
            continue
        pending += " " + line.removesuffix("\\").strip()
        if line.endswith("\\"):
            continue
        instructions.append(pending.strip())
        pending = ""
    return instructions


def _dockerfile_runs(dockerfile: Path) -> list[list[str]]:
    """Each `RUN` as its `&&`-separated commands."""
    return [
        [cmd.strip() for cmd in instruction[len("RUN ") :].split("&&")]
        for instruction in _dockerfile_instructions(dockerfile)
        if instruction.startswith("RUN ")
    ]


def _dockerfile_reserved_paths(dockerfile: Path) -> set[str]:
    """Paths a `RUN` both creates with `mkdir -p` and gives to `appuser:appuser` with `chown`.

    Only a path both created AND chowned is reserved. `chown -R` covers every path the
    same RUN created beneath the chowned directory (`/app` covers `/app/temp`). Parsing
    the commands, not one fixed line shape, means a reformat of the Dockerfile cannot
    make this report a reserved path as missing, or the reverse.
    """
    reserved: set[str] = set()
    for commands in _dockerfile_runs(dockerfile):
        created: set[str] = set()
        for command in commands:
            words = command.split()
            if words[:2] == ["mkdir", "-p"]:
                created |= {w for w in words[2:] if w.startswith("/")}
            elif words[:1] == ["chown"]:
                recursive = "-R" in words
                args = [w for w in words[1:] if w != "-R"]
                if not args or args[0] != "appuser:appuser":
                    continue
                for path in args[1:]:
                    reserved |= {
                        made
                        for made in created
                        if made == path or (recursive and made.startswith(path.rstrip("/") + "/"))
                    }
    return reserved


def test_the_compose_walk_finds_the_known_volumes() -> None:
    """Guard on the guard: a walk matching nothing would pass every assertion below.

    Issue #661 E2 consolidated the pipeline onto ONE named volume (``pipeline_scratch``,
    mounted at ``/scratch/opentranscribe``) with two internal namespaces
    (``<file_uuid>/``, ``engine/``) — the separate ``diar-native-tmp`` volume this
    test used to also assert on (mounted at ``/tmp/diar-native``) no longer exists in any
    overlay, so that half of the guard is retired rather than failing forever. The
    non-vacuousness property this test protects — "the walk actually finds something, not
    nothing" — is now carried DELIBERATELY by
    ``test_a_brand_new_unreserved_scratch_volume_is_caught`` below (a synthetic new-volume
    case, independent of which real volumes exist today) plus the assertion added here that
    the walk visited more than one compose file, so a walk silently scoped to a single file
    would still fail loudly.
    """
    walked = compose_files(REPO_ROOT)
    assert len(walked) > 1, (
        "expected multiple docker-compose*.yml files — the walk must span all of them, "
        "not silently narrow to one"
    )
    targets = _all_backend_named_volume_targets()
    assert {"/scratch/opentranscribe", "/app/data", "/var/log/opentranscribe"} <= targets, (
        f"The compose walk lost a known backend named volume: {sorted(targets)}"
    )


def test_the_reserved_path_parser_can_actually_fail() -> None:
    """Guard on the guard: a regex that always matches everything is not a check."""
    assert "/nonexistent/path" not in _dockerfile_reserved_paths(DOCKERFILE_PROD)


def test_a_brand_new_unreserved_scratch_volume_is_caught() -> None:
    """Guard on the guard: reproduces the bug class this file exists for.

    Scoping the walk to known volume names or to `/scratch/` and `/tmp/` would not have
    caught `diar-native-tmp`, nor `app_data` and `audit_fallback_logs` (`/app/data`,
    `/var/log/opentranscribe`): a NEW volume is, by definition, not in a list someone
    already remembered. A read-write named volume at any path is found; a bind mount
    and a read-only mount are not.
    """
    service = {
        "volumes": [
            "some-brand-new-volume:/srv/some-brand-new-path",
            {"type": "volume", "source": "long-syntax-volume", "target": "/srv/long"},
            "./models:/home/appuser/.cache/huggingface",
            "ro-volume:/srv/readonly:ro",
        ]
    }
    named = {"some-brand-new-volume", "long-syntax-volume", "ro-volume"}
    assert _named_volume_mount_targets(service, named) == {"/srv/some-brand-new-path", "/srv/long"}


def test_a_chown_of_only_part_of_the_mounts_is_not_enough(tmp_path: Path) -> None:
    """Guard on the guard: `chown -R` covers what the RUN created below it, nothing else."""
    dockerfile = tmp_path / "Dockerfile"
    dockerfile.write_text(
        "FROM scratch\n"
        "RUN mkdir -p /app /app/temp && \\\n    chown -R appuser:appuser /app\n"
        "RUN mkdir -p /other && chown root:root /other\n"
        "RUN mkdir -p /unowned\n",
        encoding="utf-8",
    )
    reserved = _dockerfile_reserved_paths(dockerfile)
    assert reserved == {"/app", "/app/temp"}


# One file for both backend images: the cuda and lite targets share runtime-base, where these
# paths are reserved (tooling/test_lite_dockerfile_parity.py keeps the targets metadata-only).
@pytest.mark.parametrize("dockerfile", [DOCKERFILE_PROD], ids=lambda p: p.name)
def test_every_backend_named_volume_is_reserved_with_correct_ownership(
    dockerfile: Path,
) -> None:
    """Every named volume a backend-image service mounts must be pre-chowned.

    A named volume Docker has never created before inherits ownership from the
    image's own directory at that path — set nowhere means root-owned, and the
    non-root `appuser` worker (or the diar-native sidecar, same image) cannot
    write to it on first use.
    """
    mounted = _all_backend_named_volume_targets()
    reserved = _dockerfile_reserved_paths(dockerfile)

    missing = sorted(mounted - reserved)
    assert not missing, (
        f"{dockerfile.name} does not `mkdir -p ... && chown appuser:appuser ...` these "
        f"named-volume mount points before USER appuser, so a freshly created volume "
        f"lands root-owned and unwritable by the non-root worker: {missing}"
    )


#: Shared-volume mounts of images this repository does not build, each checked to hold nothing at
#: that path. A new one belongs here only after the image has been looked at; `volume: {nocopy:
#: true}` on the mount is the other way out.
_CHECKED_EMPTY_IN_THIRD_PARTY_IMAGES = {
    ("minio-init", "/run/ot-engine-archive"): "pgsty/silo: no such path in the image",
    ("authentik-server", "/media"): "goauthentik/server 2024.10 Dockerfile: mkdir only",
    ("authentik-worker", "/media"): "the same image",
    ("authentik-server", "/templates"): "the same image never creates it",
    ("authentik-worker", "/templates"): "the same image",
}


def _copy_up_mounts(service: dict, named_volumes: set[str]) -> list[tuple[str, str]]:
    """``(volume, target)`` of every mount Docker may populate from the image, read-only included."""
    mounts: list[tuple[str, str]] = []
    for volume in service.get("volumes") or []:
        if isinstance(volume, dict):
            if (volume.get("volume") or {}).get("nocopy"):
                continue
            source, target = str(volume.get("source", "")), str(volume.get("target", ""))
        else:
            parts = _INTERPOLATION.sub("", str(volume)).split("#")[0].strip().split(":")
            if len(parts) < 2 or (len(parts) > 2 and "nocopy" in parts[2].split(",")):
                continue
            source, target = parts[0], parts[1]
        if source in named_volumes:
            mounts.append((source, target.rstrip("/")))
    return mounts


def _image_content_below(dockerfile: Path, mount: str) -> list[str]:
    """Instructions of *dockerfile* that put something under *mount*."""
    found = []
    for instruction in _dockerfile_instructions(dockerfile):
        words = instruction.split()
        if words[0] in ("COPY", "ADD"):
            destination = words[-1].rstrip("/")
            if destination == mount or destination.startswith(f"{mount}/"):
                found.append(instruction)
        elif words[0] == "WORKDIR" and words[1].startswith(f"{mount}/"):
            found.append(instruction)
    for commands in _dockerfile_runs(dockerfile):
        for command in commands:
            words = command.split()
            if words[:2] in (["mkdir", "-p"], ["install", "-d"]):
                found += [command for word in words[2:] if word.startswith(f"{mount}/")]
    return found


def _paths_asserted_empty_at_build(dockerfile: Path) -> set[str]:
    match = re.search(r"find ((?:/\S+ )+)-mindepth 1", dockerfile.read_text(encoding="utf-8"))
    return set(match.group(1).split()) if match else set()


def _copy_up_hazards(
    documents: list[tuple[dict[str, dict], set[str]]],
    backend: Path = DOCKERFILE_PROD,
    engine: Path = DOCKERFILE_ENGINE,
) -> list[str]:
    """Every way the compose files could make Docker copy image content into a volume.

    Docker copies the image's content at the mount point into an empty volume as EACH container
    is created, and concurrent creates of one directory fail (`failed to mkdir .../engine: file
    exists` on a first `start`). With nothing to copy there is nothing to collide on, so our own
    images keep every mount point empty, and another image sharing a volume has to be shown to.
    """
    backend_names = _backend_service_names(documents)
    engine_names = {
        name for services, _ in documents for name, s in services.items() if _is_engine_service(s)
    }
    declared = set().union(*(volumes for _, volumes in documents))
    users: dict[str, set[tuple[str, str]]] = {}
    for services, _ in documents:
        for name, service in services.items():
            for volume, target in _copy_up_mounts(service, declared):
                users.setdefault(volume, set()).add((name, target))

    ignored = (REPO_ROOT / "backend" / ".dockerignore").read_text(encoding="utf-8").splitlines()
    asserted = _paths_asserted_empty_at_build(backend)
    hazards: set[str] = set()
    for volume, mounts in users.items():
        shared = len({name for name, _ in mounts}) > 1
        for name, target in mounts:
            where = f"{name} mounts {volume} at {target}"
            if name in backend_names:
                hazards |= {f"{where}: {i}" for i in _image_content_below(backend, target)}
                if target not in asserted:
                    hazards.add(f"{where}: not in the Dockerfile's build-time emptiness check")
                # `COPY . .` puts the build context at /app, the host's untracked folders included.
                if target == "/app":
                    hazards.add(f"{where}: the application itself")
                elif target.startswith("/app/"):
                    folder = target.removeprefix("/app/").split("/")[0]
                    if f"{folder}/" not in ignored:
                        hazards.add(f"{where}: backend/.dockerignore must exclude {folder}/")
            elif name in engine_names:
                hazards |= {f"{where}: {i}" for i in _image_content_below(engine, target)}
            elif shared and (name, target) not in _CHECKED_EMPTY_IN_THIRD_PARTY_IMAGES:
                hazards.add(f"{where}: shared, and the image at that path is unchecked")
    return sorted(hazards)


def test_no_shared_volume_mount_point_ships_content_in_the_image() -> None:
    assert _copy_up_hazards(_compose_documents()) == []


@pytest.mark.parametrize(
    ("service", "expected"),
    [
        ({"image": "busybox", "volumes": ["pipeline_scratch:/work"]}, "unchecked"),
        (
            {"image": "opentranscribe-backend:x", "volumes": ["pipeline_scratch:/app/models"]},
            "not in the Dockerfile's build-time emptiness check",
        ),
        (
            {"image": "opentranscribe-backend:x", "volumes": ["new_volume:/app/app"]},
            "backend/.dockerignore must exclude app/",
        ),
    ],
    ids=["third-party-sharer", "backend-new-path", "backend-over-code"],
)
def test_a_new_overlay_or_service_that_reopens_the_race_is_caught(
    service: dict, expected: str
) -> None:
    overlay = ({"newcomer": service}, {"new_volume"})
    hazards = _copy_up_hazards([*_compose_documents(), overlay])
    assert any(h.startswith("newcomer ") and expected in h for h in hazards), hazards


def test_a_mount_point_the_image_fills_is_caught(tmp_path: Path) -> None:
    dockerfile = tmp_path / "Dockerfile"
    dockerfile.write_text(
        DOCKERFILE_PROD.read_text(encoding="utf-8")
        + "\nRUN mkdir -p /scratch/opentranscribe/engine\n"
        + "COPY seed /app/data/seed\n",
        encoding="utf-8",
    )
    hazards = _copy_up_hazards(_compose_documents(), backend=dockerfile)
    assert any("mkdir -p /scratch/opentranscribe/engine" in h for h in hazards), hazards
    assert any("COPY seed /app/data/seed" in h for h in hazards), hazards


def test_every_engine_named_volume_is_reserved_in_the_engine_image() -> None:
    """The engine image reserves its own scratch mounts, owned by the shared 1000:999 identity.

    `ot-engine` mounts `playback_cache` at `/scratch/playback`; a fresh named volume is
    initialised from the image's directory, so `engine/Dockerfile.prod` must create it with
    `install -d -o 1000 -g 999` (the backend Dockerfiles do not and need not).
    """
    mounted = _all_backend_named_volume_targets(engine=True)
    assert "/scratch/playback" in mounted, "the walk no longer finds the engine's playback volume"
    text = DOCKERFILE_ENGINE.read_text(encoding="utf-8")
    # One `install -d` may create several directories (hadolint DL3059 merges the RUN lines).
    reserved = {
        path
        for match in re.finditer(
            r"^RUN install -d -o 1000 -g 999 (?:-m \S+ )?(/[^\n\\]+?)\s*$", text, re.MULTILINE
        )
        for path in match.group(1).split()
    }
    missing = sorted(mounted - reserved)
    assert not missing, (
        f"engine/Dockerfile.prod does not `install -d -o 1000 -g 999` these named-volume "
        f"mount points, so a fresh volume lands root-owned and the non-root engine cannot "
        f"write it: {missing}"
    )
