#!/usr/bin/env python3
"""Generate a commercial-license SBOM report for backend, frontend, and base OS images.

Reads pre-generated tool output (trivy image license scans, npm license-checker JSON)
and classifies every package against a permissive-only commercial license policy.

Inputs (paths are fixed, produced by the accompanying shell steps in
security/reports/license-compliance/README.md):
    /tmp/trivy-backend.json           trivy image --scanners license (backend prod image)
    /tmp/trivy-frontend.json          trivy image --scanners license (frontend prod image)
    /tmp/license-checker-frontend-prod.json   npm license-checker --json (prod deps only)
    /tmp/license-checker-frontend-all.json    npm license-checker --json (prod+dev deps)

Outputs, under security/reports/license-compliance/:
    backend-python-licenses.csv/.md
    backend-os-packages.csv/.md
    frontend-npm-licenses.csv/.md
    frontend-os-packages.csv/.md
    SBOM-SUMMARY.md   combined attorney-facing summary with flagged items up top
"""

import csv
import importlib.util
import json
import tempfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
OUT_DIR = REPO_ROOT / 'security/reports' / 'license-compliance'
# The scanned image tag is the release in VERSION; hardcoding it left the report naming v0.5.1.
IMAGE_TAG = (REPO_ROOT / 'VERSION').read_text().strip()

# Inputs produced by the scan commands in security/reports/license-compliance/README.md.
_SCAN_DIR = Path(tempfile.gettempdir())
TRIVY_BACKEND = _SCAN_DIR / 'trivy-backend.json'
TRIVY_FRONTEND = _SCAN_DIR / 'trivy-frontend.json'
PIP_LICENSES = _SCAN_DIR / 'pip-licenses-all.json'
LICENSE_CHECKER_PROD = _SCAN_DIR / 'license-checker-frontend-prod.json'
LICENSE_CHECKER_ALL = _SCAN_DIR / 'license-checker-frontend-all.json'

# The classification policy lives in scripts/lib/license_policy.py (loaded by path: scripts/ is not a package).
_spec = importlib.util.spec_from_file_location(
    'license_policy', Path(__file__).resolve().parents[1] / 'lib' / 'license_policy.py'
)
assert _spec is not None and _spec.loader is not None
_policy = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_policy)
CATEGORY_LABEL = _policy.CATEGORY_LABEL
classify_license_string = _policy.classify_license_string

# Packages that are pip-scan noise, not real shipped dependencies (test
# fixtures bundled inside another package's own test suite, or the project's
# own root package appearing in npm/pip tool output).
IGNORE_PACKAGES = {'my-test-package', 'opentranscribe-frontend', 'opentranscribe-backend'}


