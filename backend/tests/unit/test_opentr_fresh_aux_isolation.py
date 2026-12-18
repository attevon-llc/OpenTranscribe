"""Every ``--with-*`` overlay must be isolated by ``--fresh`` (issue #347).

A fresh deployment gets its own compose project, container names, ports and
volumes so it cannot collide with the main stack or survive ``fresh-destroy``.
Issue #347 did that for the aux overlays — but the list is a hand-maintained
dispatch in ``opentr.sh``, and **``--with-llm-test`` was silently missing from
it**. That overlay hard-codes a ``container_name`` AND publishes a loopback
port, so a fresh stack collided with the main one on
``opentranscribe-llm-test-vllm`` / 5195, and because its services were never
recorded in the deployment's ``.aux`` file, ``fresh-destroy`` walked past them
and left a multi-GB vLLM holding a GPU.

Nothing caught it, because nothing enumerated the flags. This does.

Static, over the shell source: starting twelve stacks to find out is not a
test anyone would run.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest

from tests.unit.tooling._opentr_source import opentr_text

OPENTR = Path(__file__).resolve().parents[3] / "opentr.sh"

#: Flags deliberately NOT isolated, each with the reason it is exempt. An entry
#: here is a decision, not a backlog item — adding one silently is how the
#: llm-test gap would come back.
EXEMPT: dict[str, str] = {
    "WITH_WATCH_FLAG": (
        "deploy/compose/docker-compose.watch.yml binds LIVE host directories and declares no "
        "container_name or ports; opentr.sh warns rather than isolating it, "
        "because there is nothing project-scoped to re-pin."
    ),
    "WITH_BACKUP_FLAG": (
        "deploy/compose/docker-compose.backup.yml binds live host directories, same as watch, "
        "and likewise declares no container_name or ports."
    ),
    "WITH_SCRATCH_TMPFS_FLAG": (
        "deploy/compose/docker-compose.scratch-tmpfs.yml declares no container_name or ports — it only "
        "overrides the driver of the already-existing, already project-namespaced "
        "pipeline_scratch named volume (docker compose auto-prefixes named volumes with "
        "COMPOSE_PROJECT_NAME), so there is nothing left for --fresh to re-pin."
    ),
}


@pytest.fixture(scope="module")
def source() -> str:
    assert OPENTR.is_file(), f"opentr.sh not found at {OPENTR}"
    return opentr_text()


def _with_flags(source: str) -> set[str]:
    """Every ``WITH_*_FLAG`` variable the script tests for."""
    return set(re.findall(r"\bWITH_[A-Z0-9_]+_FLAG\b", source))


def _isolated_flags(source: str) -> set[str]:
    """Flags with a branch in the ``--fresh`` aux dispatch.

    Keyed on the branch appending to ``_aux_files`` / ``_aux_services`` /
    ``_port_vars``, which is what actually causes isolation — not on the flag
    merely being mentioned somewhere in the file.
    """
    isolated: set[str] = set()
    for match in re.finditer(
        r'^(?P<indent>[ \t]*)if \[ -n "\$(?P<flag>WITH_[A-Z0-9_]+_FLAG)" \]; then\n'
        r"(?P<body>.*?)\n(?P=indent)fi$",
        source,
        re.DOTALL | re.MULTILINE,
    ):
        flag, body = match.group("flag"), match.group("body")
        if "_aux_files+=" in body or "_aux_services+=" in body or "_port_vars+=" in body:
            isolated.add(flag)
    return isolated


def test_every_with_flag_is_either_isolated_or_explicitly_exempt(source):
    flags = _with_flags(source)
    isolated = _isolated_flags(source)

    unaccounted = flags - isolated - set(EXEMPT)
    assert not unaccounted, (
        f"these --with-* flags are neither isolated by --fresh nor listed as "
        f"exempt: {sorted(unaccounted)}. A fresh stack running one of them will "
        f"collide with the main stack on container names or ports, and "
        f"fresh-destroy will not clean it up."
    )


def test_the_llm_test_overlay_is_isolated(source):
    """The specific regression, named so its absence fails loudly."""
    assert "WITH_LLM_TEST_FLAG" in _isolated_flags(source)
    assert "FRESH_LLM_TEST_SERVICES=(llm-test-vllm llm-test-ollama)" in source
    assert "LLM_TEST_PORT=5195" in source, "the vLLM port must take the fresh offset"
    assert "LLM_TEST_OLLAMA_PORT=5196" in source


def test_the_engine_overlay_and_its_sweep_file_are_isolated(source):
    """Every fresh stack re-pins the engine, and the sweep overlay is recorded with it.

    The engine publishes no port, so there is nothing to offset; what a fresh stack must not share
    is the secret file, the models directory (a host bind) and the image tag, which
    `engine_fresh_pin` moves under `.fresh/<name>/`.
    """
    isolated = _isolated_flags(source)
    assert "WITH_ENGINE_SWEEP_FLAG" in isolated
    fresh_block = source[source.index('if [ -n "$FRESH_FLAG" ]; then') :]
    fresh_block = fresh_block[: fresh_block.index("fresh_prod_dispatch")]
    assert '_aux_services+=("${FRESH_ENGINE_SERVICES[@]' in fresh_block, "re-pinned unconditionally"
    assert 'engine_fresh_pin "$FRESH_NAME"' in fresh_block
    assert "FRESH_ENGINE_SERVICES=(ot-engine)" in (
        OPENTR.parent / "scripts" / "lib" / "engine-overlay.sh"
    ).read_text(encoding="utf-8")


def test_the_llm_gpu_id_is_deliberately_not_offset(source):
    """A port offset must never renumber a GPU.

    `LLM_TEST_GPU_DEVICE_ID` names a physical card. Sweeping it into the offset
    machinery alongside the ports would silently move a fresh stack's inference
    onto whichever card happened to be offset-many slots along — on this host,
    someone else's.
    """
    assert "LLM_TEST_GPU_DEVICE_ID=" not in "\n".join(
        re.findall(r"FRESH_[A-Z_]*PORT_VARS=\((.*?)\)", source, re.DOTALL)
    )


def test_the_isolation_scanner_would_notice_an_unisolated_flag():
    """Must-fire control.

    The two tests above are satisfied by a scanner that returns every flag it
    sees. This proves it reads the dispatch body and can report absence — the
    exact failure mode that let llm-test through.
    """
    isolated_shape = (
        '    if [ -n "$WITH_EXAMPLE_FLAG" ]; then\n'
        '        _aux_files+=("docker-compose.example.yml")\n'
        "    fi"
    )
    bare_shape = '    if [ -n "$WITH_BARE_FLAG" ]; then\n        echo hello\n    fi'

    assert _isolated_flags(isolated_shape) == {"WITH_EXAMPLE_FLAG"}
    assert _isolated_flags(bare_shape) == set()
    assert _with_flags(bare_shape) == {"WITH_BARE_FLAG"}


@pytest.mark.parametrize("flag", sorted(EXEMPT))
def test_every_exemption_names_a_real_flag_and_carries_a_reason(flag, source):
    """A stale exemption is worse than none: it hides a flag nobody isolated."""
    assert flag in _with_flags(source), f"{flag} is exempt but no longer exists"
    assert len(EXEMPT[flag]) > 40, f"{flag}'s exemption needs a written reason"


def _overlay_files_for_flag(source: str, flag: str) -> set[str]:
    """Compose overlay filenames the flag's OWN dispatch block references.

    Indentation-aware rather than windowed: a fixed line-count window picked
    up a NEIGHBOURING flag's overlay once two dispatch blocks landed close
    together (``WITH_WATCH_FLAG``'s window reached into ``WITH_SMB_TEST_FLAG``'s
    block and reported its port-publishing overlay as WATCH's — a false
    positive that would have made this exact safeguard un-mergeable). The
    opentr.sh dispatch blocks nest with 2-space indents, so the flag's own
    block ends at the first later line matching its own indentation + ``fi``;
    anything nested deeper (the ``if [ -f ... ]`` existence check inside) is
    skipped rather than treated as the close.
    """
    lines = source.splitlines()
    marker = f'if [ -n "${flag}" ]; then'
    files: set[str] = set()
    for i, line in enumerate(lines):
        if marker not in line:
            continue
        indent = line[: len(line) - len(line.lstrip(" "))]
        close = f"{indent}fi"
        j = i + 1
        while j < len(lines) and lines[j] != close:
            j += 1
        block = "\n".join(lines[i:j])
        files.update(
            re.findall(r"-f ((?:deploy/compose/(?:\w+/)?)?docker-compose\.[\w.-]+\.yml)", block)
        )
    return files


def _isolation_contract_violation(text: str) -> str | None:
    """None if a compose overlay's text declares neither ``ports:`` nor
    ``container_name:`` for any service (i.e. it is safe to exempt from
    ``--fresh`` isolation); otherwise the property that disqualifies it.
    """
    if re.search(r"^\s*ports:\s*$", text, re.MULTILINE):
        return "ports:"
    if re.search(r"^\s*container_name:", text, re.MULTILINE):
        return "container_name:"
    return None


@pytest.mark.parametrize("flag", sorted(EXEMPT))
def test_every_exemption_reason_is_factually_true(flag, source):
    """Guards the exact bug this file exists to catch, one level deeper.

    ``--with-pki``'s exemption *said* "layers onto existing services... rather
    than adding its own" — true of ``container_name``, false of ``ports:``
    (``deploy/compose/docker-compose.pki.yml`` publishes ``PKI_HTTPS_PORT``). Nothing checked
    the prose against the file it described, so the wrong exemption sat there
    until read by hand. This reads the actual overlay(s) each exempt flag
    loads and asserts neither property appears — the two an exemption's
    reason is implicitly claiming absent, and the two ``--fresh`` isolation
    (FRESH_*_PORT_VARS / FRESH_*_SERVICES) exists to re-pin.
    """
    repo_root = OPENTR.parent
    overlay_files = _overlay_files_for_flag(source, flag)
    assert overlay_files, (
        f"{flag}'s exemption names no compose overlay in its dispatch block to "
        f"verify the claim against"
    )
    for filename in sorted(overlay_files):
        path = repo_root / filename
        assert path.is_file(), f"{flag} references {filename}, which does not exist"
        violation = _isolation_contract_violation(path.read_text(encoding="utf-8"))
        assert violation is None, (
            f"{filename} (exempt via {flag}) declares '{violation}' — it needs real "
            f"--fresh isolation (FRESH_*_PORT_VARS/_port_vars+= for ports, "
            f"FRESH_*_SERVICES/_aux_services+= for container_name), not an exemption. "
            f"This is exactly the --with-pki regression this test suite exists to catch."
        )


def test_the_exemption_fact_checker_would_notice_a_false_claim():
    """Must-fire control for ``_isolation_contract_violation``.

    Reproduces the actual #5 shape: an exemption whose named overlay DOES
    publish a port (or hard-codes a container_name). Exercises the same
    helper the real test calls, so this cannot pass on logic the real test
    does not use.
    """
    assert _isolation_contract_violation("services:\n  a:\n    ports:\n      - 1:1\n") == "ports:"
    assert (
        _isolation_contract_violation("services:\n  a:\n    container_name: x\n")
        == "container_name:"
    )
    assert _isolation_contract_violation("services:\n  a:\n    image: alpine\n") is None


def test_the_overlay_extractor_finds_the_flag_own_dispatch_reference():
    """Must-fire control for ``_overlay_files_for_flag``.

    Includes the actual regression shape: a NESTED ``if``/``fi`` (the
    existence check every real dispatch block has) between the flag's own
    ``if`` and its close, plus a second flag's block immediately afterward —
    the extractor must stop at its own close and not bleed into the next
    flag's overlay.
    """
    fake_source = (
        'if [ -n "$WITH_FAKE_FLAG" ]; then\n'
        '  if [ -f "docker-compose.fake.yml" ]; then\n'
        "    -f docker-compose.fake.yml\n"
        "  fi\n"
        "fi\n"
        'if [ -n "$WITH_OTHER_FLAG" ]; then\n'
        "  -f docker-compose.other.yml\n"
        "fi"
    )
    assert _overlay_files_for_flag(fake_source, "WITH_FAKE_FLAG") == {"docker-compose.fake.yml"}
    assert _overlay_files_for_flag(fake_source, "WITH_OTHER_FLAG") == {"docker-compose.other.yml"}


# --- prod + nginx / PKI combinations (#1264 item 5) ---------------------------------------------
#
# `start prod --fresh` loads deploy/compose/docker-compose.prod.yml and, when NGINX_SERVER_NAME is set, the nginx
# proxy (hard-coded container_name, host 80/443); --with-pki loads deploy/compose/docker-compose.pki.yml. None of
# those are --with-* dispatch blocks the scanner above sees, so each prod overlay is enumerated
# here against the tables in scripts/lib/fresh-prod.sh.

FRESH_PROD_LIB = OPENTR.parent / "scripts" / "lib" / "fresh-prod.sh"

#: prod-chain overlay -> (lib array of its services, lib array of its port vars)
PROD_OVERLAYS: dict[str, tuple[str | None, str | None]] = {
    "deploy/compose/docker-compose.nginx.yml": ("FRESH_NGINX_SERVICES", "FRESH_NGINX_PORT_VARS"),
    "deploy/compose/docker-compose.pki.yml": (None, "FRESH_PKI_PROD_PORT_VARS"),
}


def _bash_array(text: str, name: str) -> list[str]:
    match = re.search(rf"^{name}=\((.*?)\)", text, re.DOTALL | re.MULTILINE)
    assert match, f"{name} is not defined"
    body = re.sub(r"#[^\n]*", "", match.group(1))
    return [t.strip("\"'") for t in body.split()]


def _compose_published_vars(text: str) -> dict[str, str]:
    """``VAR -> default`` for every host port an overlay publishes via ``${VAR:-default}``."""
    return dict(re.findall(r'-\s*"(?:\$\{\w+:-[\d.]+\}:)?\$\{(\w+):-(\d+)\}:\d+"', text))


@pytest.fixture(scope="module")
def prod_lib() -> str:
    assert FRESH_PROD_LIB.is_file(), "scripts/lib/fresh-prod.sh is missing"
    return FRESH_PROD_LIB.read_text(encoding="utf-8")


@pytest.mark.parametrize("overlay", sorted(PROD_OVERLAYS))
def test_every_prod_overlay_name_and_port_is_isolated(overlay, prod_lib):
    services_array, ports_array = PROD_OVERLAYS[overlay]
    text = (OPENTR.parent / overlay).read_text(encoding="utf-8")

    named = re.findall(r"^  (\S+):\n(?:(?!^  \S).*\n)*?    container_name:", text, re.MULTILINE)
    if named:
        assert services_array, f"{overlay} hard-codes container_name but no services table"
        assert set(named) <= set(_bash_array(prod_lib, services_array)), (
            f"{overlay} names {named}; {services_array} must re-pin them into the fresh project"
        )
    published = _compose_published_vars(text)
    assert published, f"{overlay}: port scanner found no published port (scanner is blind)"
    recorded = dict(e.split("=") for e in _bash_array(prod_lib, ports_array or ""))
    assert published == recorded, (
        f"{overlay} publishes {published} but {ports_array} offsets {recorded}: a prod --fresh "
        f"stack would bind the main stack's host port"
    )


def test_prod_base_ports_are_offset_by_the_shared_port_table(source):
    prod = (OPENTR.parent / "deploy/compose/docker-compose.prod.yml").read_text(encoding="utf-8")
    published = _compose_published_vars(prod)
    assert {"FRONTEND_PORT", "DOCS_PORT"} <= set(published)
    table = dict(
        e.split("=") for e in re.findall(r'"(\w+_PORT=\d+)"', source.split("FRESH_PORT_VARS=(")[1])
    )
    for var, default in published.items():
        assert table.get(var) == default, f"{var} is not offset by FRESH_PORT_VARS"


def test_prod_fresh_never_loads_the_nas_overlay(source):
    fresh_block = source.split("# ── Fresh deployment mode")[1].split('if [ -n "$GPU_SCALE_FLAG"')[
        0
    ]
    assert 'NO_NAS_FLAG="--no-nas"' in fresh_block and 'NAS_FLAG=""' in fresh_block
    assert '"$ENVIRONMENT" != "dev" ] && [ "$ENVIRONMENT" != "prod"' in fresh_block


def _run_dispatch(prod_lib: str, env: str, *, nginx: bool, pki: bool, build: bool) -> str:
    import subprocess

    script = f"""
