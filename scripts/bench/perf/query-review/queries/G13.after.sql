-- G13 after: NOT EXISTS (anti-join), the proposed rewrite.
SELECT t.id FROM tag AS t
WHERE NOT EXISTS (
    SELECT 1 FROM file_tag AS ft
    WHERE ft.tag_id = t.id
);
