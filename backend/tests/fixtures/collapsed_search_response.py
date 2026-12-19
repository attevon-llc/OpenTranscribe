"""A one-file collapsed OpenSearch response, for the semantic-confidence tests."""

from __future__ import annotations


def collapsed_response(score: float) -> dict:
    """A one-file collapsed response whose single inner hit is semantic-only.

    No ``highlight`` on the inner hit and an empty query mean ``_process_inner_hits`` records
    ``keyword_count == 0`` — the ``is_semantic_only`` branch under test — regardless of which
    OpenSearch body actually produced the score.
    """
    return {
        "hits": {
            "hits": [
                {
                    "_score": score,
                    "_source": {
                        "file_uuid": "file-under-test",
                        "file_id": 1,
                        "title": "Quarterly planning",
                        "speakers": [],
                        "tags": [],
                        "language": "en",
                        "content_type": "audio/wav",
                    },
                    "inner_hits": {
                        "segments": {
                            "hits": {
                                "total": {"value": 1},
                                "hits": [
                                    {
                                        "_score": score,
                                        "_source": {
                                            "content": "we should revisit the roadmap",
                                            "speaker": "SPEAKER_00",
                                            "start_time": 0.0,
                                            "end_time": 3.0,
                                            "chunk_index": 0,
                                        },
                                    }
                                ],
                            }
                        }
                    },
                }
            ]
        }
    }


def bucket_and_phase2(score: float) -> tuple[dict, dict]:
    """A Phase-1 bucket plus the Phase-2 lookup entry for the same file, semantic-only."""
    bucket = {
        "key": "file-under-test",
        "title_kw": {"buckets": [{"key": "Quarterly planning"}]},
        "language_kw": {"buckets": [{"key": "en"}]},
        "content_type_kw": {"buckets": [{"key": "audio/wav"}]},
        "speakers_kw": {"buckets": []},
        "tags_kw": {"buckets": []},
        "max_duration": {"value": 60.0},
        "max_file_size": {"value": 1024},
        "max_upload_time": {"value_as_string": "2026-01-01T00:00:00Z"},
        "min_file_id": {"value": 1},
    }
    phase2 = {
        "occurrences": [object()],
        "title_highlighted": "",
        "match_sources": [],
        "keyword_count": 0,
        "semantic_count": 1,
        "best_score": score,
    }
    return bucket, phase2
