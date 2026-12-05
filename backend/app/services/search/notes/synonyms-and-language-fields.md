# Synonyms and language fields (#1076 SQ-L)

## Synonyms: one list for the instance, off by default, no reindex per edit

- **Mechanism** (OpenSearch docs, Refresh Search Analyzer, https://docs.opensearch.org/latest/im-plugin/refresh-analyzer/
  and the `synonym_graph` page): a filter with `updateable: true` reads `synonyms_path` (relative to
  the node's `config` dir) and `POST /_plugins/_refresh_search_analyzers/<index>` reloads it on a live
  index. An updatable filter is legal only in a SEARCH analyzer. `content.syn` indexes with `standard`
  and searches with `syn_search` (`lowercase`, `syn_graph`): `synonym_analysis.py`. It rides mapping
  step 5, so the copy rebuild that carries the SQ-M bundle also carries it.
- **State:** one `SystemSettings` JSON value `search.synonyms` = `{"enabled", "rules"}`; absent = OFF.
  Rules are Solr format, bounded (2,000 rules, 200 chars, 10 terms; `core/constants.py`) and validated by
  `synonym_rules.py`. The file name is a constant: no admin-supplied path exists, so no traversal.
- **Apply order** (`synonyms.apply_state`): validate, write the file atomically, reload, THEN save. A
  failed reload restores the previous file and saves nothing. No DB session is held across the file
  write and the OpenSearch call. An off or empty list renders only a placeholder rule (OpenSearch will
  not build a filter from an empty file).
- **Querying:** `field_options.resolve_field_options` adds `content.syn^2` only when synonyms are on AND
  at least one rule exists. The settings read goes through the in-process settings cache, so another
  process sees an edit within `SETTINGS_CACHE_TTL`.
- **Deployment cost, the thing to know:** the file lives on the OpenSearch node. `docker-compose.yml`
  mounts `${SEARCH_SYNONYMS_HOST_DIR:-${MODEL_CACHE_DIR}/opensearch-synonyms}` read-only at
  `config/analysis` in OpenSearch and read-write at `/search-synonyms` in `backend`. An index naming a
  missing file cannot be created (`400 Failed to build analyzers: [syn_search]`), and only the backend
  mounts the directory, so the backend writes the placeholder file **at startup** (`main.py`, before
  `ensure_indices_exist`); `create_versioned_index` calls `ensure_synonym_file()` again. A process without
  the mount (a Celery worker indexing the first transcript, a test runner) can still be the first to
  create the index: when OpenSearch rejects the synonym analyzer, `create_versioned_index` retries with
  `synonym_analysis.without_synonym_analyzer(body)` and logs a WARNING, so indexing never fails over an
  optional feature; that index then answers `search.synonyms.needs_rebuild` until its copy rebuild.
  Every installer creates the host directory (`test_synonyms_dir_provisioned_by_every_installer.py`);
  `tests/integration/test_chunk_index_create_from_scratch_opensearch.py` asks the stack under test
  whether it provisioned the file. A managed domain (`OPENSEARCH_AUTH=sigv4`) has no such file: no filter is added, the API answers 409
  `search.synonyms.unsupported`, the UI says so. Multi-node clusters need the file on every node.
- **Not offered:** per-tenant synonyms (an index analyzer is per index), a file upload, multi-word
  synonym highlighting (a synonym hit has no `<mark>`; SQ-H owns highlights).
- **`--fresh` isolation:** a fresh stack gets `.fresh/<name>/opensearch-synonyms`, created with
  `$CONTAINER_UID_GID` before compose runs, plus an overlay `.fresh/<name>/synonyms.yml` that replaces
  both mounts. The overlay joins `start`'s chain and `fresh_compose_chain`, which every other fresh
  command (stop, status, restart-*, restart-db, logs, shell) builds its chain from, so none can reach
  compose with the default directory. `fresh-destroy` removes both (`scripts/lib/fresh-synonyms.sh`,
  `test_fresh_synonyms_dir_isolation.py`). `reset`/`rebuild-*` do not act on `--fresh` at all.

## Language fields

- `language_fields.SEARCH_LANGUAGE_FIELDS` is the one definition (mapping, ingest script, query).
- The query adds `content_<lang>^3` for the languages the CALLER'S visible corpus holds: one `terms`
  aggregation on `language` under the search's own filters (`field_options.py`), cached per
  (filters, corpus version). `chat.retrieval_cache.corpus_version` is the invalidation signal, the TTL
  is only the backstop for a Redis outage. An aggregation failure searches `content` only and is logged.
- A `language` filter (the `lang:` operator or the parameter) names its own field with no aggregation.
- Not yet: highlighting on `content_<lang>` (the synthetic-snippet fallback covers the snippet).
- Measurement: SQ-E gate on MIRACL-es, Mr. TyDi, CIRAL with the `content_es` arm against #506's
  `miracl-es-bm25-default-506` and `miracl-es-bm25-nostem-506` controls. Pending the wave.
