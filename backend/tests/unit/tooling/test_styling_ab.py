"""The styling A/B tool must be able to FAIL (plan section 6, ``styling_ab.py``).

A "pixel-identical" claim is only evidence if the tool that makes it can say no. These tests
pin the pure parts: the manifest validator, the computed-style diff, the verdict rules, the
heat-map writer and the negative-control rule. The browser half needs a stack and is
exercised by ``scripts/test/e2e/styling-ab.sh --selfcheck`` / ``--negative-control``.

The e2e helpers import each other flat (``from _visual_diff import ...``) because they run
under ``tests/e2e``'s own rootdir, so this loads them with that directory on ``sys.path``
(same approach as ``test_a11y_allowlist_format.py``).
"""

from __future__ import annotations

import argparse
import io
import sys
from collections.abc import Callable
from pathlib import Path
from types import ModuleType
from typing import Any

import numpy as np
import pytest
from PIL import Image

_E2E_DIR = Path(__file__).resolve().parents[2] / "e2e"


def _load(name: str) -> ModuleType:
    if str(_E2E_DIR) not in sys.path:
        sys.path.insert(0, str(_E2E_DIR))
    module = __import__(name)
    assert isinstance(module, ModuleType)
    return module


ab = _load("styling_ab")
screens = _load("styling_screens")


# --- manifest ---------------------------------------------------------------------------
def test_shipped_manifest_is_well_formed() -> None:
    assert screens.validate() == []


def test_manifest_covers_the_plan_screens() -> None:
    ids = {s.id for s in screens.SCREENS}
    for required in ("login", "gallery", "file-detail", "confirm-delete", "ui-kit", "ui-kit-focus"):
        assert required in ids
    assert len(ids) == len(screens.SCREENS)


def test_validator_flags_a_duplicate_id_and_a_malformed_step() -> None:
    """Must-fire: the validator is not a rubber stamp."""
    bad = (
        screens.Screen("dup", "/"),
        screens.Screen("dup", "/x", steps=("click",)),
        screens.Screen("noslash", "x"),
        screens.Screen("weird:step", "/", steps=("teleport:.x",)),
    )
    problems = "\n".join(screens.validate(bad))
    assert "duplicate screen id 'dup'" in problems
    assert "malformed step 'click'" in problems
    assert "must start with '/'" in problems
    assert "malformed step 'teleport:.x'" in problems


def test_validator_flags_a_non_positive_viewport() -> None:
    problems = screens.validate((screens.Screen("v", "/", viewport=(0, 844)),))
    assert any("viewport" in p for p in problems)


def test_navbar_gallery_block_has_a_mobile_viewport_and_seeded_list_view() -> None:
    by = screens.by_id()
    assert by["gallery-mobile-nav"].viewport == (390, 844)
    assert by["gallery-list"].storage == (("gallery-view-mode", "list"),)
    assert by["gallery"].viewport is None and by["gallery"].storage == ()


def test_all_four_variants_are_the_default() -> None:
    assert screens.VARIANTS == ("en-light", "en-dark", "ar-light", "ar-dark")


# --- computed-style diff ----------------------------------------------------------------
BEFORE = {
    "body>div:1": {"color": "rgb(0, 0, 0)", "padding-left": "8px"},
    "body>div:1>button:1": {"padding-left": "16px"},
}


def test_identical_snapshots_have_no_changes() -> None:
    """Must-stay-clean."""
    assert ab.diff_snapshots(BEFORE, {k: dict(v) for k, v in BEFORE.items()}) == []


def test_a_one_pixel_padding_change_is_found() -> None:
    after = {k: dict(v) for k, v in BEFORE.items()}
    after["body>div:1>button:1"]["padding-left"] = "17px"
    changes = ab.diff_snapshots(BEFORE, after)
    assert [(c.key, c.prop, c.before, c.after) for c in changes] == [
        ("body>div:1>button:1", "padding-left", "16px", "17px")
    ]


def test_a_vanished_or_added_element_is_a_change() -> None:
    after = {"body>div:1": dict(BEFORE["body>div:1"]), "body>p:1": {"color": "red"}}
    props = {(c.key, c.before, c.after) for c in ab.diff_snapshots(BEFORE, after)}
    assert ("body>div:1>button:1", "present", "absent") in props
    assert ("body>p:1", "absent", "present") in props


