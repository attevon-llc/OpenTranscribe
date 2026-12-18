#!/usr/bin/env python3
"""Load test L-1: concurrent playback viewers while one transcription runs on the GPU.

Question it answers (the media playback design notes, gate L-1): does on-demand
HLS transcoding slow a running transcription, and do viewers get their segments in time? Viewers
are CPU transcodes (nice 10 in the engine), the transcription is the GPU job they must not starve.

What it does, against a RUNNING dev stack (never a fresh compose run of its own):
  1. uploads ``--video`` (a long file whose route is ``hls_video``; build one with
     ``python3 backend/tests/fixtures/playback_matrix.py --out DIR --rows load_long.avi``) and
     waits for it to complete;
  2. times ``--transcribe-file`` through the pipeline ALONE (the baseline);
  3. starts ``--sessions`` viewers and the same transcription together. A viewer opens a session
     (``POST /api/files/{uuid}/playback-session``), reads ``main.m3u8``, then fetches one segment
     per segment-length of wall time (1x pace, 12 s ahead) and jumps to a random segment every
     ``--seek-every`` segments. It records how long each segment took to arrive. Viewers over
     ``--max-sessions`` must be refused with ``503 playback_busy`` and are counted;
  4. prints a report (and ``--json PATH``), and exits 1 when a gate fails:
       - the transcription is no more than ``--max-slowdown-pct`` (10) slower than alone;
       - p95 segment wait is at most ``--max-p95-s`` (6) when ``--sessions`` <= ``--max-sessions``;
       - at least ``sessions - max_sessions`` refusals when over the cap, and no other failure.

Run it on GPU 1 only and under the shared host lock when there is one (``flock -s "$HOST_COORD_DIR/heavy.lock" nice -n 19``);
the transcription runs on whatever GPU the stack's worker uses. ``--max-sessions`` must equal the
engine's ``playback.max_sessions``. Credentials: BENCHMARK_EMAIL / BENCHMARK_PASSWORD (default
admin@example.com / password, the dev stack); URL: BENCHMARK_BACKEND_URL or the resolved stack.

Exit codes: 0 gates passed, 1 a gate failed, 2 usage, 4 not measured (no stack, login failed).
"""

from __future__ import annotations

import argparse
import json
import mimetypes
import os
import random
import re
import statistics
import sys
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urljoin

import requests

EXIT_OK, EXIT_GATE_FAILED, EXIT_USAGE, EXIT_NOT_MEASURED = 0, 1, 2, 4

SEGMENT_SECONDS = 6.0
#: How far ahead of the playhead a viewer fetches (hls.js keeps about 30 s; this stays inside
#: the engine's 10-segment throttle).
PREBUFFER_SECONDS = 12.0
#: How many times a 503 (the engine is still preparing) is waited out before it is the answer.
PREPARE_RETRIES = 30
UPLOAD_PREFIX = 'loadtest-'
_EXTINF = re.compile(r'#EXTINF:([0-9.]+)')


# --- pure helpers (unit-tested: backend/tests/unit/test_playback_load_test.py) ---------------


class _SeededRandom(random.Random):
    """Reproducible sampling for fixtures and benchmarks (not security-sensitive)."""


def percentile(values: list[float], q: float) -> float:
    """The ``q`` quantile (0-1) by linear interpolation, 0.0 for no data."""
    if not values:
        return 0.0
    ordered = sorted(values)
    position = (len(ordered) - 1) * q
    low = int(position)
    high = min(low + 1, len(ordered) - 1)
    return ordered[low] + (ordered[high] - ordered[low]) * (position - low)


def parse_playlist(text: str) -> list[tuple[str, float]]:
    """``(segment uri, seconds)`` for each segment of a media playlist, in order."""
    segments: list[tuple[str, float]] = []
    duration = SEGMENT_SECONDS
    for line in (raw.strip() for raw in text.splitlines()):
        match = _EXTINF.match(line)
        if match:
            duration = float(match.group(1))
        elif line and not line.startswith('#'):
            segments.append((line, duration))
    return segments


