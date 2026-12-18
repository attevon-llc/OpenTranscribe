-- Control (P11): identity history served by ix_speaker_identity_event_speaker_created.
SELECT
    id,
    speaker_id,
    created_at
FROM speaker_identity_event
WHERE speaker_id = (SELECT min(sp.id) FROM speaker AS sp)
ORDER BY created_at DESC, id DESC LIMIT 50;
