"""Tests of scripts/guards/check_docs_pages.py on throwaway docs trees."""

from __future__ import annotations

from pathlib import Path

import pytest
from _guard_harness import load_guard

guard = load_guard("check_docs_pages.py")

CONFIG = "const movedPages: Array<[string, string]> = [\n  ['old/page', 'guide/page'],\n];\n"
SIDEBARS = """
const sidebars = {
  s: [
    {
      type: 'category',
      label: 'Using the app',
      items: ['guide/page', 'guide/shot'],
    },
    {
      type: 'category',
      label: 'Developers',
      items: ['dev/long'],
    },
  ],
};
"""


def _tree(tmp_path: Path, routes: list[str]) -> Path:
    root = tmp_path
    (root / "docs-site" / "docs" / "guide").mkdir(parents=True)
    (root / "docs-site" / "docs" / "dev").mkdir()
    (root / "scripts" / "guards" / "baselines").mkdir(parents=True)
    (root / "scripts" / "guards" / "contracts").mkdir()
    (root / "docs-site" / "docusaurus.config.ts").write_text(CONFIG)
    (root / "docs-site" / "sidebars.ts").write_text(SIDEBARS)
    docs = root / "docs-site" / "docs"
    (docs / "guide" / "page.md").write_text("# Page\n\n![x](/img/a.png)\n")
    (docs / "guide" / "shot.md").write_text("# Shot\n\n![x](/img/b.png)\n")
    (docs / "dev" / "long.md").write_text("# Long\n" + "line\n" * 150)
    (root / "scripts" / "guards" / "contracts" / "docs_routes.txt").write_text(
        "# snapshot\n" + "".join(f"{r}\n" for r in routes)
    )
    (root / "scripts" / "guards" / "baselines" / "docs_pages.txt").write_text("")
    return root


def _run(root: Path, *extra: str) -> int:
    return int(guard.main(["--root", str(root), *extra]))


def test_clean_tree_passes(tmp_path: Path) -> None:
    root = _tree(tmp_path, ["guide/page", "guide/shot", "dev/long", "old/page"])
    assert _run(root) == 0


def test_missing_route_fails(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    root = _tree(tmp_path, ["guide/page", "guide/gone"])
    assert _run(root) == 1
    assert "route::guide/gone" in capsys.readouterr().err


def test_redirect_answers_a_route(tmp_path: Path) -> None:
    assert _run(_tree(tmp_path, ["old/page"])) == 0


def test_redirect_to_missing_page_fails(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    root = _tree(tmp_path, [])
    (root / "docs-site" / "docs" / "guide" / "page.md").unlink()
    assert _run(root) == 1
    assert "redirect::old/page" in capsys.readouterr().err


def test_long_page_fails(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    root = _tree(tmp_path, [])
    (root / "docs-site" / "docs" / "dev" / "long.md").write_text("x\n" * 201)
    assert _run(root) == 1
    assert "long::dev/long" in capsys.readouterr().err


def test_page_of_200_lines_passes(tmp_path: Path) -> None:
    root = _tree(tmp_path, [])
    (root / "docs-site" / "docs" / "dev" / "long.md").write_text("x\n" * 200)
    assert _run(root) == 0


def test_generated_and_partial_pages_are_exempt(tmp_path: Path) -> None:
    root = _tree(tmp_path, [])
    docs = root / "docs-site" / "docs"
    (docs / "dev" / "long.md").write_text("{/* GENERATED, do not edit */}\n" + "x\n" * 300)
    (docs / "dev" / "_part.md").write_text("x\n" * 300)
    assert _run(root) == 0


def test_screen_page_without_image_fails(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _tree(tmp_path, [])
    (root / "docs-site" / "docs" / "guide" / "shot.md").write_text("# Shot\n\nNo picture.\n")
    assert _run(root) == 1
    assert "image::guide/shot" in capsys.readouterr().err


def test_image_in_a_code_fence_does_not_count(tmp_path: Path) -> None:
    root = _tree(tmp_path, [])
    (root / "docs-site" / "docs" / "guide" / "shot.md").write_text(
        "# Shot\n\n```md\n![x](/img/b.png)\n```\n"
    )
    assert _run(root) == 1


def test_non_screen_section_needs_no_image(tmp_path: Path) -> None:
    assert _run(_tree(tmp_path, [])) == 0  # dev/long has no image and sits under Developers


def test_baseline_covers_then_tighten_repairs(tmp_path: Path) -> None:
    root = _tree(tmp_path, [])
    long_page = root / "docs-site" / "docs" / "dev" / "long.md"
    long_page.write_text("x\n" * 250)
    baseline = root / "scripts" / "guards" / "baselines" / "docs_pages.txt"
    baseline.write_text("long::dev/long\t250\tAUD-4 shortens this page to the budget\n")
    assert _run(root) == 0
    long_page.write_text("x\n" * 220)
    assert _run(root) == 1  # below the baseline: lower it
    assert _run(root, "--tighten") == 0
    assert baseline.read_text() == "long::dev/long\t220\tAUD-4 shortens this page to the budget\n"
    long_page.write_text("x\n" * 10)
    assert _run(root) == 1  # stale entry


def test_remaining_shot_marker_is_a_finding(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _tree(tmp_path, [])
    (root / "docs-site" / "docs" / "guide" / "shot.md").write_text(
        "# Shot\n\n![x](/img/b.png)\n\n{/*shot: sharing-groups*/}\n"
    )
    assert _run(root) == 1
    assert "marker::guide/shot::sharing-groups" in capsys.readouterr().err
    assert _run(root, "--empty") == 1


def test_shot_marker_in_a_code_fence_is_not_a_finding(tmp_path: Path) -> None:
    root = _tree(tmp_path, [])
    (root / "docs-site" / "docs" / "guide" / "shot.md").write_text(
        "# Shot\n\n![x](/img/b.png)\n\n```md\n{/*shot: sharing-groups*/}\n```\n"
    )
    assert _run(root) == 0


def test_page_in_no_sidebar_and_linked_from_nowhere_is_an_orphan(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _tree(tmp_path, [])
    (root / "docs-site" / "docs" / "dev" / "lost.md").write_text("# Lost\n")
    assert _run(root) == 1
    assert "orphan::dev/lost" in capsys.readouterr().err


@pytest.mark.parametrize("link", ["[x](lost.md)", "[x](../dev/lost.md#top)", "[x](/docs/dev/lost)"])
def test_a_page_linked_from_another_page_is_not_an_orphan(tmp_path: Path, link: str) -> None:
    root = _tree(tmp_path, [])
    docs = root / "docs-site" / "docs"
    (docs / "dev" / "lost.md").write_text("# Lost\n")
    (docs / "dev" / "long.md").write_text(f"# Long\n\nSee {link}\n")
    assert _run(root) == 0