set -u
cd {OPENTR.parent}
source scripts/lib/fresh-prod.sh
ENVIRONMENT={env}; BUILD_FLAG={"--build" if build else ""}; WITH_PKI_FLAG={"1" if pki else ""}
NGINX_SERVER_NAME={"x.test" if nginx else ""}; FRESH_PROJECT=otfresh-t
_port_vars=(); _aux_files=(); _aux_services=()
fresh_prod_dispatch
echo "ports=${{_port_vars[*]:-}}"; echo "files=${{_aux_files[*]:-}}"; echo "svc=${{_aux_services[*]:-}}"
echo "tag=${{OT_IMAGE_TAG:-}}"
"""
    return subprocess.run(["bash", "-c", script], capture_output=True, text=True, check=True).stdout


def test_prod_dispatch_records_nginx_pki_and_project_tag(prod_lib):
    out = _run_dispatch(prod_lib, "prod", nginx=True, pki=True, build=True)
    assert "NGINX_HTTP_PORT=80 NGINX_HTTPS_PORT=443 PKI_HTTPS_PORT=5182" in out
    assert (
        "deploy/compose/docker-compose.prod.yml deploy/compose/docker-compose.local.yml deploy/compose/docker-compose.nginx.yml"
        in out
    )
    assert "svc=nginx" in out
    assert "tag=otfresh-t" in out, "a --build must not retag the main stack's :latest"


def test_prod_dispatch_is_inert_in_dev_and_skips_nginx_without_a_server_name(prod_lib):
    dev = _run_dispatch(prod_lib, "dev", nginx=True, pki=True, build=True)
    assert "ports=\nfiles=\nsvc=\ntag=" in dev
    plain = _run_dispatch(prod_lib, "prod", nginx=False, pki=False, build=False)
    assert "nginx" not in plain and "files=deploy/compose/docker-compose.prod.yml" in plain


# --- --with-embeddings (TEI sidecar, v0.8.0 plan section 2.7) ------------------------------------

EMBEDDINGS_OVERLAY = OPENTR.parent / "deploy/compose/services/docker-compose.embeddings.yml"
EMBEDDINGS_LIB = OPENTR.parent / "scripts" / "lib" / "embeddings-overlay.sh"


@pytest.fixture(scope="module")
def embeddings_lib() -> str:
    return EMBEDDINGS_LIB.read_text(encoding="utf-8")


def test_the_embeddings_overlay_is_isolated(source):
    assert "WITH_EMBEDDINGS_FLAG" in _isolated_flags(source)
    # The flag's row names its selector; the file comes from the overlay table at run time.
    assert '"WITH_EMBEDDINGS_FLAG|--with-embeddings|embeddings"' in source
    table = (OPENTR.parent / "deploy" / "compose" / "overlays.tsv").read_text(encoding="utf-8")
    assert "\n--with-embeddings\tdeploy/compose/services/docker-compose.embeddings.yml\t" in table


def test_every_embeddings_port_and_service_is_recorded_for_fresh(embeddings_lib):
    text = EMBEDDINGS_OVERLAY.read_text(encoding="utf-8")
    published = _compose_published_vars(text.replace("127.0.0.1:", "${X:-127.0.0.1}:"))
    assert set(published) == {"EMBEDDINGS_A_PORT", "EMBEDDINGS_B_PORT", "EMBEDDINGS_C_PORT"}, (
        "the overlay publishes a port the fresh table does not know about (or vice versa)"
    )
    recorded = dict(e.split("=") for e in _bash_array(embeddings_lib, "FRESH_EMBEDDINGS_PORT_VARS"))
    assert recorded == published, "a --fresh stack would bind the main stack's TEI port"
    services = set(re.findall(r"^  (text-embeddings[\w-]*):", text, re.MULTILINE))
    assert services == set(_bash_array(embeddings_lib, "FRESH_EMBEDDINGS_SERVICES"))


def test_the_embeddings_preflight_checks_only_the_enabled_slots(source):
    """Slots sit behind profiles; checking all three refuses a run over ports nothing binds."""
    assert "embeddings_enabled_port_entries" in source
    assert not any("EMBEDDINGS_" in v for v in _bash_array(source, "OT_PROFILE_GATED_PORT_VARS"))
    out = _run_embeddings(
        "embeddings_parse_flag --with-embeddings=a,c; embeddings_enabled_port_entries"
    )
    assert out.stdout.split() == ["EMBEDDINGS_A_PORT=5191", "EMBEDDINGS_C_PORT=5193"]


def test_the_embeddings_gpu_id_is_deliberately_not_offset(embeddings_lib):
    assert "EMBEDDINGS_GPU_DEVICE_ID" not in "\n".join(
        _bash_array(embeddings_lib, "FRESH_EMBEDDINGS_PORT_VARS")
    )


def test_fresh_records_every_gpu_overlay_with_the_flag(source, embeddings_lib):
    block = re.search(
        r'if \[ -n "\$WITH_EMBEDDINGS_FLAG" \]; then\n(.*?)\n    fi', source, re.DOTALL
    )
    assert block and "FRESH_EMBEDDINGS_GPU_OVERLAYS" in block.group(1), (
        "fresh-destroy would not address the GPU overlays' chain (the #347 shape)"
    )
    for slot in "abc":
        assert f"services/docker-compose.embeddings-gpu-{slot}.yml" in embeddings_lib


def _run_embeddings(body: str, env: str = "") -> subprocess.CompletedProcess[str]:
    script = f"""
