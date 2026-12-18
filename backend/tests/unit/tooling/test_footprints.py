"""``deploy/footprints.tsv`` and its one reader, ``scripts/lib/footprint.sh`` (FP-2, ruling R5).

The data file holds one row per footprint (plan 05, "Design"): ``tiny`` and ``small`` use the
home layout (``deploy/compose/docker-compose.home.yml``), ``standard`` is today's layout and the
default when no footprint is set. A value no run has measured says ``unmeasured``; it is never
invented. The library exports a row as the variables compose interpolates, never over a value
the user set in the environment or in ``.env`` (C8), and refuses with exit 2 the overlays that
set replicas or environment on the services the home layout merges.

The library is sourced by the installed manager, which runs on macOS's Bash 3.2: the last test
rejects the Bash 4 features that would break it there.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[4]
DATA = REPO_ROOT / "deploy" / "footprints.tsv"
LIBRARY = REPO_ROOT / "scripts" / "lib" / "footprint.sh"
OVERLAY = REPO_ROOT / "deploy" / "compose" / "docker-compose.home.yml"
PROFILES = REPO_ROOT / "engine" / "config" / "profiles"
COLUMNS = [
    "footprint",
    "layout",
    "cpu_worker_concurrency",
    "io_worker_concurrency",
    "search_heap",
    "engine_gpu_profile",
    "engine_cpu_profile",
    "flower",
    "docs",
    "min_ram_gb",
    "min_vram_gb",
    "evidence",
]
NOT_APPLICABLE = "-"
UNMEASURED = "unmeasured"
#: Column -> the variable the home overlay reads it as, with the overlay's written default.
OVERLAY_VARIABLES = {
    "cpu_worker_concurrency": "OT_HOME_CPU_CONCURRENCY",
    "io_worker_concurrency": "OT_HOME_IO_CONCURRENCY",
    "flower": "OT_HOME_FLOWER_REPLICAS",
    "docs": "OT_HOME_DOCS_REPLICAS",
}
#: The overlays refused with the home layout (inventory/footprints.md and plan 05, "Design").
REFUSED = [
    "deploy/compose/docker-compose.gpu-scale.yml",
    "deploy/compose/docker-compose.engine-scale.yml",
    "deploy/compose/docker-compose.demo.yml",
    "deploy/compose/dev/docker-compose.bench.yml",
    "deploy/compose/dev/docker-compose.bench-gpu.yml",
    "deploy/compose/dev/docker-compose.mock-llm.yml",
    "deploy/compose/dev/docker-compose.llm-test.yml",
    "deploy/compose/dev/docker-compose.mock-asr.yml",
]


def read_rows(path: Path = DATA) -> tuple[list[str], list[list[str]]]:
    """The header and the rows; ``#`` lines and blank lines are comments."""
    lines = [
        line.split("\t")
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.startswith("#")
    ]
    return lines[0], lines[1:]


def problems(header: list[str], rows: list[list[str]]) -> list[str]:
    """Every row has every column, and every cell is a value its column allows."""
    found = [] if header == COLUMNS else [f"header {header} is not {COLUMNS}"]
    for row in rows:
        if len(row) != len(COLUMNS) or not all(cell.strip() for cell in row):
            found.append(f"{row[0]}: {len(row)} cells, every one must be set")
            continue
        cell = dict(zip(COLUMNS, row, strict=True))
        home = cell["layout"] == "home"
        if cell["layout"] not in ("home", "split"):
            found.append(f"{row[0]}: layout {cell['layout']!r}")
        for column in ("cpu_worker_concurrency", "io_worker_concurrency"):
            if not (cell[column].isdigit() and int(cell[column]) > 0) and (
                home or cell[column] != NOT_APPLICABLE
            ):
                found.append(f"{row[0]}: {column} {cell[column]!r}")
        if not re.fullmatch(r"\d+[mg]|-", cell["search_heap"]):
            found.append(f"{row[0]}: search_heap {cell['search_heap']!r}")
        for column in ("flower", "docs"):
            if cell[column] not in ("0", "1"):
                found.append(f"{row[0]}: {column} {cell[column]!r}")
        for column in ("engine_gpu_profile", "engine_cpu_profile"):
            value = cell[column]
            if value != NOT_APPLICABLE and not (PROFILES / f"{value}.toml").is_file():
                found.append(f"{row[0]}: {column} {value!r} is not a file in {PROFILES.name}/")
        if not (cell["min_ram_gb"].isdigit() or cell["min_ram_gb"] == UNMEASURED):
            found.append(f"{row[0]}: min_ram_gb {cell['min_ram_gb']!r}")
        if not cell["min_vram_gb"].isdigit():
            found.append(f"{row[0]}: min_vram_gb {cell['min_vram_gb']!r}")
    return found


