"""The compliance docs state the presets and the consent texts as the code has them (#1132).

``presets.md`` lists every value of the three presets; ``templates/consent-wording.md`` lists the
version of each consent text the app serves. A value or version edited in the code but not on the
page (or the other way round) fails here, and the self-tests below prove each comparison can fail.
"""

from __future__ import annotations

import re
from pathlib import Path

from app.core import privacy_defaults as d
from app.legal.registry import parse_front_matter
from app.services.privacy import presets

COMPLIANCE = Path(__file__).resolve().parents[3] / "docs-site" / "docs" / "compliance"
TEMPLATES_DIR = Path(__file__).resolve().parents[2] / "app" / "privacy_templates"

PRESET_COLUMNS = {1: presets.SELF_HOSTED_DEFAULT, 2: presets.US_BIOMETRIC, 3: presets.EU_STRICT}
_TOKEN = re.compile(r"`([^`]+)`")


def _table(text: str, header_prefix: str) -> list[list[str]]:
    rows: list[list[str]] = []
    inside = False
    for line in text.splitlines():
        if line.startswith(header_prefix):
            inside = True
            continue
        if not inside:
            continue
        if not line.startswith("|"):
            break
        if set(line.replace("|", "").strip()) <= {"-", " "}:
            continue
        rows.append([cell.strip().strip("`") for cell in line.strip().strip("|").split("|")])
    return rows


def preset_problems(text: str) -> list[str]:
    """Differences between the preset table on the page and ``presets.PRESETS``."""
    rows = _table(text, "| Setting key |")
    if not rows:
        return ["no preset table found"]
    on_page = {row[0]: row for row in rows}
    problems: list[str] = []
    for column, name in PRESET_COLUMNS.items():
        wanted = presets.PRESETS[name]
        for key in sorted(set(wanted) - set(on_page)):
            problems.append(f"{name}: {key} missing from page")
        for key in sorted(set(on_page) - set(wanted)):
            problems.append(f"{name}: {key} on page but not in the preset")
        for key, value in wanted.items():
            if key in on_page and on_page[key][column] != str(value):
                problems.append(
                    f"{name}: {key} is {value!r} in code, {on_page[key][column]!r} on page"
                )
    return problems


def consent_problems(text: str, templates_dir: Path) -> list[str]:
    """Differences between the consent-wording table and the template files' front matter."""
    rows = _table(text, "| Notice key |")
    if not rows:
        return ["no consent table found"]
    on_page = {row[0]: row[1] for row in rows}
    shipped: dict[str, str] = {}
    for path in sorted(templates_dir.glob("*.md")):
        front = parse_front_matter(path.read_text(encoding="utf-8"))
        shipped[front["notice"]] = front["version"]
    problems = [
        f"{key}: version {shipped[key]} in file, {on_page.get(key)} on page"
        for key in sorted(shipped)
        if on_page.get(key) != shipped[key]
    ]
    problems += [
        f"{key} on page but no template file" for key in sorted(set(on_page) - set(shipped))
    ]
    return problems


def test_preset_values_on_the_page_equal_the_code() -> None:
    assert preset_problems((COMPLIANCE / "presets.md").read_text(encoding="utf-8")) == []


def test_consent_versions_on_the_page_equal_the_template_files() -> None:
    text = (COMPLIANCE / "templates" / "consent-wording.md").read_text(encoding="utf-8")
    assert consent_problems(text, TEMPLATES_DIR) == []


def test_the_shipped_notice_keys_are_the_ones_the_settings_accept() -> None:
    keys = {
        parse_front_matter(p.read_text(encoding="utf-8"))["notice"]
        for p in TEMPLATES_DIR.glob("*.md")
    }
    assert keys == set(d.PRIVACY_NOTICE_KEYS)


def test_a_changed_preset_value_fires() -> None:
    text = (COMPLIANCE / "presets.md").read_text(encoding="utf-8")
    broken = text.replace(
        "| `privacy.dsr_response_days` | `30` | `45` | `30` |",
        "| `privacy.dsr_response_days` | `30` | `45` | `31` |",
    )
    assert broken != text
    assert preset_problems(broken) == [
        "eu_strict: privacy.dsr_response_days is 30 in code, '31' on page"
    ]


def test_a_dropped_preset_row_fires() -> None:
    text = (COMPLIANCE / "presets.md").read_text(encoding="utf-8")
    kept = [
        ln for ln in text.splitlines() if not ln.startswith("| `privacy.export_retention_hours`")
    ]
    assert len(kept) == len(text.splitlines()) - 1
    assert "us_biometric: privacy.export_retention_hours missing from page" in preset_problems(
        "\n".join(kept)
    )


def test_a_changed_consent_version_fires() -> None:
    text = (COMPLIANCE / "templates" / "consent-wording.md").read_text(encoding="utf-8")
    broken = text.replace("| `us-biometric-release` | 1 |", "| `us-biometric-release` | 2 |")
    assert broken != text
    assert consent_problems(broken, TEMPLATES_DIR) == [
        "us-biometric-release: version 1 in file, 2 on page"
    ]


def test_a_bumped_template_file_fires(tmp_path: Path) -> None:
    for path in TEMPLATES_DIR.glob("*.md"):
        body = path.read_text(encoding="utf-8")
        if path.name == "eu-art9-explicit-consent.md":
            body = body.replace("version: 1", "version: 2", 1)
        (tmp_path / path.name).write_text(body, encoding="utf-8")
    text = (COMPLIANCE / "templates" / "consent-wording.md").read_text(encoding="utf-8")
    assert consent_problems(text, tmp_path) == [
        "eu-art9-explicit-consent: version 2 in file, 1 on page"
    ]
