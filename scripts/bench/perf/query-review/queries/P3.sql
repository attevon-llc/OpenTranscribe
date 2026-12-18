-- P3 / #1328: the privacy scope pre-query. The inner subquery matches the v458 partial index
-- (ix_speaker_machine_identity_media_file) predicate. Measure with and without that index.
SELECT DISTINCT
    m.user_id,
    m.organization_id
FROM media_file AS m
WHERE
    m.id IN (
        SELECT mf.id FROM media_file AS mf
        WHERE mf.user_id = (
            SELECT u.id FROM "user" AS u
            WHERE u.email = 'perf-2@loadtest.invalid'
        )
    )
    AND m.id IN (
        SELECT s.media_file_id FROM speaker AS s
        WHERE s.identity_source IN ('voiceprint', 'voiceprint_link')
    );
