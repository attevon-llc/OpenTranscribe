"""``apply-move-map.py --rows`` rewrites every form in which a file names a moved file.

One case per form. Each case is a tiny tree: the moves, the file that holds the reference
(``holder``), its text before and its text after. The table reads top to bottom as the list of
forms the tool promises; ``test_apply_move_map.py`` holds the tool's modes and its safety rules.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.unit.tooling._move_map_tree import after_move

#: A flat backend module moves into a domain package (what BE-6 does).
MODULE = {"backend/app/services/foo.py": "backend/app/services/llm/foo.py"}
#: A script moves one folder down (what ROOT-3 does).
SCRIPT = {"scripts/foo.sh": "scripts/dev/foo.sh"}
#: A frontend module moves into a folder (what FE-2 does).
AXIOS = {"frontend/src/lib/axios.ts": "frontend/src/lib/api/axios.ts"}

PYTHON_FORMS = [
    pytest.param(
        "from app.services.foo import X\n",
        "from app.services.llm.foo import X\n",
        id="absolute import",
    ),
    pytest.param(
        "from app.services import foo\n",
        "from app.services.llm import foo\n",
        id="parent form: the moved module is the imported name",
    ),
    pytest.param(
        "def lazy():\n    from app.services import bar, foo\n    return bar, foo\n",
        "def lazy():\n    from app.services import bar\n    from app.services.llm import foo\n    return bar, foo\n",
        id="parent form beside another name: split in place, still inside the function",
    ),
    pytest.param(
        "import app.services.foo as f\n",
        "import app.services.llm.foo as f\n",
        id="import a.b as c keeps its alias",
    ),
    pytest.param(
        "import app.services.foo\nx = app.services.foo.X\n",
        "import app.services.llm.foo\nx = app.services.llm.foo.X\n",
        id="import a.b and its uses",
    ),
    pytest.param(
        'with patch("app.services.foo.X"):\n    pass\n',
        'with patch("app.services.llm.foo.X"):\n    pass\n',
        id="patch string",
    ),
    pytest.param(
        'monkeypatch.setattr("app.services.foo.X", 1)\n',
        'monkeypatch.setattr("app.services.llm.foo.X", 1)\n',
        id="setattr string",
    ),
    pytest.param(
        'caplog.set_level("INFO", logger="app.services.foo")\n',
        'caplog.set_level("INFO", logger="app.services.llm.foo")\n',
        id="caplog logger name",
    ),
    pytest.param(
        'celery = Celery(include=["app.services.foo", "app.services.bar"])\n',
        'celery = Celery(include=["app.services.llm.foo", "app.services.bar"])\n',
        id="include= list",
    ),
    pytest.param(
        'TARGET = ROOT / "backend" / "app" / "services" / "foo.py"\n',
        'TARGET = ROOT / "backend" / "app" / "services" / "llm" / "foo.py"\n',
        id="path joined from parts with /",
    ),
    pytest.param(
        'TARGET = os.path.join(BACKEND, "app", "services", "foo.py")\n',
        'TARGET = os.path.join(BACKEND, "app", "services", "llm", "foo.py")\n',
        id="path joined from parts with os.path.join, from backend/",
    ),
    pytest.param(
        "# see backend/app/services/foo.py and app/services/foo.py\n",
        "# see backend/app/services/llm/foo.py and app/services/llm/foo.py\n",
        id="file path in a comment, from the root and from backend/",
    ),
]


@pytest.mark.parametrize(("before", "after"), PYTHON_FORMS)
def test_a_python_reference_to_a_moved_module_is_rewritten(
    tmp_path: Path, before: str, after: str
) -> None:
    holder = "backend/tests/unit/test_holder.py"
    assert after_move(tmp_path, MODULE, {holder: before}, holder) == after


def test_a_relative_import_of_the_moved_module_from_a_file_that_stays(tmp_path: Path) -> None:
    holder = "backend/app/services/bar.py"
    before = "from .foo import X\nfrom . import foo\nfrom .baz import Y\n"
    after = "from .llm.foo import X\nfrom .llm import foo\nfrom .baz import Y\n"
    assert after_move(tmp_path, MODULE, {holder: before}, holder) == after


def test_the_moved_files_own_relative_imports_change_depth(tmp_path: Path) -> None:
    holder = "backend/app/services/foo.py"
    before = "from .bar import Y\nfrom ..core import Z\nfrom . import bar\n"
    after = "from ..bar import Y\nfrom ...core import Z\nfrom .. import bar\n"
    assert after_move(tmp_path, MODULE, {holder: before}, holder) == after


def test_two_modules_that_move_together_keep_their_relative_import(tmp_path: Path) -> None:
    moves = MODULE | {"backend/app/services/bar.py": "backend/app/services/llm/bar.py"}
    holder = "backend/app/services/foo.py"
    assert (
        after_move(tmp_path, moves, {holder: "from .bar import Y\n"}, holder)
        == "from .bar import Y\n"
    )


TEXT_FORMS = [
    pytest.param(
        MODULE,
        "scripts/guards/baselines/file_size.txt",
        "backend/app/services/bar.py\t310\nbackend/app/services/foo.py\t420\n",
        "backend/app/services/bar.py\t310\nbackend/app/services/llm/foo.py\t420\n",
        id="baseline path key",
    ),
    pytest.param(
        MODULE,
        "backend/pyproject.toml",
        '[[tool.importlinter.contracts]]\nforbidden_modules = ["app.services.foo"]\n',
        '[[tool.importlinter.contracts]]\nforbidden_modules = ["app.services.llm.foo"]\n',
        id="import-linter contract entry",
    ),
    pytest.param(
        MODULE,
        "scripts/run.sh",
        "python -m app.services.foo --once\n",
        "python -m app.services.llm.foo --once\n",
        id="python -m command",
    ),
    pytest.param(
        SCRIPT,
        "opentr.sh",
        'source "$ROOT/scripts/foo.sh"\n./scripts/foo.sh --help\nbash "${ROOT}/scripts/foo.sh"\n',
        'source "$ROOT/scripts/dev/foo.sh"\n./scripts/dev/foo.sh --help\nbash "${ROOT}/scripts/dev/foo.sh"\n',
        id="shell: after a variable, after ./ and after ${VAR}",
    ),
    pytest.param(
        SCRIPT,
        ".pre-commit-config.yaml",
        "  entry: scripts/foo.sh\n  files: ^scripts/foo\\.sh$\n",
        "  entry: scripts/dev/foo.sh\n  files: ^scripts/dev/foo\\.sh$\n",
        id="yaml entry, and the same path written as a regular expression",
    ),
    pytest.param(
        SCRIPT,
        "docs/guide/run.md",
        "Run `scripts/foo.sh`, see [the script](../../scripts/foo.sh).\n",
        "Run `scripts/dev/foo.sh`, see [the script](../../scripts/dev/foo.sh).\n",
        id="markdown: a path from the root and a link from the page's own folder",
    ),
    pytest.param(
        SCRIPT,
        "README.md",
        "backend/scripts/foo.sh and scripts/foo.sh.bak are other files.\n",
        "backend/scripts/foo.sh and scripts/foo.sh.bak are other files.\n",
        id="NOT rewritten: the same tail under another folder, and a longer file name",
    ),
    pytest.param(
        {"backend/app/state.py": "backend/app/core/state.py"},
        "backend/app/main.py",
        "from app.state import registry\napp.state.ready = True\n",
        "from app.core.state import registry\napp.state.ready = True\n",
        id="a two-part module: the import is rewritten, app.state on an object is NOT",
    ),
]


@pytest.mark.parametrize(("moves", "holder", "before", "after"), TEXT_FORMS)
def test_a_reference_in_any_tracked_file_is_rewritten(
    tmp_path: Path, moves: dict[str, str], holder: str, before: str, after: str
) -> None:
    assert after_move(tmp_path, moves, {holder: before}, holder) == after


FRONTEND_FORMS = [
    pytest.param(
        "frontend/src/routes/page.ts",
        "import api from '$lib/axios';\n",
        "import api from '$lib/api/axios';\n",
        id="alias import",
    ),
    pytest.param(
        "frontend/src/lib/stores/files.ts",
        "import api from '../axios';\n",
        "import api from '$lib/api/axios';\n",
        id="relative import (../axios): rewritten with the alias, ../ is refused by eslint",
    ),
    pytest.param(
        "frontend/src/lib/stores/files.test.ts",
        "vi.mock('../axios', () => ({}));\n",
        "vi.mock('$lib/api/axios', () => ({}));\n",
        id="vi.mock string",
    ),
    pytest.param(
        "frontend/src/lib/stores/files.ts",
        "const api = await import('../axios');\n",
        "const api = await import('$lib/api/axios');\n",
        id="dynamic import()",
    ),
    pytest.param(
        "frontend/src/lib/axios.convention.test.ts",
        "const source = readFileSync(resolve('src/lib/axios.ts'), 'utf8');\n",
        "const source = readFileSync(resolve('src/lib/api/axios.ts'), 'utf8');\n",
        id="readFileSync path from frontend/",
    ),
    pytest.param(
        "frontend/src/lib/axios.convention.test.ts",
        "const ALLOWED = ['lib/axios.ts'];\n",
        "const ALLOWED = ['lib/api/axios.ts'];\n",
        id="path string relative to src/",
    ),
    pytest.param(
        "frontend/src/lib/axios.ts",
        "import { base } from './config';\nimport type { T } from '../types';\n",
        "import { base } from '$lib/config';\nimport type { T } from '../../types';\n",
        id="the moved file's own relative imports are re-anchored",
    ),
]


@pytest.mark.parametrize(("holder", "before", "after"), FRONTEND_FORMS)
def test_a_frontend_reference_to_a_moved_module_is_rewritten(
    tmp_path: Path, holder: str, before: str, after: str
) -> None:
    others = {"frontend/src/lib/config.ts": "", "frontend/src/types.ts": ""}
    assert after_move(tmp_path, AXIOS, others | {holder: before}, holder) == after


WORKING_FOLDER_FORMS = [
    pytest.param(
        {"docker-compose.pki.yml": "deploy/compose/docker-compose.pki.yml"},
        "docker-compose.pki.yml",
        "services:\n  nginx:\n    volumes:\n      - ./nginx/certs:/certs:ro\n",
        id="a compose overlay: Compose resolves its paths from the first -f file",
    ),
    pytest.param(
        {"scripts/foo.sh": "scripts/dev/foo.sh"},
        "scripts/foo.sh",
        "./opentr.sh status\n",
        id="a shell script: ./ is the working folder",
    ),
]


@pytest.mark.parametrize(("moves", "holder", "text"), WORKING_FOLDER_FORMS)
def test_a_moving_file_whose_paths_are_read_from_the_working_folder_keeps_them(
    tmp_path: Path, moves: dict[str, str], holder: str, text: str
) -> None:
    others = {"nginx/certs/ca.pem": "", "opentr.sh": ""}
    assert after_move(tmp_path, moves, others | {holder: text}, holder) == text
