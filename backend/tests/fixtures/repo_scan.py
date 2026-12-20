"""A content-keyed cache for tests that scan the whole repository.

Many tooling tests read thousands of files (``rglob``, ``git ls-files``, ``ast.parse``) to prove
a rule holds across the tree, and under ``-n auto`` every worker repeats the scan. ``cached_scan``
runs such a scan once per tree *content* and shares the answer across tests, workers and runs.

THE KEY IS CONTENT, NEVER TIME. It is a hash of ``git ls-files -s`` (the blob id of every tracked
file) plus a content hash of every file that differs from the index: modified, deleted and
untracked-but-not-ignored. Changing, adding or removing any such file changes the key, so a
cached answer is never served for a tree it was not computed from. Modification times are not
read. Entries older than a day are discarded as well (a stale directory never grows without bound).

WHAT MAY BE CACHED. ``compute`` must be a pure function of the files of the tree: no environment
variable, no installed package, no running service, no clock. Its result must be JSON data
(lists, dicts, strings, numbers), which is also why no pickle is ever loaded from the cache.
Files that git ignores are not part of the key, so a scan whose answer depends on them (a
virtualenv, a build output) must not use this helper.

xdist: one file per key under ``<main checkout>/.claude/tmp/scan-cache`` (shared by every
worktree, because the key already names the content), written atomically, with a per-key
``flock`` so that parallel workers wait for the first one's answer instead of each repeating the
scan. ``OT_SCAN_CACHE=off`` keeps only the in-process memo (a final, uncached proof run).
"""

from __future__ import annotations

import contextlib
import fcntl
import hashlib
import json
import os
import subprocess
import sys
import time
from collections.abc import Callable
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from typing import cast

REPO_ROOT = Path(__file__).resolve().parents[3]
#: Bump when the on-disk entry layout or the key recipe changes.
CACHE_FORMAT = "1"
#: An entry older than this is deleted, never served.
MAX_AGE_S = 24 * 3600
_OFF_VALUES = frozenset({"off", "0", "false", "no"})

_memo: dict[tuple[str, str, str], Any] = {}


def _git(root: Path, *args: str, stdin: bytes | None = None) -> bytes:
    return subprocess.run(
        ["git", "-C", str(root), *args],
        check=True,
        capture_output=True,
        input=stdin,
    ).stdout


def tree_fingerprint(root: Path = REPO_ROOT) -> str | None:
    """Hash of the content of ``root``'s tracked and unignored files, or None outside a git tree.

    Tracked files contribute their index blob id; any file whose working copy differs from the
    index (modified, deleted) or is untracked and not ignored contributes a hash of the bytes on
    disk, so an unstaged edit changes the key exactly as a commit does.
    """
    try:
        staged = _git(root, "ls-files", "-s", "-z")
        differing = _git(root, "ls-files", "-m", "-o", "--exclude-standard", "-z")
    except (subprocess.CalledProcessError, FileNotFoundError):
        return None
    digest = hashlib.sha256(staged)
    for rel in sorted(set(filter(None, differing.decode("utf-8", "surrogateescape").split("\0")))):
        path = root / rel
        digest.update(b"\0dirty\0" + rel.encode("utf-8", "surrogateescape") + b"\0")
        try:
            digest.update(hashlib.sha256(path.read_bytes()).digest())
        except (FileNotFoundError, IsADirectoryError, NotADirectoryError):
            digest.update(b"<absent>")
    return digest.hexdigest()


def _default_cache_dir(root: Path) -> Path | None:
    """``.claude/tmp/scan-cache`` of the MAIN checkout, shared by all of its worktrees."""
    try:
        common = _git(root, "rev-parse", "--path-format=absolute", "--git-common-dir")
    except (subprocess.CalledProcessError, FileNotFoundError):
        return None
    return Path(common.decode().strip()).parent / ".claude" / "tmp" / "scan-cache"


def _disk_enabled() -> bool:
    return os.environ.get("OT_SCAN_CACHE", "on").strip().lower() not in _OFF_VALUES


def _prune(cache_dir: Path) -> None:
    cutoff = time.time() - MAX_AGE_S
    for entry in cache_dir.glob("*"):
        with contextlib.suppress(OSError):
            if entry.stat().st_mtime < cutoff:
                entry.unlink()


@contextlib.contextmanager
def _locked(lock_path: Path) -> Iterator[None]:
    with lock_path.open("a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


def _read(entry: Path) -> tuple[bool, Any]:
    try:
        if time.time() - entry.stat().st_mtime > MAX_AGE_S:
            return False, None
        return True, json.loads(entry.read_text(encoding="utf-8"))["result"]
    except (OSError, ValueError, KeyError):
        return False, None


def _write(entry: Path, name: str, result: Any) -> None:
    tmp = entry.with_name(f"{entry.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps({"name": name, "result": result}), encoding="utf-8")
    os.replace(tmp, entry)


def _run[T](compute: Callable[[], T]) -> T:
    """``compute()`` as JSON data, so a hit, a miss and a cache-off run all return the same types."""
    return cast("T", json.loads(json.dumps(compute())))


def cached_scan[T](
    name: str,
    compute: Callable[[], T],
    *,
    root: Path = REPO_ROOT,
    cache_dir: Path | None = None,
) -> T:
    """``compute()`` once per tree content; later calls, workers and runs read the stored answer.

    ``name`` identifies the scan (use ``"<module>.<what>"``); two different scans must not share
    one. The result must be JSON data and a pure function of ``root``'s files (module docstring).
    The returned value is shared: treat it as read-only. It went through JSON, so return only
    JSON types (a tuple comes back as a list; the annotation cannot tell).
    """
    fingerprint = tree_fingerprint(root)
    if fingerprint is None:
        return _run(compute)
    memo_key = (str(root), name, fingerprint)
    if memo_key in _memo:
        return cast("T", _memo[memo_key])
    directory = cache_dir if cache_dir is not None else _default_cache_dir(root)
    if directory is None or (cache_dir is None and not _disk_enabled()):
        _memo[memo_key] = _run(compute)
        return cast("T", _memo[memo_key])
    key = hashlib.sha256(
        "\0".join((CACHE_FORMAT, fingerprint, name, sys.version.split()[0])).encode()
    ).hexdigest()
    directory.mkdir(parents=True, exist_ok=True)
    entry = directory / f"{key}.json"
    hit, result = _read(entry)
    if not hit:
        _prune(directory)
        with _locked(directory / f"{key}.lock"):
            hit, result = _read(entry)  # a parallel worker may have finished while we waited
            if not hit:
                result = _run(compute)
                _write(entry, name, result)
    _memo[memo_key] = result
    return cast("T", result)
