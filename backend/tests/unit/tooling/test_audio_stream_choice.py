"""No Python module of the app starts ffmpeg or ffprobe (#1263, DR-4).

Every audio decode, render and track choice runs in the engine's sandboxed media child, which
decodes a track by the index it is sent (``ot-engine-audio`` tests ``ffmpeg_decode.rs`` and
``ffmpeg_rendition.rs``). A Python path that built its own ffmpeg arguments is how speakers were once
matched on a different track than the one transcribed (ffmpeg with no ``-map`` picks the stream
with the most channels), so the structural guard below keeps that path from coming back.
"""

import ast
import pathlib

APP = pathlib.Path(__file__).resolve().parents[3] / "app"


# --- structural guard: no Python code starts ffmpeg ---------------------------------------


def ffmpeg_launchers(source: str) -> list[int]:
    """Line numbers of an ffmpeg/ffprobe argument list or ``shutil.which`` lookup. Pure."""
    found = []
    for node in ast.walk(ast.parse(source)):
        if (
            isinstance(node, ast.List)
            and node.elts
            and isinstance(node.elts[0], ast.Constant)
            and node.elts[0].value in ("ffmpeg", "ffprobe")
        ):
            found.append(node.lineno)
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "which"
            and node.args
            and isinstance(node.args[0], ast.Constant)
            and node.args[0].value in ("ffmpeg", "ffprobe")
        ):
            found.append(node.lineno)
    return found


def test_guard_must_fire_on_an_ffmpeg_argument_list_and_a_path_lookup():
    src = 'def f(p):\n    x = shutil.which("ffprobe")\n    return ["ffmpeg", "-i", p, "-"]\n'
    assert ffmpeg_launchers(src) == [2, 3]


def test_guard_must_stay_clean_on_code_that_only_names_the_tool():
    assert ffmpeg_launchers('stage = "ffmpeg"\nlog("ffmpeg failed")\n') == []


def test_no_python_module_of_the_app_starts_ffmpeg():
    """The engine's sandboxed child is the only place ffmpeg runs (DR-4)."""
    launching = {
        str(path.relative_to(APP)): lines
        for path in APP.rglob("*.py")
        if (lines := ffmpeg_launchers(path.read_text(encoding="utf-8")))
    }
    assert launching == {}
