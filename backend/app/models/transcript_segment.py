"""``TranscriptSegment``: one utterance of a file's transcript."""

import uuid as uuid_pkg
from typing import TYPE_CHECKING
from typing import Any

from sqlalchemy import Boolean
from sqlalchemy import Float
from sqlalchemy import ForeignKey
from sqlalchemy import Index
from sqlalchemy import Integer
from sqlalchemy import Text

# ``TranscriptSegment`` declares a column literally named ``text``, which shadows
# ``sqlalchemy.text`` inside that class body. The alias is the only way to reach
# the SQL construct from there.
from sqlalchemy import text as sa_text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped
from sqlalchemy.orm import mapped_column
from sqlalchemy.orm import relationship

from app.db.base import Base
from app.utils.uuid7 import uuid7

if TYPE_CHECKING:
    from app.models.media import MediaFile
    from app.models.speaker import Speaker


class TranscriptSegment(Base):
    """One utterance of a file's transcript: its span, speaker, text and word timings."""

    __tablename__ = "transcript_segment"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    uuid: Mapped[uuid_pkg.UUID] = mapped_column(
        UUID(as_uuid=True), unique=True, nullable=False, default=uuid7, index=True
    )
    media_file_id: Mapped[int] = mapped_column(Integer, ForeignKey("media_file.id"), nullable=False)
    speaker_id: Mapped[int | None] = mapped_column(Integer, ForeignKey("speaker.id"), nullable=True)
    start_time: Mapped[float] = mapped_column(Float, nullable=False)  # Start time in seconds
    end_time: Mapped[float] = mapped_column(Float, nullable=False)  # End time in seconds
    text: Mapped[str] = mapped_column(Text, nullable=False)
    is_overlap: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False
    )  # From overlapping speech separation
    overlap_group_id: Mapped[uuid_pkg.UUID | None] = mapped_column(
        UUID(as_uuid=True), nullable=True, index=True
    )  # Groups overlapping segments together
    overlap_confidence: Mapped[float | None] = mapped_column(
        Float, nullable=True
    )  # Confidence of overlap detection
    words: Mapped[list | None] = mapped_column(
        JSONB, nullable=True
    )  # Word-level timestamps: [{"word": "...", "start": 0.1, "end": 0.25, "score": 0.95}]
    confidence: Mapped[float | None] = mapped_column(
        Float, nullable=True
    )  # ASR confidence score (0.0–1.0)
    # Content redaction: cached detection spans (original text is never modified).
    # Each span is an object: char_start and char_end (int), word_start and word_end (int or
    # null), category (pii, toxicity, profanity or custom), entity_type (NAME, EMAIL, ...),
    # detector (presidio, gliner, toxicity, wordlist or llm) and confidence (float).
    redactions: Mapped[list | None] = mapped_column(JSONB, nullable=True)
    # Segment-level toxicity scores (no char span): {"toxic": 0.91, "insult": 0.81, ...}
    toxicity: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)

    # UNIQUE (media_file_id, start_time, end_time, md5(text)) — one utterance per
    # (file, span, content). ``v071`` created it as a real UNIQUE constraint;
    # ``v353`` replaced it with this functional unique index because btree's
    # 2704-byte key limit broke on seven-minute monologues. That history is why it
    # is declarable ONLY as an ``Index`` over a ``text()`` expression, never as a
    # ``UniqueConstraint``, and why ``app/db/schema_detect/legacy.py``'s v071/v073
    # detection arms probe ``pg_constraint`` for it and correctly find nothing.
    #
    # ASR never collides on it — one segment per detected utterance, timings
    # float-distinct. A turn-per-segment corpus collides immediately (two speakers
    # both saying "Yeah ." over each other get the same span from the reference),
    # and because it surfaces as ``IntegrityError`` the whole transaction aborts.
    __table_args__ = (
        Index(
            "uq_transcript_segment_content",
            "media_file_id",
            "start_time",
            "end_time",
            sa_text("md5(text)"),  # sa_text: this class has a column named `text`
            unique=True,
        ),
    )

    # Relationships
    media_file: Mapped["MediaFile"] = relationship(
        "MediaFile", back_populates="transcript_segments"
    )
    speaker: Mapped["Speaker | None"] = relationship(
        "Speaker", back_populates="transcript_segments"
    )