def test_aggregate_groups_by_property_and_value() -> None:
    per_screen = {
        "login__en-light": [ab.Change("a", "padding-left", "16px", "17px")],
        "gallery__en-light": [
            ab.Change("b", "padding-left", "16px", "17px"),
            ab.Change("c", "padding-left", "16px", "17px"),
        ],
    }
    (line,) = ab.aggregate_changes(per_screen)
    assert line.startswith("padding-left: 16px -> 17px  (3 elements; screens ")
    assert "gallery__en-light" in line
    assert "login__en-light" in line


# --- verdict rules ----------------------------------------------------------------------
@pytest.mark.parametrize(
    ("mode", "fraction", "computed", "control", "expected"),
    [
        ("zero", 0.0, 0, False, "PASS"),
        ("zero", ab.ZERO_PIXEL_FRACTION, 0, False, "PASS"),
        ("zero", ab.ZERO_PIXEL_FRACTION * 1.5, 0, False, "FAIL"),
        ("zero", 0.0, 1, False, "FAIL"),  # invisible to the eye, found by computed style
        ("intended", 0.2, 5, False, "CHANGED"),
        ("intended", 0.0, 0, False, "PASS"),
        ("intended", 0.0, 1, True, "FAIL"),  # a control screen is held to the zero rule
    ],
)
def test_verdict_rules(
    mode: str, fraction: float, computed: int, control: bool, expected: str
) -> None:
    assert ab.verdict(mode, fraction, computed, is_control=control) == expected


def test_error_and_skip_are_never_a_pass() -> None:
    assert ab.verdict("zero", 0.0, 0, error="boom") == "ERROR"
    assert ab.verdict("zero", 0.0, 0, skipped="gated") == "SKIP"


# --- heat map ---------------------------------------------------------------------------
def _flat(h: int, w: int, value: int = 200) -> np.ndarray:
    return np.full((h, w, 3), value, dtype=np.uint8)


def test_diff_image_is_clean_for_identical_images() -> None:
    img = _flat(10, 10)
    out = ab.make_diff_image(img, img.copy())
    assert not np.any(np.all(out == (255, 0, 255), axis=-1))


def test_diff_image_paints_only_the_differing_pixel() -> None:
    a, b = _flat(10, 10), _flat(10, 10)
    b[3, 4] = (0, 0, 0)
    out = ab.make_diff_image(a, b)
    magenta = np.all(out == (255, 0, 255), axis=-1)
    assert magenta.sum() == 1
    assert magenta[3, 4]


def test_diff_image_charges_unmatched_area_when_sizes_differ() -> None:
    out = ab.make_diff_image(_flat(10, 10), _flat(12, 10))
    assert np.all(out[10:, :] == (255, 0, 255))
    assert not np.any(np.all(out[:10, :] == (255, 0, 255), axis=-1))


# --- negative control -------------------------------------------------------------------
def _row(key: str, verdict: str, props: list[str], btn: bool = True) -> dict[str, object]:
    return {"key": key, "verdict": verdict, "changed_props": props, "has_btn": btn}


def test_negative_control_ok_when_every_btn_screen_fails_with_padding() -> None:
    rows = [
        _row("a", "FAIL", ["padding-left", "padding-right"]),
        _row("b", "FAIL", ["padding-left", "padding-right", "width"]),
        _row("c", "PASS", [], btn=False),
    ]
    ok, line = ab.negative_control_verdict(rows)
    assert ok, line
    assert line.startswith("NEGATIVE CONTROL OK")


def test_negative_control_broken_when_a_btn_screen_passes() -> None:
    """Must-fire: a tool that cannot fail is not evidence."""
    rows = [_row("a", "FAIL", ["padding-left", "padding-right"]), _row("b", "PASS", [])]
    ok, line = ab.negative_control_verdict(rows)
    assert not ok
    assert "b" in line


def test_negative_control_broken_when_padding_is_not_listed() -> None:
    ok, _ = ab.negative_control_verdict([_row("a", "FAIL", ["color"])])
    assert not ok


def test_negative_control_broken_with_no_btn_anywhere() -> None:
    ok, _ = ab.negative_control_verdict([_row("a", "PASS", [], btn=False)])
    assert not ok


