# Who may read a chunk, and trash/quarantine as an index field

## Who may read a chunk: `access_filter_clause` (#1275)

Every transcript-plane reader builds its ACL term through `search/access_filter.access_filter_clause`
(`_build_filters`, the autocomplete and facet readers, chat aggregation). The clause is
`accessible_user_ids ∋ me` **or**, inside an organization, `collection_ids` ∈ the organization
collections the caller is a member of and may see (`collection_visibility.org_readable_collection_ids`,
one Postgres read per request, capped at `MAX_VISIBLE_COLLECTION_TERMS` = 10 000, above which it
falls back to the per-file term and logs a WARNING). It is a query-time arm on purpose: joining or
leaving an organization or switching a collection to restricted needs no reindex. What it does need
is a fresh `collection_ids` on the chunks, so `update_file_access_index` rewrites it together with
`accessible_user_ids`, and every add to / removal from an organization collection (and auto-label)
dispatches it. A bare `{"terms": {"accessible_user_ids": ...}}` in a new reader hides files the rest
of the app lets the caller open. Autocomplete and did-you-mean reuse that scope (never the completion suggester; did-you-mean's `collate` must carry it, or other tenants' words leak): `notes/assistance.md`.

## Trash and quarantine are an index field, not an exclusion list (#1101, #1253)

A trashed or taken-down file keeps its documents. Every per-file document (chunks, digests,
summary leaves, the legacy `transcripts` doc, per-file voiceprints) carries `availability`
(`services/search/availability_field.py`: `available` | `quarantined` | `trashed`, keyword; a file in both states
reads `trashed`, the state with no exemption). Readers exclude with `must_not terms availability`,
never a positive term: documents written before the field existed have no value and must stay
visible. `access_filter_clause` ANDs it into the ACL, so every chunk-plane reader gets it; its
`include_quarantined` is the review exemption, passed only from
`file_availability.unavailable_list_exempt(bypass)` (search hits, counts, facets, suggestions,
summary plane, gallery transcript filter). Chat never passes it. Every speaker kNN body calls
`availability_field.exclude_unavailable_clause()` with no exemption
(`tests/unit/tooling/test_knn_bodies_exclude_unavailable.py` guards new ones): matching and suggestions
are not review surfaces. Writers stamp the value from the row
(`file_availability.index_availability`; `tests/unit/opensearch_service/test_index_writers_stamp_availability.py`),
and `trash_service` / `takedown_service` rewrite it in place through
`availability_stamp.restamp` (update_by_query, `refresh=True`, value read from the row); a
failure converges via `search.availability_reconcile` (dispatched on failure, once per boot, and
by beat every 15 minutes; the unscoped run stamps every trashed and quarantined file, which is
what stamps takedowns older than the field). Mapping: `indices.ensure_availability_mapping` on every index at startup and in `stamp_files` BEFORE the first write (a write to an unmapped field maps it as `text` for good; see its docstring), no reindex. Never
reintroduce a Postgres-resolved `must_not terms file_uuid` list for either state: it grows until
it cannot be sent, and it cannot reach the kNN reads. The Postgres post-filter
(`unavailable_among`) stays as the belt for result lists while the stamp converges.