def slowdown_pct(alone_s: float, loaded_s: float) -> float:
    """How much longer ``loaded_s`` is than ``alone_s``, in percent (negative when faster)."""
    return (loaded_s / alone_s - 1.0) * 100.0


@dataclass
class ViewerResult:
    """What one simulated viewer saw: whether it got a slot and how long each segment took."""

    admitted: bool = False
    refused_busy: bool = False
    error: str | None = None
    waits_s: list[float] = field(default_factory=list)


@dataclass
class Thresholds:
    """The L-1 gate limits (plan section 9) and the engine's session cap."""

    max_slowdown_pct: float = 10.0
    max_p95_s: float = 6.0
    max_sessions: int = 2


def evaluate_gate(
    viewers: list[ViewerResult], alone_s: float, loaded_s: float, limits: Thresholds
) -> list[str]:
    """The gate failures (empty means pass). The plan's L-1 gate, plus refusal accounting."""
    failures: list[str] = []
    slowdown = slowdown_pct(alone_s, loaded_s)
    if slowdown > limits.max_slowdown_pct:
        failures.append(
            f'transcription slowed {slowdown:.1f}% (limit {limits.max_slowdown_pct:.0f}%)'
        )
    errors = [v.error for v in viewers if v.error]
    if errors:
        failures.append(f'{len(errors)} viewer(s) failed: {errors[0]}')
    waits = [w for v in viewers for w in v.waits_s]
    if len(viewers) <= limits.max_sessions and percentile(waits, 0.95) > limits.max_p95_s:
        failures.append(
            f'p95 segment wait {percentile(waits, 0.95):.1f}s > {limits.max_p95_s:.0f}s'
        )
    expected_refusals = max(0, len(viewers) - limits.max_sessions)
    refused = sum(1 for v in viewers if v.refused_busy)
    if refused < expected_refusals:
        failures.append(f'{refused} refusal(s), expected at least {expected_refusals}')
    if len(viewers) <= limits.max_sessions and refused:
        failures.append(f'{refused} refusal(s) at or below max_sessions')
    return failures


# --- the run -----------------------------------------------------------------------------------


class Stack:
    """One logged-in HTTP client for the stack under test."""

    def __init__(self, base_url: str, email: str, password: str) -> None:
        """Log in once; every call after this carries the bearer token."""
        self.base = base_url.rstrip('/')
        self.http = requests.Session()
        response = self.http.post(
            f'{self.base}/api/auth/token',
            data={'username': email, 'password': password},
            timeout=30,
        )
        response.raise_for_status()
        self.http.headers['Authorization'] = f'Bearer {response.json()["access_token"]}'

    def upload(self, path: Path) -> str:
        """Upload ``path`` under the load-test prefix and return the file uuid."""
        name = f'{UPLOAD_PREFIX}{uuid.uuid4().hex[:8]}{path.suffix}'
        # The API refuses a part with no declared type (400); a browser always sends one.
        mime = mimetypes.guess_type(name)[0] or 'application/octet-stream'
        with path.open('rb') as handle:
            response = self.http.post(
                f'{self.base}/api/files', files={'file': (name, handle, mime)}, timeout=600
            )
        response.raise_for_status()
        return str(response.json()['uuid'])

    def wait_completed(self, file_uuid: str, timeout_s: float = 1800) -> float:
        """Poll until completed; returns the wall seconds since the call."""
        started = time.monotonic()
        while time.monotonic() - started < timeout_s:
            status = self.http.get(f'{self.base}/api/files/{file_uuid}', timeout=30).json()[
                'status'
            ]
            if status == 'completed':
                return time.monotonic() - started
            if status in ('error', 'cancelled'):
                raise RuntimeError(f'{file_uuid} ended {status}')
            time.sleep(1.0)
        raise TimeoutError(f'{file_uuid} not completed after {timeout_s:.0f}s')

    def delete(self, file_uuid: str) -> None:
        """Delete an upload this run made."""
        self.http.delete(f'{self.base}/api/files/{file_uuid}', timeout=60)


