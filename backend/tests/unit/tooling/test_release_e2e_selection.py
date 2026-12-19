"""The release `test` stage runs the v0.6.0 browser journeys (#1282 item A), once.

The stage used to run only the 5-file smoke set, then a separate 13-file journey selection. Now
its gate runs the full e2e suite (leg 2a), which collects every journey file, so a second call ran
each journey assertion twice. These tests pin that the journeys are still run, by the full suite:
each file exists, none carries a marker every run-e2e.sh phase deselects, and the stage runs the
full suite and no second journey call.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parents[4]
E2E = REPO_ROOT / "backend" / "tests" / "e2e"
RUN_E2E = REPO_ROOT / "scripts" / "test" / "e2e" / "run-e2e.sh"
STAGE = REPO_ROOT / "scripts" / "release" / "60-test.sh"
CRITERIA = REPO_ROOT / "scripts" / "release" / "release-criteria.yaml"

JOURNEYS = {
    "test_about_dialog.py",
    "test_export_downloads.py",
    "test_media_playback.py",
    "test_nav_menus_and_autocomplete.py",
    "test_file_detail_menus.py",
    "test_gallery_selection_menus.py",
    "test_chat_rendering.py",
    "test_rtl_privacy.py",
    "test_upload_tray_and_notifications.py",
    "test_notification_missed_frames.py",
    "test_privacy_settings.py",
    "test_privacy_switch_keyboard.py",
    "test_privacy_voiceprint_hiding.py",
}


def _phase_expressions() -> list[str]:
    """The `-m` expression of each run-e2e.sh phase."""
    found = re.findall(r'"\$\{ARGS\[@\]\}" -m (?:"([^"]+)"|(\w+))', RUN_E2E.read_text())
    return [quoted or bare for quoted, bare in found]


def _selected(markers: set[str], expression: str) -> bool:
    """Evaluate a pytest `-m` expression (names joined by and/or/not) against a marker set."""

    def walk(node: ast.expr) -> bool:
        if isinstance(node, ast.BoolOp):
            values = [walk(v) for v in node.values]
            return all(values) if isinstance(node.op, ast.And) else any(values)
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
            return not walk(node.operand)
        assert isinstance(node, ast.Name), ast.dump(node)
        return node.id in markers

    return walk(ast.parse(expression, mode="eval").body)


def test_every_journey_file_exists() -> None:
    missing = sorted(f for f in JOURNEYS if not (E2E / f).is_file())
    assert not missing, f"journey files that do not exist: {missing}"


def test_the_full_suite_selects_every_journey() -> None:
    """A journey with a marker that no run-e2e.sh phase selects would silently never run."""
    phases = _phase_expressions()
    assert len(phases) == 3, phases
    for name in sorted(JOURNEYS):
        text = (E2E / name).read_text(encoding="utf-8")
        module = set(re.findall(r"pytest\.mark\.(\w+)", text.split("\ndef ", 1)[0]))
        assert any(_selected(module, e) for e in phases), (name, module)
        everywhere = set(re.findall(r"pytest\.mark\.(\w+)", text))
        never = {m for m in everywhere if not any(_selected(module | {m}, e) for e in phases)}
        assert not never, f"{name}: tests marked {never} are deselected by every phase"


def test_the_stage_runs_the_full_suite_and_no_second_journey_call() -> None:
    code = "\n".join(
        ln
        for ln in STAGE.read_text(encoding="utf-8").splitlines()
        if not ln.lstrip().startswith("#")
    )
    args = re.search(r"^GATE_ARGS=\((.*)\)$", code, re.M)
    assert args and "--e2e-only" in args.group(1).split()
    assert "--e2e-release" not in code and "run-e2e-release.sh" not in code
    assert "release-e2e-journeys" not in code
    declared = yaml.safe_load(CRITERIA.read_text(encoding="utf-8"))["stages"]["test"]["criteria"]
    assert "release-e2e-journeys" not in {c["id"] for c in declared}


def test_stage_runs_the_first_run_wizard_e2e_before_anything_dismisses_the_wizard() -> None:
    text = STAGE.read_text(encoding="utf-8")
    wizard = text.index("scripts/test/e2e/run-e2e-first-run.sh")
    assert re.search(r"record first-run-wizard-e2e (pass|fail)", text)
    assert wizard < text.index('run-dev-tests.sh --backend-only "${GATE_ARGS[@]}" || rc'), (
        "the wizard test must run before the gate"
    )
    assert wizard < text.index("fresh_stack_complete_first_run"), "complete it only afterwards"
    assert "FRESH_STACK_DEFER_FIRST_RUN=1" in text


def test_the_fresh_stack_defers_wizard_completion_on_request() -> None:
    lib = (REPO_ROOT / "scripts" / "release" / "fresh-stack-lib.sh").read_text(encoding="utf-8")
    assert re.search(
        r'FRESH_STACK_DEFER_FIRST_RUN:-0\}" == "1" \]\] \|\| (fresh_stack_step "[^"]+" )?fresh_stack_complete',
        lib,
    )


def test_the_wizard_criterion_is_declared_as_blocking() -> None:
    declared = yaml.safe_load(CRITERIA.read_text(encoding="utf-8"))["stages"]["test"]["criteria"]
    entry = next(c for c in declared if c["id"] == "first-run-wizard-e2e")
    assert entry["severity"] == "blocking"
