-- P9: cluster stats / list counts, the repeated scans per request as separate statements.
SELECT
    (
        SELECT count(*) FROM speaker_cluster AS c
        WHERE c.user_id = (
            SELECT u.id FROM "user" AS u
            WHERE u.email = 'perf-3@loadtest.invalid'
        )
    ) AS clusters,
    (
        SELECT count(*) FROM speaker AS s
        WHERE s.user_id = (
            SELECT u.id FROM "user" AS u
            WHERE u.email = 'perf-3@loadtest.invalid'
        ) AND s.verified IS FALSE
    ) AS unverified,
    (
        SELECT max(c.updated_at) FROM speaker_cluster AS c
        WHERE c.user_id = (
            SELECT u.id FROM "user" AS u
            WHERE u.email = 'perf-3@loadtest.invalid'
        )
    ) AS newest;
