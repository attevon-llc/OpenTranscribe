"""Frontend forms ``apply-move-map.py`` got wrong in FE-2's first pass.

- A module specifier it had to rewrite came out as ``../x``, which this repo's eslint rule
  ``no-restricted-imports`` rejects: under an alias root it is now written with the alias, and
  the alias table is read from ``frontend/kit.config.js``.
- A test that reads source files from its own folder (``resolve(__dirname, ...)``) was left
  pointing at the old place.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.unit.tooling._move_map_tree import after_move

KIT_CONFIG = {
    "frontend/kit.config.js": (
        "export default {\n  alias: {\n    $lib: './src/lib',\n"
        "    $components: './src/components',\n    $testMocks: './src/test-mocks',\n  },\n};\n"
    )
}
NAVBAR = {"frontend/src/components/Navbar.svelte": "frontend/src/components/navbar/Navbar.svelte"}

ALIAS_FORMS = [
    pytest.param(
        NAVBAR,
        "frontend/src/components/settings/Panel.svelte",
        "<script lang=\"ts\">\n  import Navbar from '../Navbar.svelte';\n</script>\n",
        "<script lang=\"ts\">\n  import Navbar from '$components/navbar/Navbar.svelte';\n</script>\n",
        id="a rewritten ../ import under an alias root is written with the alias",
    ),
    pytest.param(
        NAVBAR,
        "frontend/src/components/Navbar.svelte",
        "import Icon from './Icon.svelte';\nimport { api } from '$lib/axios';\n"
        "const url = new URL('./Icon.svelte', import.meta.url);\n",
        "import Icon from '$components/Icon.svelte';\nimport { api } from '$lib/axios';\n"
        "const url = new URL('../Icon.svelte', import.meta.url);\n",
        id="the moved file's own imports; a URL is a path, not a module specifier",
    ),
    pytest.param(
        {"frontend/src/test-mocks/api.ts": "frontend/src/test-mocks/http/api.ts"},
        "frontend/src/components/Navbar.test.ts",
        "vi.mock('../test-mocks/api', () => ({}));\nimport { x } from '$testMocks/api';\n",
        "vi.mock('$testMocks/http/api', () => ({}));\nimport { x } from '$testMocks/http/api';\n",
        id="an alias the config adds ($testMocks), and an alias import stays an alias",
    ),
    pytest.param(
        {"frontend/src/components/a/One.svelte": "frontend/src/components/a/b/One.svelte"},
        "frontend/src/components/a/b/Two.svelte",
        "import One from '../One.svelte';\n",
        "import One from './One.svelte';\n",
        id="a neighbour after the move stays ./",
    ),
]


@pytest.mark.parametrize(("moves", "holder", "before", "after"), ALIAS_FORMS)
def test_a_rewritten_module_specifier_uses_the_alias_of_its_root(
    tmp_path: Path, moves: dict[str, str], holder: str, before: str, after: str
) -> None:
    others = {"frontend/src/components/Icon.svelte": "", "frontend/src/lib/axios.ts": ""}
    assert after_move(tmp_path, moves, KIT_CONFIG | others | {holder: before}, holder) == after


OWN_FOLDER_FORMS = [
    pytest.param(
        {
            "frontend/src/components/UploadTray.test.ts": "frontend/src/components/upload/UploadTray.test.ts"
        },
        "frontend/src/components/UploadTray.test.ts",
        "const bar = fs.readFileSync(path.resolve(__dirname, 'ui/ProgressBar.svelte'), 'utf8');\n"
        "const css = fs.readFileSync(path.resolve(__dirname, '../styles/theme.css'), 'utf8');\n"
        "const root = join(__dirname, '..');\n"
        "const made = join(__dirname, 'dist', 'out.js');\n",
        "const bar = fs.readFileSync(path.resolve(__dirname, '../ui/ProgressBar.svelte'), 'utf8');\n"
        "const css = fs.readFileSync(path.resolve(__dirname, '../../styles/theme.css'), 'utf8');\n"
        "const root = join(__dirname, '..', '..');\n"
        "const made = join(__dirname, 'dist', 'out.js');\n",
        id="a moving test keeps reading the same files; a path that is not in the tree is left",
    ),
    pytest.param(
        {
            "frontend/src/components/NotificationsPanel.svelte": "frontend/src/components/navbar/NotificationsPanel.svelte"
        },
        "frontend/src/components/notifications/reducedMotion.test.ts",
        "const dir = __dirname;\nconst files = [join(dir, '..', 'NotificationsPanel.svelte')];\n",
        "const dir = __dirname;\n"
        "const files = [join(dir, '..', 'navbar', 'NotificationsPanel.svelte')];\n",
        id="a test that stays, through a name that holds __dirname, to a file that moved",
    ),
    pytest.param(
        {"frontend/src/styles/range-slider.css": "frontend/src/styles/controls/range-slider.css"},
        "frontend/src/components/ui/rangeSliderStructure.test.ts",
        "const SRC = resolve(__dirname, '..', '..');\n"
        "const css = readFileSync(join(SRC, 'styles', 'range-slider.css'), 'utf8');\n",
        "const SRC = resolve(__dirname, '..', '..');\n"
        "const css = readFileSync(join(SRC, 'styles', 'controls', 'range-slider.css'), 'utf8');\n",
        id="through a name that holds a folder reached from __dirname",
    ),
]


@pytest.mark.parametrize(("moves", "holder", "before", "after"), OWN_FOLDER_FORMS)
def test_a_path_joined_to_dirname_follows_the_move(
    tmp_path: Path, moves: dict[str, str], holder: str, before: str, after: str
) -> None:
    others = {
        "frontend/src/components/ui/ProgressBar.svelte": "",
        "frontend/src/styles/theme.css": "",
    }
    assert after_move(tmp_path, moves, others | {holder: before}, holder) == after
