"""Forms ``apply-move-map.py`` got wrong after the first moves (hardening brief b1b, MVFIX2).

A parenthesized import that ruff formats over several lines keeps its shape and a second run
changes nothing; a slash path that leaves off ``.py`` before an attribute is rewritten; a link
pinned to a commit names the file as it was in that commit and is never rewritten; a path
written right after a ``\\t`` or ``\\n`` escape is still a path, and so is a pattern that
escapes its hyphens. A folder or a sibling that moves with the file is still reached the
same way from it, and the hash-pinned kernel sources are left as written.
"""

from __future__ import annotations

from pathlib import Path

from tests.unit.tooling._move_map_tree import ITEM
from tests.unit.tooling._move_map_tree import Tree
from tests.unit.tooling._move_map_tree import after_move

SERVICE = {"backend/app/services/backup_service.py": "backend/app/services/ops/backup_service.py"}


def test_a_multi_line_import_keeps_its_shape_and_a_second_run_changes_nothing(
    tmp_path: Path,
) -> None:
    holder = "backend/app/main.py"
    before = (
        "from app.services.backup_service import (\n"
        "    first,\n"
        "    second,\n"
        ")\n"
        "from app.services import (\n"
        "    backup_service,\n"
        ")\n"
    )
    after = (
        "from app.services.ops.backup_service import (\n"
        "    first,\n"
        "    second,\n"
        ")\n"
        "from app.services.ops import (\n"
        "    backup_service,\n"
        ")\n"
    )
    tree = Tree(tmp_path)
    tree.write(dict.fromkeys(SERVICE, "") | {holder: before})
    tree.ledger(SERVICE)

    tree.run("--rows", ITEM)
    assert tree.read(holder) == after
    tree.git("add", "--all")
    tree.run("--rows", ITEM)
    assert tree.read(holder) == after, "a second run re-rendered the import"


def test_a_slash_path_without_py_before_an_attribute_is_rewritten(tmp_path: Path) -> None:
    holder = "docs/notes.md"
    before = (
        "Dumps run in `backend/app/services/backup_service.run_pg_dump`.\n"
        "See backend/app/services/backup_service for the rest.\n"
        "Not backend/app/services/backup_service_v2.run, another file.\n"
    )
    after = (
        "Dumps run in `backend/app/services/ops/backup_service.run_pg_dump`.\n"
        "See backend/app/services/ops/backup_service for the rest.\n"
        "Not backend/app/services/backup_service_v2.run, another file.\n"
    )

    assert after_move(tmp_path, SERVICE, {holder: before}, holder) == after


def test_a_link_pinned_to_a_commit_is_never_rewritten(tmp_path: Path) -> None:
    holder = "docs-site/static/architecture/x.html"
    sha = "d2586b493458490684744045a24ebeed9277349d"
    path = "backend/app/services/backup_service.py"
    pinned = (
        f'"href":"https://github.com/o/r/blob/{sha}/{path}#L4"\n'
        f"https://github.com/o/r/tree/{sha}/{path}\n"
        f"https://raw.githubusercontent.com/o/r/{sha}/{path}\n"
        f"blob/{sha}/{path}\n"
        + f'"href":"https://github.com/o/r/blob/{sha}/{path}"'.replace("/", "\\/")
        + "\n"
    )

    assert after_move(tmp_path, SERVICE, {holder: pinned}, holder) == pinned


def test_a_path_right_after_a_tab_or_newline_escape_is_rewritten(tmp_path: Path) -> None:
    moves = {"scripts/docker-build-push.sh": "scripts/build/docker-build-push.sh"}
    holder = "scripts/release/80-publish.sh"
    before = (
        "printf 'no legs\\t./scripts/docker-build-push.sh list-platforms'\n"
        'echo -e "first\\nscripts/docker-build-push.sh"\n'
        "printf 'x\\textscripts/docker-build-push.sh'\n"
    )
    after = (
        "printf 'no legs\\t./scripts/build/docker-build-push.sh list-platforms'\n"
        'echo -e "first\\nscripts/build/docker-build-push.sh"\n'
        "printf 'x\\textscripts/docker-build-push.sh'\n"
    )

    assert after_move(tmp_path, moves, {holder: before}, holder) == after


def test_a_pattern_that_escapes_its_hyphens_is_rewritten(tmp_path: Path) -> None:
    moves = {"scripts/docker-build-push.sh": "scripts/build/docker-build-push.sh"}
    holder = ".pre-commit-config.yaml"
    before = "exclude: ^(opentr\\.sh|scripts/docker\\-build\\-push\\.sh|scripts/x\\.sh)$\n"
    after = "exclude: ^(opentr\\.sh|scripts/build/docker\\-build\\-push\\.sh|scripts/x\\.sh)$\n"

    assert after_move(tmp_path, moves, {holder: before}, holder) == after


OWN_DIR = 'SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"\n'


def test_a_folder_that_moves_with_the_script_is_still_reached_from_its_folder(
    tmp_path: Path,
) -> None:
    moves = {
        "scripts/perf/review/explain.sh": "scripts/bench/perf/review/explain.sh",
        "scripts/perf/review/queries/a.sql": "scripts/bench/perf/review/queries/a.sql",
    }
    holder = "scripts/perf/review/explain.sh"
    before = OWN_DIR + 'for query in "${SCRIPT_DIR}/queries/"*.sql; do :; done\n'

    assert after_move(tmp_path, moves, {holder: before}, holder) == before


def test_a_parents_line_whose_target_moved_with_the_file_keeps_its_depth(tmp_path: Path) -> None:
    moves = {
        "scripts/bench_parallel/cli.py": "scripts/bench/bench_parallel/cli.py",
        "scripts/bench_common.py": "scripts/bench/bench_common.py",
    }
    holder = "scripts/bench_parallel/cli.py"
    before = (
        "from pathlib import Path\n"
        'COMMON = Path(__file__).resolve().parents[1] / "bench_common.py"\n'
        'NOTES = Path(__file__).resolve().parents[1] / "notes" / "x.md"\n'
        "ROOT = Path(__file__).resolve().parents[2]\n"
    )
    after = (
        "from pathlib import Path\n"
        'COMMON = Path(__file__).resolve().parents[1] / "bench_common.py"\n'
        'NOTES = Path(__file__).resolve().parents[2] / "notes" / "x.md"\n'
        "ROOT = Path(__file__).resolve().parents[3]\n"
    )
    files = {holder: before, "scripts/notes/x.md": ""}

    assert after_move(tmp_path, moves, files, holder) == after


def test_hash_pinned_kernel_sources_are_never_rewritten(tmp_path: Path) -> None:
    moves = {"scripts/kernel-builder.sh": "scripts/engine/kernel-builder.sh"}
    holder = "engine/kernels/ot-nn-kernels/Cargo.toml"
    before = '# built by scripts/kernel-builder.sh\n[package]\nname = "ot-nn-kernels"\n'

    assert after_move(tmp_path, moves, {holder: before}, holder) == before
