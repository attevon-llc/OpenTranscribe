-- G8: held_count in /files/metadata-filters (EXISTS under OR inside an aggregate FILTER).
SELECT
    count(
        m.id) FILTER (
        WHERE m.legal_hold IS TRUE
        OR EXISTS (
            SELECT 1 FROM content_hold_file AS f INNER JOIN content_hold AS h ON f.hold_id = h.id
            WHERE f.media_file_id = m.id AND h.released_at IS NULL
        )
    ) AS held_count,
    count(m.id) AS total
FROM media_file AS m
WHERE m.user_id = (
    SELECT u.id FROM "user" AS u
    WHERE u.email = 'perf-2@loadtest.invalid'
) AND m.deleted_at IS NULL;