set -u
cd {OPENTR.parent}
{env}
source scripts/lib/embeddings-overlay.sh
WITH_EMBEDDINGS_FLAG=""
{body}
"""
    return subprocess.run(["bash", "-c", script], capture_output=True, text=True, check=False)


def _parse_embeddings(arg: str, env: str = "") -> subprocess.CompletedProcess[str]:
    body = f'embeddings_parse_flag {arg} || exit 7\necho "slots=$EMBEDDINGS_SLOTS gpu=$EMBEDDINGS_GPU_SLOTS"'
    return _run_embeddings(body, env)


@pytest.mark.parametrize(
    ("arg", "expected"),
    [
        ("--with-embeddings", "slots=a gpu="),
        ("--with-embeddings=gpu", "slots=a gpu=a"),
        ("--with-embeddings=a,b", "slots=a b gpu="),
        ("--with-embeddings=a,b:gpu,c:cpu", "slots=a b c gpu=b"),
    ],
)
def test_the_embeddings_flag_parses_slots_and_placement(arg, expected):
    out = _parse_embeddings(arg)
    assert out.returncode == 0 and out.stdout.strip() == expected


def test_a_slot_placement_can_come_from_its_env_var():
    out = _parse_embeddings("--with-embeddings=a,b", "export EMBEDDINGS_B_PLACEMENT=gpu")
    assert out.stdout.strip() == "slots=a b gpu=b"


@pytest.mark.parametrize(
    "arg",
    [
        "--with-embeddings=cuda",
        "--with-embeddings=d",
        "--with-embeddings=a:tpu",
        "--with-embeddings=a,a",
    ],
)
def test_the_embeddings_flag_rejects_bad_values(arg, source):
    out = _parse_embeddings(arg)
    assert out.returncode == 7 and "--with-embeddings" in out.stdout
    assert "--with-embeddings | --with-embeddings=*)" in source


def _budget(slots: str, env: str = "") -> subprocess.CompletedProcess[str]:
    return _run_embeddings(
        f"embeddings_parse_flag --with-embeddings={slots}; embeddings_budget_check", env
    )


def test_three_cpu_slots_fit_the_default_ram_budget():
    assert _budget("a,b,c").returncode == 0


def test_cpu_slots_over_the_ram_budget_are_refused():
    out = _budget("a,b,c", "export EMBEDDINGS_RAM_BUDGET_MB=3000")
    assert out.returncode == 1 and "EMBEDDINGS_RAM_BUDGET_MB" in out.stdout


def test_one_gpu_slot_fits_a_small_card_budget_and_two_do_not():
    assert _budget("a:gpu").returncode == 0
    out = _budget("a:gpu,b:gpu")
    assert out.returncode == 1 and "EMBEDDINGS_GPU_BUDGET_MB" in out.stdout


def test_gpu_zero_is_refused():
    out = _budget("a:gpu", "export EMBEDDINGS_GPU_DEVICE_ID=0")
    assert out.returncode == 1 and "GPU 0" in out.stdout


def test_a_gpu_device_id_of_zero_does_not_matter_for_cpu_slots():
    assert _budget("a,b", "export EMBEDDINGS_GPU_DEVICE_ID=0").returncode == 0


def _validate(slots: str, env: str = "") -> subprocess.CompletedProcess[str]:
    return _run_embeddings(
        f"embeddings_parse_flag --with-embeddings={slots}; embeddings_validate_slots", env
    )


def test_models_must_be_pinned_by_a_commit_sha():
    assert _validate("a,b").returncode == 0
    out = _validate("a", "export EMBEDDINGS_A_REVISION=main")
    assert out.returncode == 1 and "40-hex" in out.stdout


def test_slot_c_has_no_default_model():
    out = _validate("c")
    assert out.returncode == 1 and "EMBEDDINGS_C_MODEL_ID" in out.stdout
    env = "export EMBEDDINGS_C_MODEL_ID=org/m EMBEDDINGS_C_REVISION=" + "0" * 40
    assert _validate("c", env).returncode == 0


def test_enabling_slots_exports_profiles_urls_and_a_derived_memory_limit():
    out = _run_embeddings(
        "embeddings_parse_flag --with-embeddings=a,b; embeddings_export_env;"
        ' echo "$COMPOSE_PROFILES|$SEARCH_EMBEDDING_REMOTE_URLS|$EMBEDDINGS_A_MEM_LIMIT"',
        "export COMPOSE_PROFILES=gpu-scale",
    )
    assert out.stdout.strip() == (
        "gpu-scale,embeddings-a,embeddings-b"
        "|http://text-embeddings-a:8080,http://text-embeddings-b:8080|1280m"
    )
