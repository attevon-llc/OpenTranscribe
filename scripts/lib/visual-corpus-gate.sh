#!/usr/bin/env bash
# Sourced by scripts/test/e2e/update-visual-baselines.sh: the gate that proves the capture stack's
# library is exactly the seed corpus. Needs the caller's log_note (scripts/lib/log.sh), colours, DRY_RUN, BACKEND_PORT,
# SEED_MANIFEST, FRESH_NAME and VENV_PY.

# The capture must photograph EXACTLY the seed corpus and nothing else.
#
# The image measures whatever the library holds (the gallery's card count cannot be masked),
# so "seeded media finished processing" was never enough: it passed a library of 12 files
# (four starts of three) and the 6.8% diff that followed read as a UI regression (#1238).
# This waits for processing to finish, then requires the library to equal the manifest:
# every file once, the recorded size, `completed`, and no file outside it -- including
# `e2e-owned-*` leftovers from a killed run, which are history too.
#
# Multisets, not sets (a set hides 12 copies of 3 names). Paginated (the endpoint defaults to
# 20 per page and caps at 100; reading page 1 only is a window, not the corpus). A name or
# multiplicity mismatch fails at once -- waiting cannot resolve it. An empty manifest is a
# failure, never a vacuous pass. ONE heredoc on purpose: the unit test extracts it by index.
assert_corpus_is_the_seed() {
    $DRY_RUN && return 0
    log_note "${BLUE}⏳ Waiting for seeded media to finish, then checking the library is exactly the seed…${NC}"
    OT_BACKEND_URL="http://localhost:${BACKEND_PORT}" OT_SEED_MANIFEST="$SEED_MANIFEST" \
        OT_FRESH_NAME="$FRESH_NAME" "$VENV_PY" - <<'PYEOF' || return 1
import collections
import os
import re
import sys
import time
from pathlib import PurePosixPath

import requests

backend = os.environ["OT_BACKEND_URL"]
fresh_name = os.environ.get("OT_FRESH_NAME") or "<name>"
deadline = time.time() + float(os.environ.get("OT_VISUAL_SEED_TIMEOUT", "1800"))
# Seconds between polls while files process; retries after an unreadable response wait half.
poll = float(os.environ.get("OT_VISUAL_POLL_SECONDS", "10"))


def fail(message: str) -> None:
    print(message, file=sys.stderr)
    sys.exit(1)


source = ""
expected: list[tuple[str, int]] = []
for line in os.environ.get("OT_SEED_MANIFEST", "").splitlines():
    if line.startswith("# source:"):
        source = line.partition(":")[2].strip()
    elif line.strip() and not line.startswith("#"):
        name, _, size = line.partition("\t")
        try:
            expected.append((name, int(size)))
        except ValueError:
            fail(f"malformed seed manifest line: {line!r}")
if source == "synthetic" or not expected:
    # `all([])` is True: an empty manifest would "match" any library, including an empty one.
    fail(
        "the seed manifest is empty or synthetic, so there is no corpus to check the library "
        "against. Synthetic fixtures contain no speech and the pipeline marks them as errors."
    )

remedy = (
    f"Remedy: ./opentr.sh fresh-destroy {fresh_name} --yes (or re-run the capture with "
    f"--rebuild). Leftover test rows can be inspected first with: ./opentr.sh test-cleanup "
    f"--fresh {fresh_name} --dry-run"
)

token = None
while time.time() < deadline and token is None:
    try:
        resp = requests.post(
            f"{backend}/api/auth/token",
            data={"username": "admin@example.com", "password": "password"},
            timeout=15,
        )
        if resp.status_code == 200:
            token = resp.json()["access_token"]
            break
    except requests.RequestException:
        pass
    time.sleep(poll / 2)
if token is None:
    fail("could not authenticate against the capture stack")

headers = {"Authorization": f"Bearer {token}"}


def read_library() -> list[dict] | None:
    """Every file the account owns across ALL pages, or None if the listing is unreadable."""
    items: list[dict] = []
    cursor = None
    for _ in range(10000):
        try:
            resp = requests.get(
                f"{backend}/api/files",
                headers=headers,
                params={"limit": 100, **({"cursor": cursor} if cursor else {})},
                timeout=30,
            )
            body = resp.json()
            batch = body["items"]
            cursor = body["next_cursor"]
        except (requests.RequestException, ValueError, KeyError, TypeError):
            return None
        items.extend(batch)
        if not cursor:
            break
    return items


def key(f: dict) -> str:
    """Extension + byte size: exactly what the seeder uploaded.

    The stored ``filename`` is sanitized, and ``title`` is cleaned of trailing underscores or
    replaced by the file's embedded title tag, so neither equals the on-disk name.
    """
    return f"{PurePosixPath(str(f.get('filename') or '')).suffix.lower()}\t{f.get('file_size')}"


def status_of(f: dict) -> str:
    return str(f.get("status", "")).lower() or "unknown"


def expected_key(name: str, size: int) -> str:
    return f"{PurePosixPath(name).suffix.lower()}\t{size}"


want = collections.Counter(expected_key(name, size) for name, size in expected)
sizes = {expected_key(name, size): size for name, size in expected}
# Messages name the file as it is on disk, not its comparison key.
shown = {expected_key(name, size): name for name, size in expected}


def label(f: dict) -> str:
    """A file named for people: the seed name when it is a seed file, else its stored name."""
    stored = f"{f.get('title') or PurePosixPath(str(f.get('filename') or '')).stem}"
    return shown.get(key(f)) or f"{stored}{PurePosixPath(str(f.get('filename') or '')).suffix}"
while time.time() < deadline:
    files = read_library()
    if files is None:
        time.sleep(poll / 2)
        continue
    have = collections.Counter(key(f) for f in files)
    missing = sorted((want - have).elements())
    duplicated = sorted(n for n in want if have[n] > want[n])
    extras = sorted(n for n in have if n not in want)
    if missing or duplicated or extras:
        lines = [
            f"the library is not exactly the seed corpus: expected {len(expected)} file(s), "
            f"found {len(files)}."
        ]
        if duplicated:
            lines.append(
                "  uploaded more than once: "
                + ", ".join(f"{shown.get(n, n)} x{have[n]}" for n in duplicated)
            )
        if extras:
            by_key = {key(f): label(f) for f in files}
            lines.append(
                "  not part of the seed: " + ", ".join(f"{by_key[n]} x{have[n]}" for n in extras)
            )
        if missing:
            lines.append("  missing: " + ", ".join(shown.get(n, n) for n in missing))
        lines.append(
            "The gallery cannot mask its card count, so photographing this would bake the "
            "stack's history into the baseline."
        )
        lines.append(remedy)
        fail("\n".join(lines))

    busy = [f for f in files if status_of(f) in {"processing", "pending"}]
    if busy:
        done = [f for f in files if status_of(f) == "completed"]
        print(f"  {len(busy)} still processing, {len(done)} completed…", flush=True)
        time.sleep(poll)
        continue

    wrong_size = sorted(
        f"{label(f)} (stored {f.get('file_size')} bytes, seed is {sizes[key(f)]})"
        for f in files
        if f.get("file_size") != sizes[key(f)]
    )
    if wrong_size:
        fail(
            "a file with a seed name has different bytes than the seed file: "
            + ", ".join(wrong_size)
            + "\n"
            + remedy
        )

    done = [f for f in files if status_of(f) == "completed"]
    if len(done) != len(files):
        counts = dict(collections.Counter(status_of(f) for f in files))
        if not done:
            # "Nothing is still running" is not "the corpus is ready". `error` is neither
            # `processing` nor `pending`, so a corpus in which every file FAILED used to pass
            # as "0 completed file(s)" and the capture photographed an empty library (#973).
            fail(
                f"seeded media finished but none completed ({counts}); the visual suite needs "
                f"transcribed files, so refusing to capture against an empty corpus.\n{remedy}"
            )
        bad = sorted(f"{label(f)} ({status_of(f)})" for f in files if status_of(f) != "completed")
        fail(
            f"{len(files) - len(done)} of {len(files)} seed file(s) did not complete ({counts}): "
            + ", ".join(bad)
            + "\nA failed seed file does not recover by waiting. "
            + remedy
        )
    print(
        f"{len(done)} completed file(s), none processing; "
        f"the library is exactly the {len(expected)}-file seed corpus"
    )
    sys.exit(0)
fail("timed out waiting for seeded media to finish processing")
PYEOF
}