def row(name: str) -> dict[str, str]:
    _, rows = read_rows()
    (found,) = [r for r in rows if r[0] == name]
    return dict(zip(COLUMNS, found, strict=True))


def bash(script: str, *, env: dict[str, str] | None = None, cwd: Path = REPO_ROOT):
    """Run ``script`` after sourcing the library, in a clean environment."""
    return subprocess.run(
        ["bash", "-c", f'. "{LIBRARY}"\n{script}'],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
        cwd=cwd,
        env={"PATH": "/usr/bin:/bin", **(env or {})},
    )


def test_the_data_file_has_one_valid_row_per_footprint() -> None:
    header, rows = read_rows()
    assert [r[0] for r in rows] == ["tiny", "small", "standard"]
    assert problems(header, rows) == []
    assert [row(name)["layout"] for name in ("tiny", "small", "standard")] == [
        "home",
        "home",
        "split",
    ]


def test_a_row_with_a_missing_or_wrong_cell_is_reported() -> None:
    header, rows = read_rows()
    short = rows[0][:-1]
    wrong = list(rows[1])
    wrong[COLUMNS.index("engine_gpu_profile")] = "no-such-profile"
    assert problems(header, [short, wrong]) == [
        "tiny: 11 cells, every one must be set",
        "small: engine_gpu_profile 'no-such-profile' is not a file in profiles/",
    ]


def test_a_value_no_run_measured_says_so() -> None:
    """Ruling R5: no row invents a memory floor; FP-1's runs have not been made."""
    assert {row(name)["min_ram_gb"] for name in ("tiny", "small", "standard")} == {UNMEASURED}
    assert {row(name)["evidence"] for name in ("tiny", "small")} == {UNMEASURED}


def test_the_overlay_defaults_equal_the_small_row() -> None:
    text = OVERLAY.read_text(encoding="utf-8")
    small = row("small")
    for column, variable in OVERLAY_VARIABLES.items():
        defaults = set(re.findall(rf"\$\{{{variable}:-([^}}]*)\}}", text))
        assert defaults == {small[column]}, f"{variable}: {defaults} != {small[column]}"


def test_the_library_lists_reads_and_defaults_to_standard() -> None:
    done = bash(
        "footprint_names; footprint_value small io_worker_concurrency; footprint_layout ''; "
        'footprint_layout tiny; echo "[$(footprint_overlay_args standard)]"; '
        "footprint_overlay_args small"
    )
    assert done.returncode == 0, done.stderr
    assert done.stdout.splitlines() == [
        "tiny",
        "small",
        "standard",
        row("small")["io_worker_concurrency"],
        "split",
        "home",
        "[]",
        "-f deploy/compose/docker-compose.home.yml",
    ]


@pytest.mark.parametrize(
    "call",
    [
        "footprint_value huge layout",
        "footprint_value small no_such_column",
        "FOOTPRINT_FILE=/nonexistent footprint_layout small",
        "footprint_export huge",
    ],
)
def test_an_unknown_name_column_or_file_returns_2_with_a_message(call: str) -> None:
    done = bash(call)
    assert done.returncode == 2
    assert done.stderr.strip()


