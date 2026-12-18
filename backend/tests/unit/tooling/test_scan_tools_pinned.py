"""The scanners are pinned by version and checksum, never fetched as "latest" (DEP-6).

``scripts/lib/scan-tools.pin`` names one release per tool and the SHA-256 that its installer
checks. These tests read the pin, drive the real installer against a stub ``curl`` serving a
file with the wrong bytes, and scan the scan scripts for a floating reference.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[4]
LIB = ROOT / "scripts" / "lib"
PIN = LIB / "scan-tools.pin"
SCRIPTS = [
    ROOT / "scripts" / "security" / "security-scan.sh",
    *sorted(LIB.glob("scan-*.sh")),
]
TOOLS = ("trivy", "grype", "syft", "hadolint")


def _pin() -> dict[str, str]:
    lines = [ln for ln in PIN.read_text("utf-8").splitlines() if ln and not ln.startswith("#")]
    return dict(ln.split("=", 1) for ln in lines)


@pytest.mark.parametrize("tool", TOOLS)
def test_each_tool_has_a_version_and_a_checksum_per_architecture(tool: str) -> None:
    pin = _pin()
    assert re.fullmatch(r"\d+\.\d+\.\d+", pin[f"{tool}_version"])
    for arch in ("amd64", "arm64"):
        assert re.fullmatch(r"[0-9a-f]{64}", pin[f"{tool}_sha256_linux_{arch}"]), (tool, arch)


def test_dockle_is_pinned_by_version_and_index_digest() -> None:
    assert re.fullmatch(
        r"goodwithtech/dockle:v\d+\.\d+\.\d+@sha256:[0-9a-f]{64}", _pin()["dockle_image"]
    )
    assert '"${DOCKLE_IMAGE}"' in (LIB / "scan-dockle.sh").read_text("utf-8")


def test_no_scan_script_pipes_an_installer_or_asks_for_latest() -> None:
    pattern = re.compile(r"curl .*\| *sh|:latest|releases/latest")
    hits = [
        f"{path.name}:{n}: {line.strip()}"
        for path in SCRIPTS
        for n, line in enumerate(path.read_text("utf-8").splitlines(), 1)
        if pattern.search(line) and not line.lstrip().startswith("#")
    ]
    assert hits == []


def _install(
    tmp_path: Path, tool: str, served: bytes, extra_path: str = ""
) -> subprocess.CompletedProcess[str]:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    payload = tmp_path / "payload"
    payload.write_bytes(served)
    curl = bin_dir / "curl"
    curl.write_text(
        '#!/bin/bash\nwhile [ $# -gt 0 ]; do [ "$1" = -o ] && out="$2"; shift; done\n'
        f'cp "{payload}" "$out"\n'
    )
    curl.chmod(0o755)
    dest = tmp_path / "dest"
    dest.mkdir()
    script = f"""
        print_info() {{ :; }}; print_warning() {{ :; }}; print_success() {{ :; }}
        print_error() {{ echo "$*" >&2; }}
        command_exists() {{ command -v "$1" >/dev/null 2>&1; }}
        SCRIPT_DIR="{ROOT / "scripts"}"; SCAN_TOOLS_BIN="{dest}"
        . "{LIB}/scan-tools.sh"
        scan_tool_install {tool}
    """
    return subprocess.run(
        ["/bin/bash", "-c", script],
        env={"PATH": f"{bin_dir}:/usr/bin:/bin{extra_path}", "HOME": str(tmp_path)},
        capture_output=True,
        text=True,
        check=False,
    )


def test_a_download_with_the_wrong_checksum_is_not_installed(tmp_path: Path) -> None:
    # `hadolint` is not on this PATH, so the installer takes the download path.
    result = _install(tmp_path, "hadolint", b"not the pinned binary")
    assert result.returncode == 1
    assert "checksum mismatch" in result.stderr
    assert list((tmp_path / "dest").iterdir()) == []


def test_a_tool_on_path_at_another_version_is_refused(tmp_path: Path) -> None:
    fake = tmp_path / "fakebin"
    fake.mkdir()
    (fake / "syft").write_text("#!/bin/bash\necho 'Version:       0.0.1'\n")
    (fake / "syft").chmod(0o755)
    result = _install(tmp_path, "syft", b"", extra_path=f":{fake}")
    assert result.returncode == 1
    assert "pins" in result.stderr
