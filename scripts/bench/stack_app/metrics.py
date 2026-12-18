"""What the engine says about itself, and the card's memory, sampled while a run goes."""

from __future__ import annotations

import json
import subprocess
import threading
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import TextIO

import requests

from .target import ENGINE_HTTP_PORT

MIB = 1048576


def now() -> str:
    """UTC time, millisecond ISO."""
    return datetime.now(UTC).isoformat(timespec='milliseconds')


def parse_loaded(metrics_text: str) -> tuple[list[str], dict[str, int]]:
    """Models with ``ot_engine_model_loaded == 1`` and each ``ot_engine_vram_bytes`` kind in MiB."""
    models: list[str] = []
    vram: dict[str, int] = {}
    for line in metrics_text.splitlines():
        if line.startswith('ot_engine_model_loaded{') and line.endswith(' 1'):
            models.append(line.split('"')[1])
        elif line.startswith('ot_engine_vram_bytes{'):
            vram[line.split('"')[1]] = int(float(line.rsplit(' ', 1)[1]) / MIB)
    return sorted(models), vram


def resident(healthz: dict) -> object:
    """The model list a ``/healthz`` document carries (``resident_models`` first)."""
    for key in ('resident_models', 'loaded_models', 'resident', 'models'):
        if key in healthz:
            return healthz[key]
    return None


def engine_ip(container: str) -> str:
    """The container's address on its network (the engine's metrics port is not published)."""
    out = subprocess.run(
        [
            'docker',
            'inspect',
            '-f',
            '{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}',
            container,
        ],
        check=True,
        capture_output=True,
        text=True,
        timeout=20,
    ).stdout
    return out.strip()


def engine_url(container: str, path: str) -> str:
    """``http://<engine ip>:8710<path>``."""
    return f'http://{engine_ip(container)}:{ENGINE_HTTP_PORT}{path}'


def healthz(container: str) -> dict:
    """``/healthz`` of the engine, or ``{'error': ...}`` (a probe must not stop a run)."""
    try:
        doc: dict = requests.get(engine_url(container, '/healthz'), timeout=10).json()
        return doc
    except (requests.RequestException, subprocess.SubprocessError, ValueError) as exc:
        return {'error': repr(exc)}


def scrape(container: str, path: Path) -> None:
    """Write the engine's ``/metrics`` text to ``path`` (empty on failure: the run goes on)."""
    try:
        path.write_text(requests.get(engine_url(container, '/metrics'), timeout=10).text)
    except (requests.RequestException, subprocess.SubprocessError, OSError):
        path.write_text('')


def smi(gpu: int, query: str, *extra: str) -> str:
    """One ``nvidia-smi -i GPU --query-X`` call, CSV without units."""
    out = subprocess.run(
        ['nvidia-smi', '-i', str(gpu), query, '--format=csv,noheader,nounits', *extra],
        capture_output=True,
        text=True,
        timeout=20,
        check=False,
    ).stdout
    return out.strip()


def vram_snapshot(gpu: int, path: Path) -> None:
    """Per-process and total memory of the card, one moment, to ``path``."""
    apps = smi(gpu, '--query-compute-apps=pid,used_memory')
    total = smi(gpu, '--query-gpu=memory.used')
    path.write_text(f'{apps}\n{total}\n')


class Sampler(threading.Thread):
    """Card memory every 0.5 s (``vram.tsv``) and engine residency changes (``*-resident.jsonl``)."""

    def __init__(self, path: Path, gpu: int, engine_container: str) -> None:
        """Sample card ``gpu`` into ``path`` and the engine container's residency beside it."""
        super().__init__(daemon=True)
        self.path, self.gpu, self.container = path, gpu, engine_container
        self.halt, self.peak = threading.Event(), 0
        self._resident = path.with_name(path.stem + '-resident.jsonl')
        self._last: list[str] | None = None

    def run(self) -> None:
        """Sample until stopped; a failed read skips that sample."""
        ip = engine_ip(self.container)
        with self.path.open('w') as vram, self._resident.open('w') as res:
            while not self.halt.is_set():
                self._sample_card(vram)
                self._sample_residency(ip, res)
                self.halt.wait(0.5)

    def _sample_card(self, fh: TextIO) -> None:
        value = smi(self.gpu, '--query-gpu=memory.used')
        if value.isdigit():
            self.peak = max(self.peak, int(value))
            fh.write(f'{time.time():.3f}\t{value}\n')
            fh.flush()

    def _sample_residency(self, ip: str, fh: TextIO) -> None:
        try:
            text = requests.get(f'http://{ip}:{ENGINE_HTTP_PORT}/metrics', timeout=5).text
        except requests.RequestException:
            return
        models, vram = parse_loaded(text)
        if models != self._last:
            fh.write(json.dumps({'t': now(), 'loaded': models, 'vram_mib': vram}) + '\n')
            fh.flush()
            self._last = models

    def finish(self) -> int:
        """Stop and return the peak card memory seen, MiB."""
        self.halt.set()
        self.join(5)
        return self.peak
