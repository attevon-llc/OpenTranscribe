-- P8: cluster inbox page (services/clustering/verification.py): unverified, unprofiled
-- speakers of a user, outer join cluster, sorted by member_count then confidence.
SELECT
    s.id,
    c.member_count,
    s.confidence
FROM speaker AS s
LEFT JOIN speaker_cluster_member AS cm ON s.id = cm.speaker_id
LEFT JOIN speaker_cluster AS c ON cm.cluster_id = c.id
WHERE
    s.user_id = (
        SELECT u.id FROM "user" AS u
        WHERE u.email = 'perf-2@loadtest.invalid'
    )
    AND s.verified IS FALSE AND s.profile_id IS NULL
ORDER BY c.member_count DESC NULLS LAST, s.confidence ASC, s.created_at DESC
LIMIT 20 OFFSET 0;