# --- selection and steps ----------------------------------------------------------------
def test_select_screens_globs_and_rejects_unknown() -> None:
    chosen = ab.select_screens("settings-profile,login*")
    assert {s.id for s in chosen} >= {"settings-profile", "login"}
    with pytest.raises(SystemExit):
        ab.select_screens("no-such-screen")


def test_split_step_keeps_colons_inside_selectors() -> None:
    assert ab.split_step("click:a:hover") == ("click", "a:hover")
    assert ab.split_step("settings:profile") == ("settings", "profile")


# --- patch step -------------------------------------------------------------------------


class _FakeRoute:
    def __init__(self, method: str, body: object) -> None:
        self.request = type("R", (), {"method": method})()
        self._body = body
        self.fulfilled: object = None
        self.continued = False

    def fetch(self) -> object:
        return type("Resp", (), {"json": lambda _self: self._body})()

    def fulfill(self, response: object, json: object) -> None:
        self.fulfilled = json

    def continue_(self) -> None:
        self.continued = True


class _FakePage:
    def __init__(self) -> None:
        self.routes: list[tuple[Any, Any]] = []

    def route(self, pattern: object, handler: object) -> None:
        self.routes.append((pattern, handler))


def test_patch_step_merges_into_object_and_list_answers_and_skips_non_get() -> None:
    page = _FakePage()
    ab.run_step(page, 'patch:/api/files/[a-z]+$|{"my_permission": "editor"}')
    pattern: Any
    handler: Any
    pattern, handler = page.routes[0]
    assert pattern.search("/api/files/abc")
    assert not pattern.search("/api/files/abc/x")
    obj = _FakeRoute("GET", {"a": 1})
    handler(obj)
    assert obj.fulfilled == {"a": 1, "my_permission": "editor"}
    lst = _FakeRoute("GET", [{"a": 1}, 5])
    handler(lst)
    assert lst.fulfilled == [{"a": 1, "my_permission": "editor"}, 5]
    post = _FakeRoute("POST", {"a": 1})
    handler(post)
    assert post.continued and post.fulfilled is None


def test_patch_and_reload_are_valid_manifest_steps() -> None:
    assert screens.validate() == []
    assert {"patch", "reload"} <= screens.STEP_KINDS


def test_addclass_step_splits_selector_from_class_and_evaluates_on_the_first_match() -> None:
    calls: list[tuple[str, str, str]] = []

    class _Loc:
        def __init__(self, sel: str) -> None:
            self.sel = sel
            self.first = self

        def evaluate(self, js: str, arg: str) -> None:
            calls.append((self.sel, js, arg))

    page = type("P", (), {"locator": lambda _s, sel: _Loc(sel)})()
    ab.run_step(page, "addclass:.a .b|active-segment")
    assert calls[0][0] == ".a .b"
    assert calls[0][2] == "active-segment"
    assert "classList.add" in calls[0][1]


# --- upload-state screens ---------------------------------------------------------------
def test_sample_wav_is_a_fixed_decodable_file() -> None:
    import io
    import wave

    first = ab.sample_wav()
    assert first == ab.sample_wav()
    with wave.open(io.BytesIO(first)) as w:
        assert (w.getnchannels(), w.getframerate(), w.getnframes()) == (1, 8000, 800)


def test_upload_screens_are_in_the_manifest_and_well_formed() -> None:
    by_id = screens.by_id()
    for sid in ("upload-tags", "upload-record", "upload-failed", "upload-active"):
        assert sid in by_id
        assert screens.validate((by_id[sid],)) == []


def test_only_screens_that_hold_a_request_skip_network_idle() -> None:
    # A held request keeps `networkidle` from firing, so exactly those screens opt out.
    held = {s.id for s in screens.SCREENS if any(st.endswith("|0") for st in s.steps)}
    skipping = {s.id for s in screens.SCREENS if not s.network_idle}
    assert held == skipping == {"upload-active"}


def test_screens_that_queue_an_upload_run_in_their_own_context() -> None:
    # The upload queue persists in the browser profile; a shared context restores it (and the
    # tray badge) into whichever screen is photographed next.
    queues = {s.id for s in screens.SCREENS if "click:.nav-submit" in s.steps}
    assert (
        queues
        == {s.id for s in screens.SCREENS if s.isolated}
        == {"upload-failed", "upload-active"}
    )