def timed_transcription(stack: Stack, path: Path) -> float:
    """Upload ``path`` and return wall seconds to ``completed`` (upload included)."""
    started = time.monotonic()
    file_uuid = stack.upload(path)
    try:
        stack.wait_completed(file_uuid)
        return time.monotonic() - started
    finally:
        stack.delete(file_uuid)


def get_when_ready(http: requests.Session, url: str) -> requests.Response:
    """GET ``url``, waiting out ``503`` by its ``Retry-After`` as hls.js does.

    A transcode route answers 503 for the playlist and for ``init.mp4`` until the first fragment
    exists; the last response is returned so the caller decides what a persistent 503 means.
    """
    response = http.get(url, timeout=60)
    for _ in range(PREPARE_RETRIES):
        if response.status_code != 503:
            break
        time.sleep(float(response.headers.get('Retry-After', '2')))
        response = http.get(url, timeout=60)
    return response


def run_viewer(
    stack: Stack, file_uuid: str, seek_every: int, stop: threading.Event, seed: int
) -> ViewerResult:
    """Play one session at 1x pace until ``stop`` is set, recording every segment wait."""
    result = ViewerResult()
    rng = _SeededRandom(seed)
    http = requests.Session()
    try:
        opened = http.post(
            f'{stack.base}/api/files/{file_uuid}/playback-session',
            json={'reason': 'client_codec'},
            headers={'Authorization': stack.http.headers['Authorization']},
            timeout=60,
        )
        if opened.status_code == 503:
            result.refused_busy = True
            return result
        opened.raise_for_status()
        playlist_url = urljoin(stack.base + '/', opened.json()['url'])
        result.admitted = True

        playlist = get_when_ready(http, playlist_url)
        playlist.raise_for_status()
        segments = parse_playlist(playlist.text)
        offsets = [sum(d for _, d in segments[:i]) for i in range(len(segments))]
        get_when_ready(http, urljoin(playlist_url, 'init.mp4')).raise_for_status()

        index, fetched = 0, 0
        clock = time.monotonic() - offsets[0] + PREBUFFER_SECONDS
        while not stop.is_set() and index < len(segments):
            due = clock + offsets[index] - PREBUFFER_SECONDS
            if stop.wait(max(0.0, due - time.monotonic())):
                break
            started = time.monotonic()
            segment = http.get(urljoin(playlist_url, segments[index][0]), timeout=60)
            segment.raise_for_status()
            result.waits_s.append(time.monotonic() - started)
            fetched += 1
            if fetched % seek_every == 0:
                index = rng.randrange(len(segments))
                clock = time.monotonic() - offsets[index] + PREBUFFER_SECONDS
            else:
                index += 1
    except (requests.RequestException, KeyError, ValueError, IndexError) as error:
        result.error = f'{type(error).__name__}: {error}'
    return result


def cpu_busy_pct(before: tuple[int, int], after: tuple[int, int]) -> float:
    """Host CPU busy share in percent between two ``read_cpu`` samples."""
    busy = (after[0] - before[0]) / max(1, after[1] - before[1])
    return 100.0 * busy


def read_cpu() -> tuple[int, int]:
    """``(busy jiffies, total jiffies)`` of the whole host from /proc/stat."""
    fields = [int(x) for x in Path('/proc/stat').read_text().splitlines()[0].split()[1:]]
    idle = fields[3] + fields[4]
    return sum(fields) - idle, sum(fields)