def write_csv(rows: list[dict], path: Path, fields: list[str]) -> None:
    """Write rows to a CSV file with the given columns, creating parent directories."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('w', newline='') as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        w.writerows(rows)


def write_md_table(rows: list[dict], path: Path, fields: list[str], title: str) -> None:
    """Write rows as a titled Markdown table, escaping pipes."""
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = [f'# {title}', '']
    lines.append('| ' + ' | '.join(fields) + ' |')
    lines.append('|' + '|'.join(['---'] * len(fields)) + '|')
    lines.extend(
        '| ' + ' | '.join(str(r.get(f, '')).replace('|', '\\|') for f in fields) + ' |'
        for r in rows
    )
    path.write_text('\n'.join(lines) + '\n')


# --- Backend: Python packages (from trivy image scan of the shipped image) --
def load_backend_python() -> list[dict]:
    """Read backend Python package licences from the Trivy report."""
    data = json.loads(TRIVY_BACKEND.read_text())
    rows_by_pkg: dict[str, set[str]] = {}
    for r in data.get('Results', []):
        if r.get('Class') == 'license' and r.get('Target') == 'Python':
            for lic in r.get('Licenses', []):
                name = lic.get('PkgName', '')
                rows_by_pkg.setdefault(name, set()).add(lic.get('Name', ''))

    # Cross-reference authors/homepage from local pip-licenses run where available.
    authors: dict[str, dict] = {}
    pl_path = PIP_LICENSES
    if pl_path.exists():
        for entry in json.loads(pl_path.read_text()):
            authors[entry['Name'].lower()] = entry

    out = []
    for pkg, licenses in sorted(rows_by_pkg.items()):
        if pkg.lower() in IGNORE_PACKAGES:
            continue
        lic_str = ' OR '.join(sorted(licenses)) if len(licenses) > 1 else next(iter(licenses), '')
        cat, reason = classify_license_string(lic_str)
        meta = authors.get(pkg.lower(), {})
        out.append(
            {
                'Package': pkg,
                'Author': meta.get('Author', ''),
                'License': lic_str or 'UNKNOWN',
                'Status': CATEGORY_LABEL[cat],
                'Reason': reason,
                'URL': meta.get('URL', ''),
            }
        )
    return out


# --- OS packages (Debian for backend image, Alpine for frontend image) ------
def load_os_packages(trivy_json_path: Path) -> list[dict]:
    """Read OS package licences from a Trivy JSON report."""
    data = json.loads(Path(trivy_json_path).read_text())
    rows_by_pkg: dict[str, set[str]] = {}
    for r in data.get('Results', []):
        if r.get('Class') == 'license' and r.get('Target') == 'OS Packages':
            for lic in r.get('Licenses', []):
                name = lic.get('PkgName', '')
                rows_by_pkg.setdefault(name, set()).add(lic.get('Name', ''))

    out = []
    for pkg, licenses in sorted(rows_by_pkg.items()):
        if pkg.lower() in IGNORE_PACKAGES:
            continue
        lic_str = ' AND '.join(sorted(licenses)) if len(licenses) > 1 else next(iter(licenses), '')
        cat, reason = classify_license_string(lic_str)
        out.append(
            {
                'Package': pkg,
                'License': lic_str or 'UNKNOWN',
                'Status': CATEGORY_LABEL[cat],
                'Reason': reason,
            }
        )
    return out


# --- Frontend: npm packages (from license-checker) ---------------------------
def load_npm(license_checker_json_path: Path) -> list[dict]:
    """Read npm package licences from a ``license-checker`` JSON report."""
    data = json.loads(Path(license_checker_json_path).read_text())
    out = []
    for key, meta in sorted(data.items()):
        # key looks like "package-name@1.2.3"
        name, _, version = key.rpartition('@')
        if not name:
            name, version = key, ''
        if name.lower() in IGNORE_PACKAGES:
            continue
        lic_field = meta.get('licenses', '')
        lic_str = ' AND '.join(lic_field) if isinstance(lic_field, list) else str(lic_field)
        cat, reason = classify_license_string(lic_str)
        out.append(
            {
                'Package': name,
                'Version': version,
                'License': lic_str or 'UNKNOWN',
                'Status': CATEGORY_LABEL[cat],
                'Reason': reason,
                'Repository': meta.get('repository', ''),
                'Publisher': meta.get('publisher', ''),
            }
        )
    return out


STATUS_COLUMNS = ['OK', 'REVIEW', 'PROPRIETARY-REVIEW', 'BLOCKER', 'UNKNOWN']


def summarize(rows: list[dict]) -> dict:
    """Count rows per licence status."""
    counts = dict.fromkeys(STATUS_COLUMNS, 0)
    for r in rows:
        counts[r['Status']] = counts.get(r['Status'], 0) + 1
    return counts


def _write_reports(
    backend_py: list[dict],
    backend_os: list[dict],
    frontend_os: list[dict],
    frontend_npm_prod: list[dict],
    frontend_npm_all: list[dict],
) -> None:
    """Write the per-area CSV and Markdown tables."""
    write_csv(
        backend_py,
        OUT_DIR / 'backend-python-licenses.csv',
        ['Package', 'Author', 'License', 'Status', 'Reason', 'URL'],
    )
    write_md_table(
        backend_py,
        OUT_DIR / 'backend-python-licenses.md',
        ['Package', 'Author', 'License', 'Status'],
        'Backend — Python package licenses (production image, davidamacey/opentranscribe-backend)',
    )

    write_csv(
        backend_os, OUT_DIR / 'backend-os-packages.csv', ['Package', 'License', 'Status', 'Reason']
    )
    write_md_table(
        backend_os,
        OUT_DIR / 'backend-os-packages.md',
        ['Package', 'License', 'Status'],
        'Backend — Debian 13 (trixie) OS package licenses (base image layer)',
    )

    write_csv(
        frontend_npm_prod,
        OUT_DIR / 'frontend-npm-licenses.csv',
        ['Package', 'Version', 'License', 'Status', 'Reason', 'Repository', 'Publisher'],
    )
    write_md_table(
        frontend_npm_prod,
        OUT_DIR / 'frontend-npm-licenses.md',
        ['Package', 'Version', 'License', 'Status'],
        'Frontend — npm production dependency licenses (bundled into the shipped SPA)',
    )

    write_csv(
        frontend_npm_all,
        OUT_DIR / 'frontend-npm-licenses-including-devtools.csv',
        ['Package', 'Version', 'License', 'Status', 'Reason', 'Repository', 'Publisher'],
    )

    write_csv(
        frontend_os,
        OUT_DIR / 'frontend-os-packages.csv',
        ['Package', 'License', 'Status', 'Reason'],
    )
    write_md_table(
        frontend_os,
        OUT_DIR / 'frontend-os-packages.md',
        ['Package', 'License', 'Status'],
        'Frontend — Alpine OS package licenses (nginx:1.31.10-alpine3.24 base image)',
    )


def _with_status(datasets: dict[str, list[dict]], *statuses: str) -> list[dict]:
    """Every row of every dataset whose status is one of ``statuses``, tagged with its area."""
    return [
        {'Area': label, **r}
        for label, rows in datasets.items()
        for r in rows
        if r['Status'] in statuses
    ]


def _intro_lines() -> list[str]:
    return [
        '# Software Bill of Materials — Commercial License Review',
        '',
        f'Generated: {__import__("datetime").date.today().isoformat()}',
        'Scope: OpenTranscribe backend (Python), frontend (npm/SvelteKit), and the Debian/Alpine',
        'base OS packages baked into the production Docker images actually published to Docker Hub',
        f'(`davidamacey/opentranscribe-backend:{IMAGE_TAG}`, `davidamacey/opentranscribe-frontend:{IMAGE_TAG}`).',
        '',
        '**Policy applied** (standard permissive-only, confirmed 2026-09-24):',
        '- **OK** — permissive license (MIT, Apache-2.0, BSD, ISC, etc.), no restriction on closed-source commercial use.',
        '- **REVIEW** — weak copyleft (LGPL, MPL, CDDL, EPL) — generally fine when used as an unmodified,',
        '  dynamically-linked/external dependency, but has distribution obligations attorneys should confirm',
        '  for the specific way each package is used (static linking, source modification, bundling).',
        '- **PROPRIETARY-REVIEW** — a vendor EULA, not open source (e.g. NVIDIA CUDA runtime libraries,',
        '  Microsoft Azure Speech SDK). These are routinely redistributed inside commercial products under',
        "  the vendor's own redistribution terms — NVIDIA's CUDA EULA, for example, explicitly permits",
        "  redistributing the listed runtime libraries with an application — but each vendor's terms need a",
        "  one-time confirmation, and the redistribution terms are the vendor's EULA, not an OSI license.",
        '- **BLOCKER** — strong copyleft (GPL/AGPL) or a source-available/no-commercial license (SSPL,',
        '  Business Source License, Commons Clause) — not viable for closed-source commercial distribution',
        '  without a separate license from the author, or requires open-sourcing derivative work.',
        '- **UNKNOWN** — no machine-readable license metadata found; needs manual lookup before ship.',
        '',
        '⚠️ **Important distinction for the OS-package tables below**: the large BLOCKER counts there are',
        'GPL-licensed Linux system utilities (bash, coreutils, dpkg, tar, gzip, etc.) that come with every',
        'Debian/Alpine base image and are invoked as separate OS-level programs — they are not linked into,',
        'compiled with, or modified as part of the application source. This is the same base every major',
        'commercial SaaS product running in a Linux container relies on. It is legally distinct from a GPL',
        "**library directly imported into the application's own source code**, which is the higher-risk",
        'pattern and is called out separately per language ecosystem below (see `mutagen` in the Python table).',
        'Attorneys should confirm this distinction applies as expected, not treat every GPL row as blocking.',
        '',
        '**One named exception worth flagging specifically**: FFmpeg (GPL-3.0-or-later as built) is not',
        'incidental base-image cruft: the backend builds it from the unmodified upstream release',
        '(`backend/docker/ffmpeg.sh`, into `/opt/ffmpeg`, linking libx264 under GPL-2.0-or-later), so it is not a',
        'Debian package and does not appear in the OS-package table below. The app runs the `ffmpeg`/`ffprobe`',
        "binaries as subprocesses (the engine's sandboxed child, `engine/crates/ot-engine-audio/src/ffmpeg`), and",
        'faster-whisper decodes audio IN-PROCESS through PyAV,',
        "which links FFmpeg's shared libraries. GPL-3.0 section 13 permits combining it with AGPL-3.0; the licence",
        'texts and a source record ship in `/opt/ffmpeg/share/doc/ffmpeg`. Attorneys should confirm this one,',
        'since it is functionally load-bearing, not incidental.',
        '',
        '## Summary by area',
        '',
        '| Area | OK | REVIEW | PROPRIETARY-REVIEW | BLOCKER | UNKNOWN | Total |',
        '|---|---|---|---|---|---|---|',
    ]


def _area_row(label: str, rows: list[dict]) -> str:
    c = summarize(rows)
    return (
        f'| {label} | {c["OK"]} | {c["REVIEW"]} | {c["PROPRIETARY-REVIEW"]} | {c["BLOCKER"]} '
        f'| {c["UNKNOWN"]} | {len(rows)} |'
    )


def _app_blocker_lines(datasets: dict[str, list[dict]]) -> list[str]:
    lines = [
        '',
        '## Application-level dependencies flagged BLOCKER (GPL/AGPL library imported directly into app code)',
        '',
        'These are the highest-priority items — unlike the OS-package GPL utilities above, these are',
        'libraries the application code directly imports/links against.',
        '',
    ]
    app_blockers = [
        {'Area': label, **r}
        for label, rows in datasets.items()
        for r in rows
        if r['Status'] == 'BLOCKER' and 'OS package' not in label
    ]
    if not app_blockers:
        lines.append('None found.')
    else:
        lines.append('| Area | Package | License | Reason |')
        lines.append('|---|---|---|---|')
        lines.extend(
            f'| {r["Area"]} | {r["Package"]} | {r["License"]} | {r.get("Reason", "")} |'
            for r in app_blockers
        )
        lines.append('')
        lines.append(
            '`mutagen` provenance: not a direct dependency — pulled in transitively as the '
            '`mutagen (metadata)` extra of `yt-dlp[default]` (`backend/requirements.txt:238`), used '
            'for reading audio tag metadata during video/audio ingestion. Confirm whether `yt-dlp` '
            'can be installed with that extra disabled, or whether GPL-2.0-or-later is acceptable '
            'for this specific usage (metadata *reading*, not modification/redistribution of `mutagen` itself).'
        )
    return lines


def _proprietary_lines(proprietary: list[dict]) -> list[str]:
    lines = ['', '## Vendor EULA dependencies (PROPRIETARY-REVIEW)', '']
    if not proprietary:
        lines.append('None found.')
    else:
        lines.append('| Area | Package | License |')
        lines.append('|---|---|---|')
        lines.extend(f'| {r["Area"]} | {r["Package"]} | {r["License"]} |' for r in proprietary)
    return lines


def _flagged_lines(flagged: list[dict]) -> list[str]:
    lines = [
        '',
        '## Full flagged list, including OS-layer GPL utilities (BLOCKER + UNKNOWN)',
        '',
    ]
    if not flagged:
        lines.append('None found.')
    else:
        lines.append('| Area | Package | License | Status | Reason |')
        lines.append('|---|---|---|---|---|')
        lines.extend(
            f'| {r["Area"]} | {r["Package"]} | {r["License"]} | {r["Status"]} | {r.get("Reason", "")} |'
            for r in flagged
        )
    return lines


def _review_lines(datasets: dict[str, list[dict]]) -> list[str]:
    lines = [
        '',
        '## REVIEW items (weak copyleft — confirm usage pattern)',
        '',
        '| Area | Package | License |',
        '|---|---|---|',
    ]
    lines.extend(
        f'| {label} | {r["Package"]} | {r["License"]} |'
        for label, rows in datasets.items()
        for r in rows
        if r['Status'] == 'REVIEW'
    )
    return lines


def _footer_lines() -> list[str]:
    return [
        '',
        '## Full detail',
        '',
        'Per-package CSV/Markdown files in this directory:',
        '- `backend-python-licenses.csv` / `.md`',
        '- `backend-os-packages.csv` / `.md`',
        '- `frontend-npm-licenses.csv` / `.md` (production dependencies — what actually ships in the built SPA)',
        '- `frontend-npm-licenses-including-devtools.csv` (build-time tooling only, not shipped; included for completeness)',
        '- `frontend-os-packages.csv` / `.md`',
        '',
        '## Regenerating this report',
        '',
        'See `security/reports/license-compliance/README.md` for the exact commands. This report reflects a point-in-time',
        'scan of the images tagged above — re-run it whenever dependencies change or before each release.',
    ]


def main() -> None:
    """Build the combined SBOM licence report files."""
    backend_py = load_backend_python()
    backend_os = load_os_packages(TRIVY_BACKEND)
    frontend_os = load_os_packages(TRIVY_FRONTEND)
    frontend_npm_prod = load_npm(LICENSE_CHECKER_PROD)
    frontend_npm_all = load_npm(LICENSE_CHECKER_ALL)

    _write_reports(backend_py, backend_os, frontend_os, frontend_npm_prod, frontend_npm_all)

    datasets = {
        'Backend Python packages (production image)': backend_py,
        'Backend OS packages (Debian, base image)': backend_os,
        'Frontend npm packages (production, bundled into SPA)': frontend_npm_prod,
        'Frontend OS packages (Alpine, base image)': frontend_os,
    }

    flagged = _with_status(datasets, 'BLOCKER', 'UNKNOWN')
    proprietary = _with_status(datasets, 'PROPRIETARY-REVIEW')

    summary_lines = [
        *_intro_lines(),
        *(_area_row(label, rows) for label, rows in datasets.items()),
        *_app_blocker_lines(datasets),
        *_proprietary_lines(proprietary),
        *_flagged_lines(flagged),
        *_review_lines(datasets),
        *_footer_lines(),
    ]

    (OUT_DIR / 'SBOM-SUMMARY.md').write_text('\n'.join(summary_lines) + '\n')

    print(f'Wrote report to {OUT_DIR}')
    for label, rows in datasets.items():
        c = summarize(rows)
        print(
            f'  {label}: OK={c["OK"]} REVIEW={c["REVIEW"]} BLOCKER={c["BLOCKER"]} UNKNOWN={c["UNKNOWN"]}'
        )
    print(f'  Flagged for attorney review: {len(flagged)}')


if __name__ == '__main__':
    main()