def test_new_step_kinds_are_rejected_when_malformed() -> None:
    bad = (screens.Screen("x", "/", steps=("pause", "route:")),)
    problems = "\n".join(screens.validate(bad))
    assert "malformed step 'pause'" in problems
    assert "malformed step 'route:'" in problems


def test_mock_route_zero_holds_the_request_and_other_status_answers_it() -> None:
    registered: list[Callable[[Any], Any]] = []

    class FakePage:
        def route(self, glob: str, handler: Callable[[Any], Any]) -> None:
            registered.append(handler)

    class FakeRoute:
        fulfilled: dict[str, object] | None = None

        def fulfill(self, **kw: object) -> None:
            self.fulfilled = kw

    ab._mock_route(FakePage(), "**/x", 0)
    ab._mock_route(FakePage(), "**/x", 500)
    held, failing = registered
    route = FakeRoute()
    assert held(route) is None and route.fulfilled is None
    failing(route)
    assert route.fulfilled is not None and route.fulfilled["status"] == 500


# --- fixture step (whole JSON answers for states the stack has no rows for) ---------------
def test_fixture_step_answers_get_with_the_file_and_passes_other_methods_through() -> None:
    page = _FakePage()
    ab.run_step(page, r"fixture:/api/speaker-profiles/profiles(\?.*)?$|speaker_profiles.json")
    pattern: Any
    handler: Any
    pattern, handler = page.routes[0]
    assert pattern.search("/api/speaker-profiles/profiles?collection_uuid=x")
    assert not pattern.search("/api/speaker-profiles/profiles/abc/avatar")

    class Route:
        def __init__(self, method: str) -> None:
            self.request = type("R", (), {"method": method})()
            self.fulfilled: dict[str, object] | None = None
            self.continued = False

        def fulfill(self, **kw: object) -> None:
            self.fulfilled = kw

        def continue_(self) -> None:
            self.continued = True

    get = Route("GET")
    handler(get)
    assert get.fulfilled == {"json": screens.load_fixture("speaker_profiles.json")}
    post = Route("POST")
    handler(post)
    assert post.continued and post.fulfilled is None


def test_validator_flags_every_malformed_fixture_argument(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "ok.json").write_text("{}")
    (tmp_path / "broken.json").write_text("{not json")
    monkeypatch.setattr(screens, "FIXTURE_DIR", tmp_path)
    cases = {
        "fixture:ok.json": "needs <url regex>|<file>",
        "fixture:/api/x|": "needs <url regex>|<file>",
        "fixture:/api/(x|ok.json": "does not compile",
        "fixture:/api/x|../ok.json": "bare .json file name",
        "fixture:/api/x|ok.txt": "bare .json file name",
        "fixture:/api/x|missing.json": "no fixture file",
        "fixture:/api/x|broken.json": "not valid JSON",
    }
    for step, why in cases.items():
        problems = screens.validate((screens.Screen("f", "/", steps=(step,)),))
        assert len(problems) == 1 and why in problems[0], (step, problems)
    assert screens.validate((screens.Screen("f", "/", steps=("fixture:/api/x$|ok.json",)),)) == []


_APP_DIR = Path(__file__).resolve().parents[3] / "app"


def _serializer_keys(rel: str, func: str, marker: str) -> set[str]:
    """String keys of the dict literal inside ``func`` (in ``app/<rel>``) that has ``marker``."""
    import ast

    tree = ast.parse((_APP_DIR / rel).read_text(encoding="utf-8"))
    fn = next(n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == func)
    for node in ast.walk(fn):
        if isinstance(node, ast.Dict):
            keys = {k.value for k in node.keys if isinstance(k, ast.Constant)}
            if marker in keys:
                return {str(k) for k in keys}
    raise AssertionError(f"no dict with {marker!r} in {rel}:{func}")