def measure(arguments: argparse.Namespace) -> dict:
    """Run the baseline, then the loaded run, and return the report with its gate failures."""
    stack = Stack(arguments.base_url, arguments.email, arguments.password)
    video_uuid = stack.upload(arguments.video)
    try:
        stack.wait_completed(video_uuid)
        alone_s = timed_transcription(stack, arguments.transcribe_file)

        stop = threading.Event()
        results: list[ViewerResult] = [ViewerResult() for _ in range(arguments.sessions)]

        def viewer(position: int) -> None:
            results[position] = run_viewer(
                stack, video_uuid, arguments.seek_every, stop, arguments.seed + position
            )

        threads = [threading.Thread(target=viewer, args=(i,)) for i in range(arguments.sessions)]
        cpu_before = read_cpu()
        for thread in threads:
            thread.start()
        try:
            loaded_s = timed_transcription(stack, arguments.transcribe_file)
        finally:
            stop.set()
            for thread in threads:
                thread.join(timeout=120)
        cpu = cpu_busy_pct(cpu_before, read_cpu())
    finally:
        stack.delete(video_uuid)

    waits = [w for r in results for w in r.waits_s]
    limits = Thresholds(arguments.max_slowdown_pct, arguments.max_p95_s, arguments.max_sessions)
    return {
        'sessions': arguments.sessions,
        'max_sessions': arguments.max_sessions,
        'transcription_alone_s': round(alone_s, 2),
        'transcription_loaded_s': round(loaded_s, 2),
        'slowdown_pct': round(slowdown_pct(alone_s, loaded_s), 2),
        'segment_wait_p50_s': round(percentile(waits, 0.5), 3),
        'segment_wait_p95_s': round(percentile(waits, 0.95), 3),
        'segment_wait_mean_s': round(statistics.fmean(waits), 3) if waits else 0.0,
        'segments_fetched': len(waits),
        'host_cpu_busy_pct': round(cpu, 1),
        'admitted': sum(1 for r in results if r.admitted),
        'refused_busy': sum(1 for r in results if r.refused_busy),
        'failures': evaluate_gate(results, alone_s, loaded_s, limits),
    }


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Parse and validate the command line (exit 2 on a bad one)."""
    parser = argparse.ArgumentParser(
        description=__doc__.split('\n\n')[0],
        epilog='Run under: flock -s "$HOST_COORD_DIR/heavy.lock" nice -n 19 ... (GPU 1 only)',
    )
    parser.add_argument('--sessions', type=int, required=True, help='concurrent viewers (N)')
    parser.add_argument(
        '--max-sessions', type=int, default=2, help="the engine's playback.max_sessions"
    )
    parser.add_argument(
        '--video', type=Path, required=True, help='long file whose route is hls_video'
    )
    parser.add_argument(
        '--transcribe-file', type=Path, required=True, help='the transcription load'
    )
    parser.add_argument('--seek-every', type=int, default=8, help='segments between random seeks')
    parser.add_argument('--max-slowdown-pct', type=float, default=10.0)
    parser.add_argument('--max-p95-s', type=float, default=6.0)
    parser.add_argument('--seed', type=int, default=1)
    parser.add_argument('--json', type=Path, help='also write the report here')
    parser.add_argument('--base-url', default=os.environ.get('BENCHMARK_BACKEND_URL', ''))
    parser.add_argument('--email', default=os.environ.get('BENCHMARK_EMAIL', 'admin@example.com'))
    parser.add_argument('--password', default=os.environ.get('BENCHMARK_PASSWORD', 'password'))
    options = parser.parse_args(argv)
    if options.sessions < 1 or options.seek_every < 1:
        parser.error('--sessions and --seek-every must be at least 1')
    for path in (options.video, options.transcribe_file):
        if not path.is_file():
            parser.error(f'no such file: {path}')
    return options


def main(argv: list[str] | None = None) -> int:
    """Run the test; returns one of the EXIT_* codes."""
    options = parse_args(argv)
    if not options.base_url:
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        import bench_common

        options.base_url = bench_common.backend_url()
    if not options.base_url:
        print('NOT MEASURED: no stack found (set BENCHMARK_BACKEND_URL)', file=sys.stderr)
        return EXIT_NOT_MEASURED
    try:
        report = measure(options)
    except (requests.RequestException, RuntimeError, TimeoutError, OSError, KeyError) as error:
        print(f'NOT MEASURED: {type(error).__name__}: {error}', file=sys.stderr)
        return EXIT_NOT_MEASURED
    print(json.dumps(report, indent=2))
    if options.json:
        options.json.write_text(json.dumps(report, indent=2) + '\n')
    for failure in report['failures']:
        print(f'GATE FAILED: {failure}', file=sys.stderr)
    return EXIT_GATE_FAILED if report['failures'] else EXIT_OK


if __name__ == '__main__':
    sys.exit(main())
