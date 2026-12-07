# services/transcript_realign — word timings of an edited segment (E-2)

A segment text edit clears `words` (they describe the old text). `files/crud.publish_text_edit_followups` then queues
`realign_edited_segment` (`app/tasks/segment_realign_task.py`, **cpu** queue), which asks the engine's `Media.Align`
(feature `media.align`, `engine_client/align.py`) to force-align the new text over the segment's span.

- `None` = cleared and undecided; `[]` (`realign.NOT_REALIGNED`) = re-alignment was ruled out or failed, reason logged.
  Ruled out: alignment off for the language (`engine.forced_alignment_languages`), an engine without `media.align`, engine
  words that do not cover the text (`strict_word_offsets`) or fall outside the span, retries spent. Both read as "no timings"
  to `spans.strict_word_offsets`, so media redaction never mutes on a guess.
- `repository.write_words` writes only while `text` is unchanged and `words IS NULL`: a late task never overwrites a newer edit.
- The engine handler for `Media.Align` is not implemented yet: until it is, the engine does not advertise `media.align`
  and every edited segment ends `[]`.