def test_speaker_fixtures_have_exactly_the_keys_their_serializers_send() -> None:
    """A fixture that drifts from the real answer would photograph a page no user sees."""
    q = "services/clustering/queries.py"
    page = screens.load_fixture("speaker_clusters_page.json")
    detail = screens.load_fixture("speaker_cluster_detail.json")
    inbox = screens.load_fixture("speaker_inbox_page.json")
    profiles = screens.load_fixture("speaker_profiles.json")
    assert isinstance(page, dict) and isinstance(detail, dict)
    assert isinstance(inbox, dict) and isinstance(profiles, list)
    gender = _serializer_keys(
        "services/clustering/gender.py", "compute_gender_composition", "has_gender_conflict"
    )
    expected: list[tuple[set[str], list[dict[str, Any]]]] = [
        (_serializer_keys(q, "list_clusters", "labeled_count"), [page]),
        (_serializer_keys(q, "list_clusters", "promoted_to_profile_avatar_url"), page["items"]),
        (_serializer_keys(q, "get_cluster_detail", "members"), [detail]),
        (_serializer_keys(q, "get_cluster_detail", "has_audio_clip"), detail["members"]),
        (gender, [c["gender_composition"] for c in [*page["items"], detail]]),
        (
            _serializer_keys(
                "services/clustering/verification.py", "get_unverified_speakers", "next_cursor"
            ),
            [inbox],
        ),
        (
            _serializer_keys(
                "services/clustering/verification.py",
                "get_unverified_speakers",
                "suggestion_source",
            ),
            inbox["items"],
        ),
        (
            _serializer_keys(
                "api/endpoints/speakers/speaker_profiles.py", "_profile_list_entry", "is_shared"
            ),
            profiles,
        ),
    ]
    for keys, rows in expected:
        assert rows
        for row in rows:
            assert set(row) == keys


def test_speaker_state_screens_reach_their_states_through_fixtures() -> None:
    by = screens.by_id()
    for sid, waits_for in (
        ("speakers-clusters-expanded", "wait:.cluster-card .card-actions"),
        ("speakers-clusters-unassign-hover", "wait:.cluster-card .card-actions"),
        ("speakers-profiles-shared", "wait:.shared-badge"),
        ("speakers-inbox-confidence", "wait:.inbox-item .confidence"),
    ):
        steps = by[sid].steps
        assert any(s.startswith("fixture:") for s in steps), sid
        # The page fetched on load, before the route existed: the reload is what uses it.
        assert steps.index("reload:page") > max(
            i for i, s in enumerate(steps) if s.startswith("fixture:")
        )
        assert waits_for in steps


# --- the photographed state must still be there after the photograph ---------------------
def test_last_wait_is_the_final_wait_step_or_none() -> None:
    assert ab.last_wait(("wait:.a", "click:.b", "wait:.c > .d", "hover:.e")) == ".c > .d"
    assert ab.last_wait(("click:.b",)) is None


def test_a_state_gone_after_the_capture_is_an_error_not_a_pass() -> None:
    present = {".menu": 1}

    class Page:
        def locator(self, sel: str) -> Any:
            return type("L", (), {"count": lambda _s: present.get(sel, 0)})()

    ab.check_state_survived_capture(Page(), ("click:.x", "wait:.menu"))
    ab.check_state_survived_capture(Page(), ("click:.x",))
    present.clear()
    with pytest.raises(ab.StepError, match="full_page=False"):
        ab.check_state_survived_capture(Page(), ("click:.x", "wait:.menu"))


def test_the_speaker_menu_screen_is_a_viewport_capture() -> None:
    screen = screens.by_id()["file-detail-speaker-dropdown"]
    assert ab.last_wait(screen.steps) == ".speaker-dropdown-portal .dropdown-menu"
    assert screen.full_page is False


def test_settings_screens_open_the_modal_only_after_the_gallery_has_loaded() -> None:
    settings = [s for s in screens.SCREENS if s.id.startswith("settings-")]
    assert len(settings) > 30
    assert {s.ready for s in settings} == {screens.GALLERY_READY}
    assert '[data-testid="gallery-files-loaded"]' in screens.GALLERY_READY


def test_retry_reason_names_the_pixel_share_and_what_moved() -> None:
    assert ab.retry_reason(0.0005, []) == "pixel 0.0500%, 0 computed"
    line = ab.retry_reason(
        0.0, [ab.Change("body:1>div:2>span:3", "color", "rgb(0, 0, 0)", "rgb(1, 1, 1)")]
    )
    assert line == "pixel 0.0000%, 1 computed (color on span:3)"


