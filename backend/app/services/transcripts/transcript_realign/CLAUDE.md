# services/transcripts/transcript_realign — word timings of an edited segment (E-2)

A segment text edit clears `words` (they describe the old text). `api/endpoints/files/crud.py::publish_text_edit_followups` then queues
`realign_edited_segment` (`app/tasks/transcripts/segment_realign_task.py`, **cpu** queue), which asks the engine's `MediaService.Align`
(feature `media.align`, `engine_client/align.py`) to force-align the new text over the segment's span.

- `None` = cleared and undecided; `[]` (`realign.NOT_REALIGNED`) = re-alignment was ruled out or failed, reason logged.
  Ruled out: alignment off for the language (`engine.forced_alignment_languages`), an engine without `media.align`, engine
  words that do not cover the text (`strict_word_offsets`) or fall outside the span, retries spent. Both read as "no timings"
  to `spans.strict_word_offsets`, so media redaction never mutes on a guess.
- `repository.write_words` writes only while `text` is unchanged and `words IS NULL`: a late task never overwrites a newer edit.
- The engine serves `MediaService.Align` when an alignment model is loaded (`engine/crates/ot-engine-server/src/grpc/media.rs`): it
  decodes only the span and re-times the text with the model the jobs share. A language with no model answers
  `FAILED_PRECONDITION` / `MODEL_NOT_SERVED`, audio that cannot be aligned to the text `INVALID_ARGUMENT`: both end `[]` at once
  (a retry cannot change them); any other precondition failure (revision) propagates to the operator.
