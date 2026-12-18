# Chat: scope, prompt layers, projects, setting layers

`context_resolver.py` expands collections and tags relationally, then passes an
explicit uuid list to retrieval. The index carries denormalized
`collection_ids` / `tags` / `accessible_user_ids`, but those can lag a share
change or a quarantine flag by a reindex. Resolving relationally means an
unshared or quarantined file cannot reach a prompt through a stale document.

⚠️ **That still leaves the exact-query retrieval cache** (`retrieval_cache.py`)
as a second surface a revoked share can leak through: its key is scope-aware
but deliberately ACL-blind (see that module's docstring), so a chat query
cached while a file was shared would otherwise keep serving it after the share
was revoked, for up to the cache TTL. `tasks.search_indexing_task
.update_file_access_index` — the one place that rewrites
`accessible_user_ids` for a collection-share grant/revocation or group-
membership change — now calls `bump_corpus_version()` unconditionally after
its `update_by_query` loop completes, which the cache key already folds in.
An endpoint-side synchronous bump was considered and rejected: the endpoints
dispatch that task with `.delay()`, so bumping from the endpoint races the
in-flight ACL rewrite and can re-cache the still-stale (revoked) result under
the new version for a fresh TTL.

An empty resolved scope means **match nothing**, not match everything —
`retrieve_chunks` returns `[]` for `file_uuids == []` and `None` means
"all accessible". Getting that backwards leaks the whole library.

**All three axes resolve against ACCESSIBLE files, not owned ones.** Explicit
files go through the accessible-files subquery (the rule `get_file_by_uuid_with_permission`
applies to one file, in ONE statement for every pick: `scope_queries.explicit_file_uuids`),
collections through
`PermissionService.get_accessible_collection_ids`, and tags through
`get_accessible_file_ids_subquery` — the same sharing rule
`services/tag_scope.py:get_accessible_file_ids_subquery` uses. Tags were owner-only until #385, so
scoping a chat by a tag spanning shared recordings silently dropped them and the
model answered confidently from the remainder. Don't write a fourth sharing rule
here; if an axis needs one, it is already wrong. Tag names are unique **per
owner**, so matching by name deliberately spans every user's tag row — that is
what lets a sharee's `atlas` scope reach the owner's atlas-tagged recording.
**None of the three axes has an admin bypass** — collections and explicit files never
did (`_resolve_explicit_files`/`_resolve_collections`), and tags never did either: a uuid
is a deliberate pick, a tag name is a wide net, and a tenant-wide one would resolve tags
the admin's own picker never shows them. (An earlier revision of this note said "unlike
collections", which was already false the day it was amended for #385 — check the code,
not this sentence, before repeating the claim.) Quarantine visibility follows the same
rule: `scope_queries._visible_files` excludes a quarantined file for every caller, admin included
— chat is a retrieval surface, not the admin review one (`GET /admin/files/quarantined`).

## Prompt assembly is concatenation-only

Never `str.format` / `Template` / f-string over chunk content or user text. A
transcript containing `{evil}` would raise or interpolate. `prompting.py` and
`prompt_blocks.py` (sanitisers: `prompt_sanitize.py`) concatenate, defuse `<excerpt` / `</excerpt` sequences in chunk text, and puts
an immutable base rule above every user-supplied layer stating that excerpt
content is data and never instructions.

The **four** prompt layers are ordered and additive (issue #360):

```text
base rules (code) → user default → project → conversation
```

`UserSetting chat.system_prompt` is layer 2, `ChatProject.system_prompt` layer 3,
`conversation.settings["system_prompt"]` layer 4. Every non-empty layer is
appended inside one delimited preferences block; **no layer can displace the base
rules.**

Additive, not most-specific-wins — the conversation layer used to REPLACE the
user default, which is wrong once projects exist: "answer concisely" (user) and
"their product is called Atlas" (project) are both true at once, and a project
prompt silently discarding an account preference is a trap. Each layer is capped
at `_MAX_SYSTEM_PROMPT_CHARS` and the joined block again at
`_MAX_COMBINED_PROMPT_CHARS`, so three maxed-out layers cannot crowd out the
excerpts.

## Projects (issue #360)

`chat_project` groups conversations and pins a default scope + prompt layer that
they inherit. `chat_conversation.project_id` is NULLABLE — every pre-v376
conversation is simply ungrouped — and the FK is **ON DELETE SET NULL, not
CASCADE**: deleting a project must never destroy the threads inside it.

`common.resolve_effective_scope()` decides what a turn retrieves against:
the conversation's own pinned recordings, else the project's, else empty.

**The trap it exists to avoid:** an EMPTY scope means "all accessible", while an
explicitly-resolved-but-empty file list means "match nothing". A project that
pins no recordings must therefore leave the scope *empty* rather than substitute
an empty `file_uuids` list — do the latter and every answer in that project
reports no relevant excerpts. `tests/unit/chat/test_chat_project_scope.py` pins it.
Speakers are a separate axis and survive inheriting the project's recordings.

## Per-request setting layers

Three narrowing passes, each of which can only ever TIGHTEN:

```text
admin (get_chat_settings) → tenant (apply_tenant_limits) → user (apply_user_preferences)
```

`apply_user_preferences` runs LAST so a user preference narrows an
already-narrowed value and cannot widen it back out. Reranking is one-way: a
user may turn it off, but `True` cannot enable it when the admin has it off,
because the cross-encoder may not be installed on that deployment.

`resolve_answer_tokens` (in `prompt_budget.py`) does the same for the reply budget and
is resolved **before** `build_messages`, which reserves context for the answer —
raising `max_tokens` afterwards would let prompt + answer overrun the window.
`GET /api/chat/answer-budget` exposes the same function's result (default and ceiling) for
the chat settings panel, so the UI never shows a budget the turn does not use.
`llm.user_context_window` is already the measured-narrowed value by the time chat sees it
(issue #833, `app/services/CLAUDE.md`), so nothing on the chat path should re-consult the
measurement separately.

## The excerpt budget is a hard ceiling, and citations follow it