def test_retry_reason_names_the_root_of_a_renumbered_subtree_not_its_leaves() -> None:
    # An earlier sibling div appearing shifts the modal from div:3 to div:4: every element in
    # it changes key. The old leaf-only reason said "aside:1", which read as "the aside vanished".
    def gone(key: str) -> Any:
        return ab.Change(key, "<element>", "present", "absent")

    def new(key: str) -> Any:
        return ab.Change(key, "<element>", "absent", "present")

    changes = [
        gone("body:1>div:3"),
        gone("body:1>div:3>aside:1"),
        gone("body:1>div:3>aside:1>button:1"),
        new("body:1>div:4"),
        new("body:1>div:4>aside:1"),
    ]
    assert ab.subtree_roots(changes) == ["body:1>div:3", "body:1>div:4"]
    line = ab.retry_reason(0.0164, changes)
    assert "aside:1" not in line
    assert "subtree body:1>div:3 (before only)" in line
    assert "subtree body:1>div:4 (after only)" in line


def test_retry_reason_names_the_requests_the_browser_saw_fail() -> None:
    line = ab.retry_reason(
        0.0139,
        [ab.Change("body:1>div:2>a:1", "color", "x", "y")],
        ("GET /api/speakers net::ERR_NETWORK_CHANGED",),
    )
    assert line.endswith("; requests failed: GET /api/speakers net::ERR_NETWORK_CHANGED")
    assert "requests failed" not in ab.retry_reason(0.0, [], ())


def test_url_path_drops_host_and_query() -> None:
    assert ab._url_path("http://localhost:5391/api/speakers?for_filter=true") == "/api/speakers"


def test_settings_profile_masks_the_active_sessions_table() -> None:
    # Each capture logs in, so the table differs between any two captures of one server.
    assert ".sessions-table" in screens.by_id()["settings-profile"].masks


def test_both_sides_log_in_before_either_side_captures(monkeypatch: pytest.MonkeyPatch) -> None:
    # A lazily created context logged side B in between the two captures, so B's Active
    # Sessions list was one row longer than A's on the first screen of every variant.
    events: list[str] = []

    class Side:
        def __init__(self, name: str) -> None:
            self.name = name

        def context(self, variant: str, authed: bool, fresh: bool = False) -> None:
            events.append(f"login {self.name}")

    def fake_capture(side: Any, screen: Any, variant: str, file_uuid: Any) -> dict[str, Any]:
        events.append(f"capture {side.name}")
        png = io.BytesIO()
        Image.new("RGB", (2, 2)).save(png, format="PNG")
        return {"png": png.getvalue(), "snapshot": {}, "has_btn": False, "failed": ()}

    monkeypatch.setattr(ab, "capture", fake_capture)
    args = argparse.Namespace(mode="zero", negative_control=False, out="unused")
    screen = screens.by_id()["settings-profile"]
    ab.measure(Side("a"), Side("b"), screen, "en-light", None, args, set())
    assert events[:2] == ["login a", "login b"]
    assert events.index("login b") < events.index("capture a")


def test_ai_suggestions_fixture_has_exactly_the_keys_the_response_model_sends() -> None:
    """The fixture copies `TopicSuggestionResponse` (+ `uuid` from UUIDBaseSchema)."""
    import ast

    tree = ast.parse((_APP_DIR / "schemas/topic.py").read_text(encoding="utf-8"))
    cls = next(
        n
        for n in ast.walk(tree)
        if isinstance(n, ast.ClassDef) and n.name == "TopicSuggestionResponse"
    )
    fields = {
        n.target.id
        for n in cls.body
        if isinstance(n, ast.AnnAssign) and isinstance(n.target, ast.Name)
    }
    fixture = screens.load_fixture("file_suggestions_confidence.json")
    assert isinstance(fixture, dict)
    assert set(fixture) == fields | {"uuid"}
    for kind in ("suggested_tags", "suggested_collections"):
        assert {row["name"] for row in fixture[kind]}
        assert {"high", "medium", "low"} == {
            "high" if r["confidence"] >= 0.7 else "medium" if r["confidence"] >= 0.5 else "low"
            for r in fixture[kind]
        } or kind == "suggested_collections"
    assert screens.validate() == []
    steps = screens.by_id()["file-detail-ai-chips"].steps
    assert steps.index("reload:page") > max(
        i for i, st in enumerate(steps) if st.startswith("fixture:")
    )
