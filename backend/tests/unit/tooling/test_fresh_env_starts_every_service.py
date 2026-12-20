"""A fresh install's ``.env`` gives every service what it needs to start (defect D-036).

2026-12-20: cutting ``.env.example`` to the basic set removed names that no ``${...}`` in a compose
file mentions because a third-party image reads them inside its container: Silo exits without
``MINIO_ROOT_USER``, and Postgres created a database named ``postgres`` while the backend connects
to ``opentranscribe``. The name scanners saw neither, and the golden test renders with no
``env_file`` at all.

This test builds a ``.env`` the way a real install does, with the release-test generator
``et_write_prod_env`` over ``.env.example`` (the same code ``isolated-prod-env.sh`` runs), renders
the compose chains against it with ``env_file`` resolved, and checks what each container would
receive:

- each third-party image gets the variables it cannot start without (``REQUIRED``);
- Postgres, Redis and Silo agree with the backend on database name, user, passwords and the MinIO
  root user, where the backend's values are what ``app.core.config.Settings`` computes from the
  backend service's own resolved environment (its defaults live in ``settings_storage.py``, so no
  second copy is kept here);
- every service that runs the backend image points its Celery broker and result backend at the
  Redis service, never at ``localhost`` (the default when ``REDIS_HOST`` is missing).

Docs read: ``docker compose config`` and ``env_file`` merge order (inline ``environment`` wins)
https://docs.docker.com/reference/compose-file/services/#env_file; the Postgres image variables
https://hub.docker.com/_/postgres ("POSTGRES_PASSWORD", "POSTGRES_USER", "POSTGRES_DB").

It needs the Docker CLI and no running stack. Nothing here reads the operator's ``.env``: the chain
is rendered from a copy of the compose files in a temporary directory beside a generated one with
fixed fake secrets.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path
from urllib.parse import urlsplit

import pytest

from tests.fixtures.compose_tree import copy_compose_files
from tests.unit.tooling.test_compose_config_golden import CHAINS
from tests.unit.tooling.test_compose_config_golden import compose_files

# The Docker CLI is not in the gate's test image; the host venv and CI run this.
pytestmark = pytest.mark.host_venv_only

REPO = Path(__file__).resolve().parents[4]
BACKEND = REPO / "backend"
GENERATOR = REPO / "scripts" / "release-tests" / "lib" / "env-template.sh"

#: Image repository -> variables the container cannot start without. Docs: postgres
#: https://hub.docker.com/_/postgres; Silo (the MinIO fork) refuses to start with no root user or
#: password, "Missing credential environment variable MINIO_ROOT_USER"; nginx renders
#: ``server_name`` from NGINX_SERVER_NAME; lldap https://github.com/lldap/lldap#configuration.
REQUIRED: dict[str, tuple[str, ...]] = {
    "postgres": ("POSTGRES_PASSWORD",),
    "pgsty/silo": ("MINIO_ROOT_USER", "MINIO_ROOT_PASSWORD"),
    "nginx": ("NGINX_SERVER_NAME",),
    "lldap/lldap": ("LLDAP_JWT_SECRET", "LLDAP_LDAP_USER_PASS", "LLDAP_LDAP_BASE_DN"),
}
#: Third-party images every chain must contain, so a renamed image cannot empty the checks.
ALWAYS = ("postgres", "redis", "pgsty/silo", "opensearchproject/opensearch")
KMS_KEY = re.compile(r"^[^:]+:[A-Za-z0-9+/]{43}=$")
BACKEND_IMAGE = "opentranscribe-backend"
#: One-shot services that run a shell script defaulting a variable themselves (``mc`` in the Silo
#: image: ``${MINIO_ROOT_USER:-minioadmin}``), so they start without the value in their own env.
SHELL_DEFAULTED = frozenset({"minio-init"})

#: (chain, lines a caller adds to the generated ``.env``, images that chain must also hold). The
#: nginx name is what ``opentranscribe.sh`` writes before it loads the overlay.
CASES = {
    "dev": ("dev", {}, ()),
    "prod": ("prod", {}, ()),
    "prod-lite": ("prod-lite", {}, ()),
    "prod-offline": ("prod-offline", {}, ()),
    "prod-security-on": ("prod", {"OPENSEARCH_DISABLE_SECURITY": "false"}, ()),
    "prod-nginx": ("prod-nginx", {"NGINX_SERVER_NAME": "ot.example.test"}, ("nginx",)),
    "dev-ldap-test": ("dev-ldap-test", {}, ("lldap/lldap",)),
}

#: Read by a child process that imports the backend's settings under one service's environment.
_SETTINGS_PROBE = """
import json, sys
sys.path.insert(0, sys.argv[1])
from app.core.config import settings as s
print(json.dumps({
    "POSTGRES_DB": s.POSTGRES_DB, "POSTGRES_USER": s.POSTGRES_USER,
    "POSTGRES_PASSWORD": s.POSTGRES_PASSWORD, "MINIO_ROOT_USER": s.MINIO_ROOT_USER,
    "MINIO_ROOT_PASSWORD": s.MINIO_ROOT_PASSWORD, "REDIS_PASSWORD": s.REDIS_PASSWORD,
    "CELERY_BROKER_URL": s.CELERY_BROKER_URL, "CELERY_RESULT_BACKEND": s.CELERY_RESULT_BACKEND,
}))
"""

Service = dict[str, object]


def generate_env(example: Path, dest: Path, extra: dict[str, str]) -> None:
    """``dest`` = ``example`` through ``et_write_prod_env``, secrets fixed, plus ``extra`` lines."""
    script = (
        f"source '{GENERATOR}'\n"
        # Fixed fake secrets: hex of the right length, never random, so a failure reproduces.
        'et_rand_hex() { printf "%0*d" "$(( ${1:-32} * 2 ))" 7; }\n'
        f"et_write_prod_env '{example}' '{dest}'\n"
    )
    done = subprocess.run(
        ["bash", "-c", script], capture_output=True, text=True, timeout=60, check=False
    )
    assert done.returncode == 0, done.stderr
    with dest.open("a", encoding="utf-8") as handle:
        handle.writelines(f"{key}={value}\n" for key, value in extra.items())


def stage(root: Path, target: Path, extra: dict[str, str], example: Path | None = None) -> None:
    """The compose files of ``root`` and a generated ``.env`` of its ``.env.example`` in ``target``."""
    copy_compose_files(root, target)
    generate_env(example or root / ".env.example", target / ".env", extra)


def render(target: Path, chain: str) -> dict[str, Service]:
    """``docker compose config`` of ``chain`` in ``target``, ``env_file`` resolved: name -> service."""
    files = compose_files(target)
    command = ["docker", "compose", "-p", "fresh", "--env-file", str(target / ".env")]
    for name in CHAINS[chain]:
        command += ["-f", files[name]]
    command += ["config", "--format", "json"]
    # No shell variable reaches the render: the generated ``.env`` is the only input.
    shell = {"PATH": os.environ["PATH"], "HOME": os.environ.get("HOME", "/")}
    done = subprocess.run(
        command, cwd=target, env=shell, capture_output=True, text=True, timeout=120, check=False
    )
    assert done.returncode == 0, f"{' '.join(command)}\n{done.stderr}"
    services: dict[str, Service] = json.loads(done.stdout)["services"]
    return services


def environment(service: Service) -> dict[str, str]:
    """The variables a service's container is given, ``None`` (pass-through from the shell) dropped."""
    raw = service.get("environment") or {}
    assert isinstance(raw, dict)
    return {key: str(value) for key, value in raw.items() if value is not None}