def test_export_sets_the_row_and_never_overrides_the_user(tmp_path: Path) -> None:
    (tmp_path / ".env").write_text(
        'export OT_HOME_IO_CONCURRENCY=3\nOPENSEARCH_JAVA_OPTS="-Xms6g"\n'
    )
    show = "footprint_export small; env | grep -E '^(OT_|OPENSEARCH_JAVA_OPTS)' | sort"
    clean = bash(show)
    user = bash(show, env={"OT_HOME_CPU_CONCURRENCY": "6"}, cwd=tmp_path)
    assert clean.returncode == 0 and user.returncode == 0, clean.stderr + user.stderr
    small = row("small")
    assert clean.stdout.splitlines() == [
        f"OPENSEARCH_JAVA_OPTS=-Xms{small['search_heap']} -Xmx{small['search_heap']}",
        "OT_FOOTPRINT=small",
        f"OT_HOME_CPU_CONCURRENCY={small['cpu_worker_concurrency']}",
        f"OT_HOME_DOCS_REPLICAS={small['docs']}",
        f"OT_HOME_FLOWER_REPLICAS={small['flower']}",
        f"OT_HOME_IO_CONCURRENCY={small['io_worker_concurrency']}",
    ]
    # The environment's value stays; the two the .env sets are left for compose to read there.
    assert user.stdout.splitlines() == [
        "OT_FOOTPRINT=small",
        "OT_HOME_CPU_CONCURRENCY=6",
        f"OT_HOME_DOCS_REPLICAS={small['docs']}",
        f"OT_HOME_FLOWER_REPLICAS={small['flower']}",
    ]


def test_export_of_standard_changes_nothing_but_the_name() -> None:
    done = bash("footprint_export standard; env | grep -E '^(OT_|OPENSEARCH_JAVA_OPTS)' | sort")
    assert done.returncode == 0, done.stderr
    assert done.stdout.splitlines() == ["OT_FOOTPRINT=standard"]


@pytest.mark.parametrize("overlay", REFUSED)
def test_the_home_layout_refuses_an_overlay_that_edits_its_merged_services(overlay: str) -> None:
    assert (REPO_ROOT / overlay).is_file()
    refused = bash(f"footprint_refuse small deploy/compose/docker-compose.prod.yml {overlay}")
    standard = bash(f"footprint_refuse standard {overlay}")
    assert refused.returncode == 2
    assert Path(overlay).name in refused.stderr
    assert standard.returncode == 0, standard.stderr


def test_the_home_layout_refuses_demo_mode_and_accepts_a_plain_chain() -> None:
    chain = "deploy/compose/docker-compose.prod.yml deploy/compose/docker-compose.lite.yml"
    demo = bash(f"footprint_refuse tiny {chain}", env={"DEMO_MODE": "true"})
    plain = bash(f"footprint_refuse tiny {chain}", env={"DEMO_MODE": "false"})
    assert demo.returncode == 2
    assert "DEMO_MODE" in demo.stderr
    assert plain.returncode == 0, plain.stderr


def test_the_library_uses_no_bash_4_feature() -> None:
    """The installed manager runs on Bash 3.2 (macOS); each of these is a syntax or runtime
    error there."""
    code = "\n".join(
        line
        for line in LIBRARY.read_text(encoding="utf-8").splitlines()
        if not line.lstrip().startswith("#")
    )
    bash4 = {
        "associative array": r"declare -A|local -A|typeset -A",
        "mapfile/readarray": r"\b(mapfile|readarray)\b",
        "case conversion": r"\$\{\w+(\^\^?|,,?)\}",
        "nameref": r"(declare|local|typeset) -n\b",
        "[[ -v ]]": r"\[\[ -v ",
        "&>>": r"&>>",
        "case fallthrough": r";;&|;&",
        "coproc": r"\bcoproc\b",
        "negative substring offset": r"\$\{\w+: +-\d",
    }
    assert [name for name, pattern in bash4.items() if re.search(pattern, code)] == []
