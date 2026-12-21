"""The upgrade scenario's search checks can fail (D-050, F8).

Phase 11's "NEW content indexed and searchable" passed when ``ac_search "the"`` returned one hit,
which the pre-upgrade content alone gives. And the legacy chunk index moves behind its aliases
only when ``search.chunk_index_maintain`` runs, which beat sends at minute 17 of each hour, so no
check saw it. ``lib/upgrade-search-checks.sh`` searches a word of the new file's own transcript
and requires that file among the results, and sends the maintenance task once and waits for both
aliases to sit on one versioned index. The shell functions run for real with the API, docker and
``as_record`` stubbed.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

_RT = Path(__file__).resolve().parents[4] / "scripts" / "release-tests"
_LIB = _RT / "lib" / "upgrade-search-checks.sh"
_FID = "11111111-2222-3333-4444-555555555555"
_OLD = "99999999-2222-3333-4444-555555555555"


def _run(tmp_path: Path, script: str, **files: str) -> str:
    for name, body in files.items():
        (tmp_path / name).write_text(body, encoding="utf-8")
    bindir = tmp_path / "bin"
    bindir.mkdir(exist_ok=True)
    docker = bindir / "docker"
    docker.write_text(
        '#!/bin/bash\nprintf "%s\\n" "$*" >>"$T/docker.log"\n'
        '[[ "$1" == exec && " $* " == *" curl "* ]] && cat "$T/aliases.json"\nexit 0\n',
        encoding="utf-8",
    )
    docker.chmod(0o755)
    prelude = (
        "set -euo pipefail\n"
        f'T="{tmp_path}"; export T; export PATH="{bindir}:$PATH"\n'
        'as_record() { printf "ROW|%s|%s|%s\\n" "$1" "$2" "${3:-}"; }\n'
        'ac_get_segments() { cat "$T/segments.json"; }\n'
        'ac_search() { printf "%s\\n" "$1" >>"$T/searched"; cat "$T/search.json"; }\n'
        'sc_container() { echo "c-$1"; }\n'
        "US_SEARCH_WAIT_S=2 US_CHUNK_MIGRATE_WAIT_S=2 US_POLL_S=1\n"
        f'source "{_LIB}"\n'
    )
    return subprocess.run(
        ["bash", "-c", prelude + script],
        capture_output=True,
        text=True,
        timeout=60,
        check=True,
    ).stdout


_SEGMENTS = json.dumps([{"text": "we tested the quarterly forecast"}, {"text": "fine"}])


def _search(*uuids: str) -> str:
    return json.dumps({"results": [{"file_uuid": u} for u in uuids], "total_results": len(uuids)})


def test_the_new_file_found_by_its_own_word_passes(tmp_path):
    out = _run(
        tmp_path,
        f'us_assert_file_searchable "NEW content searchable" {_FID}',
        **{"segments.json": _SEGMENTS, "search.json": _search(_OLD, _FID)},
    )
    assert out.startswith("ROW|PASS|NEW content searchable|"), out
    assert (tmp_path / "searched").read_text(encoding="utf-8").split() == ["quarterly"]


def test_hits_from_pre_upgrade_content_only_fail(tmp_path):
    """The old check passed here: one hit, but not the new file."""
    out = _run(
        tmp_path,
        f'us_assert_file_searchable "NEW content searchable" {_FID}',
        **{"segments.json": _SEGMENTS, "search.json": _search(_OLD)},
    )
    assert out.startswith("ROW|FAIL|NEW content searchable|"), out


def test_a_transcript_with_no_word_to_search_fails(tmp_path):
    out = _run(
        tmp_path,
        f'us_assert_file_searchable "NEW content searchable" {_FID}',
        **{"segments.json": json.dumps([{"text": "ok"}]), "search.json": _search(_FID)},
    )
    assert out.startswith("ROW|FAIL|"), out


def _aliases(**pairs: str) -> str:
    return json.dumps([{"alias": a, "index": i} for a, i in pairs.items()])


def test_both_aliases_on_one_versioned_index_pass_and_the_task_was_sent(tmp_path):
    good = _aliases(
        transcript_chunks="transcript_chunks_v6_0001", transcript_search="transcript_chunks_v6_0001"
    )
    out = _run(tmp_path, "us_assert_chunk_index_migrated", **{"aliases.json": good})
    assert out.startswith("ROW|PASS|the legacy chunk index is behind both aliases"), out
    sent = (tmp_path / "docker.log").read_text(encoding="utf-8")
    assert "exec -w /app c-backend python -c" in sent and "maintain_chunk_index_task" in sent, sent


@pytest.mark.parametrize(
    "aliases",
    [
        # The legacy state: transcript_chunks is a concrete index, only the read alias exists.
        json.dumps([{"alias": "transcript_search", "index": "transcript_chunks"}]),
        json.dumps([]),
        json.dumps(
            [
                {"alias": "transcript_chunks", "index": "transcript_chunks_v6_0001"},
                {"alias": "transcript_search", "index": "transcript_chunks_v6_0002"},
            ]
        ),
        "not json",
    ],
)
def test_anything_short_of_the_migrated_topology_fails(tmp_path, aliases):
    out = _run(tmp_path, "us_assert_chunk_index_migrated", **{"aliases.json": aliases})
    assert out.startswith("ROW|FAIL|the legacy chunk index is behind both aliases"), out


def test_the_driver_wires_both_checks():
    text = (_RT / "lib" / "upgrade-phases-assert.sh").read_text(encoding="utf-8")
    p11 = text[
        text.index("phase_11_new_data_post_upgrade() {") : text.index(
            "phase_11b_feature_checks() {"
        )
    ]
    p11b = text[
        text.index("phase_11b_feature_checks() {") : text.index(
            "phase_12_assert_rollback_precondition() {"
        )
    ]
    assert (
        'us_assert_file_searchable "NEW content indexed and searchable post-upgrade" "$fid"' in p11
    )
    assert 'ac_search "the"' not in p11
    assert "us_assert_chunk_index_migrated" in p11b