def repository(service: Service) -> str:
    """``postgres:17@sha256:..`` -> ``postgres``; ``docker.io/pgsty/silo:tag`` -> ``pgsty/silo``."""
    image = str(service["image"]).split("@")[0].removeprefix("docker.io/")
    head, _, tail = image.rpartition(":")
    return head if head and "/" not in tail else image


def backend_settings(env: dict[str, str], scratch: Path) -> dict[str, str]:
    """What the backend's ``Settings`` computes inside a container given exactly ``env``."""
    child = {**env, "TESTING": "1", "PATH": os.environ["PATH"]}
    # Container paths the host cannot create; their value is not what is checked here.
    for name in ("TEMP_DIR", "MODEL_BASE_DIR"):
        child[name] = str(scratch / name)
    done = subprocess.run(
        [sys.executable, "-I", "-c", _SETTINGS_PROBE, str(BACKEND)],
        cwd=scratch,
        env=child,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    if done.returncode != 0:
        return {"error": done.stderr.strip().splitlines()[-1] if done.stderr else "no output"}
    settings: dict[str, str] = json.loads(done.stdout.strip().splitlines()[-1])
    return settings


def _postgres_names(env: dict[str, str]) -> tuple[str, str]:
    """The user and database the Postgres image creates: each defaults as documented."""
    user = env.get("POSTGRES_USER") or "postgres"
    return user, env.get("POSTGRES_DB") or user


def _kms_problems(name: str, env: dict[str, str]) -> list[str]:
    if env.get("MINIO_KMS_AUTO_ENCRYPTION") != "on" or KMS_KEY.match(
        env.get("MINIO_KMS_SECRET_KEY", "")
    ):
        return []
    return [
        f"{name}: MINIO_KMS_AUTO_ENCRYPTION=on without a MINIO_KMS_SECRET_KEY of the right form"
    ]


def _required_problems(services: dict[str, Service]) -> list[str]:
    found: list[str] = []
    for name, service in services.items():
        if name in SHELL_DEFAULTED:
            continue
        repo, env = repository(service), environment(service)
        found += [
            f"{name} ({repo}): {variable} is empty or missing"
            for variable in REQUIRED.get(repo, ())
            if not env.get(variable)
        ]
        if repo == "pgsty/silo" and name == "minio":
            found += _kms_problems(name, env)
        if repo == "opensearchproject/opensearch" and env.get("DISABLE_SECURITY_PLUGIN") == "false":
            if not env.get("OPENSEARCH_INITIAL_ADMIN_PASSWORD"):
                found.append(
                    f"{name}: security is on and OPENSEARCH_INITIAL_ADMIN_PASSWORD is empty"
                )
    return found


def _agreement_problems(services: dict[str, Service], backend: dict[str, str]) -> list[str]:
    found: list[str] = []
    for name, service in services.items():
        repo, env = repository(service), environment(service)
        if repo == "postgres":
            user, database = _postgres_names(env)
            if database != backend["POSTGRES_DB"]:
                found.append(
                    f"{name} creates database {database!r}, the backend connects to "
                    f"{backend['POSTGRES_DB']!r} (POSTGRES_DB)"
                )
            if user != backend["POSTGRES_USER"]:
                found.append(
                    f"{name} user {user!r} is not the backend's {backend['POSTGRES_USER']!r}"
                )
            if env.get("POSTGRES_PASSWORD") != backend["POSTGRES_PASSWORD"]:
                found.append(f"{name}: POSTGRES_PASSWORD differs from the backend's")
        if repo == "pgsty/silo" and name == "minio":
            if env.get("MINIO_ROOT_USER") != backend["MINIO_ROOT_USER"]:
                found.append(
                    f"{name} root user {env.get('MINIO_ROOT_USER')!r} is not the backend's "
                    f"{backend['MINIO_ROOT_USER']!r} (MINIO_ROOT_USER)"
                )
            if env.get("MINIO_ROOT_PASSWORD") != backend["MINIO_ROOT_PASSWORD"]:
                found.append(f"{name}: MINIO_ROOT_PASSWORD differs from the backend's")
        if repo == "redis":
            password = backend["REDIS_PASSWORD"]
            command = json.dumps(service.get("command"))
            if not password or password not in command:
                found.append(f"{name} does not require the password the backend sends")
    return found


def _redis_name(services: dict[str, Service]) -> str:
    return next(name for name, service in services.items() if repository(service) == "redis")


def _celery_problems(services: dict[str, Service], scratch: Path) -> list[str]:
    redis = _redis_name(services)
    found: list[str] = []
    for name, service in services.items():
        if BACKEND_IMAGE not in repository(service):
            continue
        settings = backend_settings(environment(service), scratch)
        if "error" in settings:
            found.append(f"{name}: the backend settings do not load: {settings['error']}")
            continue
        for setting in ("CELERY_BROKER_URL", "CELERY_RESULT_BACKEND"):
            host = urlsplit(settings[setting]).hostname
            if host != redis:
                found.append(f"{name}: {setting} points at {host!r}, not the {redis!r} service")
    return found


def problems(target: Path, chain: str, required_images: tuple[str, ...]) -> list[str]:
    """Every way the staged tree's ``chain`` would leave a service without what it needs."""
    services = render(target, chain)
    scratch = target / "scratch"
    scratch.mkdir(exist_ok=True)
    found = [
        f"no service runs the {image} image, so its checks did not run"
        for image in (*ALWAYS, *required_images)
        if image not in {repository(service) for service in services.values()}
    ]
    backend = backend_settings(environment(services["backend"]), scratch)
    if "error" in backend:
        return [*found, f"backend: the settings do not load: {backend['error']}"]
    return [
        *found,
        *_required_problems(services),
        *_agreement_problems(services, backend),
        *_celery_problems(services, scratch),
    ]


@pytest.mark.parametrize("case", sorted(CASES))
def test_a_fresh_env_starts_every_service_of_the_chain(case: str, tmp_path: Path) -> None:
    chain, extra, images = CASES[case]
    stage(REPO, tmp_path, extra)
    assert problems(tmp_path, chain, images) == []


def _without(path: Path, text: str, *, inside: tuple[str, str] | None = None) -> None:
    """Delete ``text`` from a copied compose file, within ``inside`` (start, end markers) if given."""
    content = path.read_text(encoding="utf-8")
    start, end = 0, len(content)
    if inside:
        start = content.index(inside[0])
        end = content.index(inside[1], start)
    assert text in content[start:end], f"{text!r} is not in {path.name}"
    path.write_text(
        content[:start] + content[start:end].replace(text, "", 1) + content[end:],
        encoding="utf-8",
    )


def _planted(
    tmp_path: Path, text: str, template_line: str = "", **where: tuple[str, str]
) -> list[str]:
    """Problems of the dev chain with ``text`` cut from the base file and a template line dropped.

    ``.env.example`` and the compose file each supply some values, so a plant that breaks one
    must also leave the other without it, as the tree was before each fix.
    """
    example = tmp_path / "example.env"
    lines = (REPO / ".env.example").read_text(encoding="utf-8").splitlines(keepends=True)
    assert not template_line or template_line + "\n" in lines
    example.write_text("".join(line for line in lines if line.strip() != template_line))
    stage(REPO, tmp_path, {}, example)
    _without(tmp_path / compose_files(tmp_path)["base"], text, **where)
    return problems(tmp_path, "dev", ())


def test_a_postgres_that_does_not_name_the_database_is_reported(tmp_path: Path) -> None:
    """The 2026-12-20 postgres defect: the image creates ``postgres``, the backend wants its own."""
    found = _planted(tmp_path, "      - POSTGRES_DB=${POSTGRES_DB:-opentranscribe}\n")
    assert len(found) == 1
    assert found[0].startswith("postgres creates database 'postgres'")


def test_a_minio_with_no_root_user_is_reported(tmp_path: Path) -> None:
    """The 2026-12-20 Silo defect: no ``MINIO_ROOT_USER`` and the container exits."""
    found = _planted(
        tmp_path,
        "      - MINIO_ROOT_USER=${MINIO_ROOT_USER:-minioadmin}\n",
        "MINIO_ROOT_USER=minioadmin",
    )
    assert any(line.startswith("minio (pgsty/silo): MINIO_ROOT_USER is empty") for line in found)


def test_a_flower_with_no_redis_host_is_reported(tmp_path: Path) -> None:
    """Flower named its broker but not ``REDIS_HOST``, so its result backend was ``localhost``."""
    found = _planted(
        tmp_path, "      - REDIS_HOST=redis\n", inside=("\n  flower:\n", "\n  docs:\n")
    )
    assert found == ["flower: CELERY_RESULT_BACKEND points at 'localhost', not the 'redis' service"]
