"""Every host-side script that hands a process a CUDA device also sets CUDA_DEVICE_ORDER=PCI_BUS_ID.

CUDA numbers devices in ``CUDA_DEVICE_ORDER``, whose default is ``FASTEST_FIRST``; nvidia-smi,
NVML, ``NVIDIA_VISIBLE_DEVICES`` and Docker ``device_ids`` use PCI bus order (CUDA C++
Programming Guide, "CUDA Environment Variables"). On the development host the two disagree:
``CUDA_VISIBLE_DEVICES=1`` with the order unset is the A6000 at 84:00, nvidia-smi's card 2, not
the 3080 Ti at 04:00 (incident 2026-12-05: a parity test and a bench ran on the wrong card).

A runner (``scripts/``, ``tools/``, the suite's ``conftest.py``) that sets
``CUDA_VISIBLE_DEVICES`` to anything but a blind (empty, ``-1``) must also set
``CUDA_DEVICE_ORDER`` to ``PCI_BUS_ID`` in code. Docker ``-e`` flags are exempt: inside a
container the runtime has already chosen the card by PCI order. Comments are ignored both ways,
so a usage line in a docstring neither trips nor satisfies the check.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest

_REPO = Path(__file__).resolve().parents[3]
# Runners and oracles, plus the suite's conftest, which hands pytest a device. Unit tests that
# build an environment to exercise a guard are not runners, so the rest of backend/tests is out.
_ROOTS = ("scripts", "tools", "backend/tests/conftest.py")
_SUFFIXES = {".sh", ".py"}

# Shell: `export ... CUDA_VISIBLE_DEVICES=v` or a `CUDA_VISIBLE_DEVICES=v cmd` prefix.
_SH_SET = re.compile(r"(?:^|\s|export\s+)CUDA_VISIBLE_DEVICES=(\S*)")
# Python: os.environ[...] = v, os.environ.setdefault(..., v), or an env dict entry.
_PY_SET = re.compile(
    r"""(?:environ\[\s*['"]CUDA_VISIBLE_DEVICES['"]\s*\]\s*=(?!=)\s*(.+)"""
    r"""|setdefault\(\s*['"]CUDA_VISIBLE_DEVICES['"]\s*,\s*(.+?)\)"""
    r"""|['"]CUDA_VISIBLE_DEVICES['"]\s*:\s*(.+?)[,}])"""
)
_ORDER_SET = re.compile(r"""CUDA_DEVICE_ORDER['"\]]*\s*[=:,]\s*['"]?PCI_BUS_ID""")
_BLINDS = {"", '""', "''", "-1", "'-1'", '"-1"', "_CUDA_GUARD_SENTINEL"}


def _code_lines(path: Path) -> list[str]:
    lines = []
    for raw in path.read_text(errors="replace").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        lines.append(line)
    return lines


def _device_settings(path: Path, lines: list[str]) -> list[str]:
    hits = []
    for line in lines:
        if path.suffix == ".sh":
            if re.search(r"(?:^|\s)-e\s+CUDA_VISIBLE_DEVICES=", line):
                continue
            values = [m.group(1) for m in _SH_SET.finditer(line)]
        else:
            values = [next(g for g in m.groups() if g is not None) for m in _PY_SET.finditer(line)]
        hits += [line for v in values if v.strip().rstrip(";") not in _BLINDS]
    return hits


def _tracked_files() -> list[Path]:
    out = subprocess.run(
        ["git", "-C", str(_REPO), "ls-files", "--", *_ROOTS],
        capture_output=True,
        text=True,
        check=True,
        timeout=60,
    ).stdout
    files = [_REPO / p for p in out.splitlines() if Path(p).suffix in _SUFFIXES]
    return [f for f in files if f.is_file() and f != Path(__file__).resolve()]


def _offenders() -> dict[str, list[str]]:
    found: dict[str, list[str]] = {}
    for path in _tracked_files():
        lines = _code_lines(path)
        hits = _device_settings(path, lines)
        if hits and not any(_ORDER_SET.search(line) for line in lines):
            found[str(path.relative_to(_REPO))] = hits
    return found


def test_scripts_that_pick_a_cuda_device_also_pin_pci_order() -> None:
    offenders = _offenders()
    assert not offenders, (
        "these files set CUDA_VISIBLE_DEVICES without CUDA_DEVICE_ORDER=PCI_BUS_ID, so the index "
        f"follows CUDA's FASTEST_FIRST order, not nvidia-smi's: {offenders}"
    )


@pytest.mark.parametrize(
    ("suffix", "text", "flagged"),
    [
        (".sh", 'export CUDA_VISIBLE_DEVICES="$gpu"\n', True),
        (".sh", 'export CUDA_DEVICE_ORDER=PCI_BUS_ID CUDA_VISIBLE_DEVICES="$gpu"\n', False),
        (".sh", "CUDA_VISIBLE_DEVICES=1 cargo test\n", True),
        (".sh", 'export CUDA_VISIBLE_DEVICES=""\n', False),
        (".sh", "docker run -e CUDA_VISIBLE_DEVICES=0 img\n", False),
        (".sh", "# CUDA_VISIBLE_DEVICES=1 cargo test\n", False),
        (".py", "os.environ.setdefault('CUDA_VISIBLE_DEVICES', str(n))\n", True),
        (".py", "os.environ['CUDA_VISIBLE_DEVICES'] = hatch\n", True),
        (".py", "os.environ['CUDA_VISIBLE_DEVICES'] = ''\n", False),
        (".py", "env = {'CUDA_VISIBLE_DEVICES': '1'}\n", True),
        (
            ".py",
            "os.environ['CUDA_VISIBLE_DEVICES'] = h\nos.environ['CUDA_DEVICE_ORDER'] = 'PCI_BUS_ID'\n",
            False,
        ),
    ],
)
def test_the_detector_flags_device_settings_and_honours_the_order(
    tmp_path: Path, suffix: str, text: str, flagged: bool
) -> None:
    path = tmp_path / f"probe{suffix}"
    path.write_text(text)
    lines = _code_lines(path)
    hits = _device_settings(path, lines)
    offends = bool(hits) and not any(_ORDER_SET.search(line) for line in lines)
    assert offends is flagged
