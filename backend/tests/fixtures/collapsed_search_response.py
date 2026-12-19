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
