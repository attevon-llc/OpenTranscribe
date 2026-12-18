"""Word-level diarization reference export for pipeline benchmarking."""

import json
import logging
from pathlib import Path
from typing import Any

from sqlalchemy.orm import Session

from app.services.files.file_route_queries import list_file_speakers
from app.services.files.file_route_queries import list_ordered_segments

logger = logging.getLogger(__name__)


def export_word_reference(
    db: Session,
    file_id: int,
    out_words_json: str,
    out_rttm: str | None = None,
) -> dict[str, Any]:
    """Export a word-level diarization REFERENCE from a hand-corrected transcript (issue #193).

    Each word inherits its (human-corrected) segment speaker, producing the parallel
    word inventory used by WSER plus an optional RTTM for DER. Run in-container with a DB
    session — the word JSONB is not exposed via the API. Words without start/end are
    dropped (they cannot be timed against the diarization).

    Args:
        db: SQLAlchemy session.
        file_id: Internal media file id.
        out_words_json: Path for ``reference.words.json`` (``[{start,end,word,speaker}]``).
        out_rttm: Optional path for ``reference.rttm`` (same-speaker words collapsed).

    Returns:
        Dict with ``word_count``, ``speaker_count``, and the written paths.
    """
    from app.services.transcription.rttm import words_to_rttm

    segments = list_ordered_segments(db, file_id)
    speakers = list_file_speakers(db, file_id)
    speaker_map: dict[int | None, str] = {s.id: (s.display_name or s.name) for s in speakers}

    words: list[dict] = []
    for seg in segments:
        spk = speaker_map.get(seg.speaker_id, "UNKNOWN")
        for w in seg.words or []:
            if w.get("start") is None or w.get("end") is None:
                continue
            words.append(
                {
                    "start": float(w["start"]),
                    "end": float(w["end"]),
                    "word": w.get("word", ""),
                    "speaker": spk,
                }
            )

    with Path(out_words_json).open("w") as f:
        json.dump(words, f, indent=2)

    uri = f"file_{file_id}"
    if out_rttm:
        with Path(out_rttm).open("w") as f:
            f.write(words_to_rttm(words, uri=uri))

    n_speakers = len({w["speaker"] for w in words})
    logger.info(
        "Exported word reference for file_id=%d: %d words, %d speakers -> %s",
        file_id,
        len(words),
        n_speakers,
        out_words_json,
    )
    return {
        "word_count": len(words),
        "speaker_count": n_speakers,
        "words_json": out_words_json,
        "rttm": out_rttm,
    }
