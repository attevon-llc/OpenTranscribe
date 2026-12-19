---
title: "Embedding spaces and model moves"
description: Serve several embedding models, give each tenant its own, and move a tenant between them with a rollback window
sidebar_label: "Embedding Spaces and Model Moves"
---
![/settings > Data & Storage > Search & Indexing: Served models and Spaces panels](/img/screenshots/settings/settings-search-spaces.png)

Semantic search compares vectors, and vectors from two different embedding models cannot be
compared. OpenTranscribe therefore keeps the vectors of one model together in a **space**, and a
tenant (the personal scope, or one organization) reads and writes exactly one space. Changing a
tenant's model is a **move**: its documents are re-embedded into the new space while search keeps
answering from the old one, then the tenant is switched over in one step. A finished move can be
rolled back for a retention window.

This page is the operator's view. The setup of the default model and the provider switch is in
[Neural search setup](../configuration/neural-search-setup.md); running the embedding servers is in
[TEI embedding server](./embeddings-server.md).

:::warning[Moves need the remote provider]
Every move, and every rollback, is refused unless `SEARCH_EMBEDDING_PROVIDER=remote`
("Per-tenant embedding models need `SEARCH_EMBEDDING_PROVIDER=remote`."). With the legacy
`opensearch` provider (a choice, or an upgraded install until the engine's parity check accepts) the deployment has one space and the model is whatever OpenSearch serves.
The Settings page says so in a banner above the model screens.
:::

## What the words mean

| Term | Meaning |
|---|---|
| **Served model** | A model that a configured embedding server answers for now. Each URL in `SEARCH_EMBEDDING_REMOTE_URLS` is asked what it serves (`GET /v1/models`, else `GET /info` for text-embeddings-inference). Servers that serve exactly the same model are replicas and share the load. |
| **Fingerprint** | The hash of what makes two vectors comparable: model, revision, window, vector width, precision and tokenizer. A model must have this exact fingerprint to count as serving a space. |
| **Space** | One index family that holds the vectors of one fingerprint. Many tenants can share a space. A space is `building`, `live`, `retiring` or `retired`. |
| **Tenant** | The personal scope (files without an organization) or one organization. Each has exactly one space. |
| **Move** | A run of kind *tenant move*: copy the tenant's documents into the target space, verify, switch over. |
| **Retention window** | The time after a move during which the tenant's old documents are kept so the move can be rolled back. |

There is one space per model fingerprint, and at most `SEARCH_EMBEDDING_MAX_SPACES` (default 3)
live spaces. A move to a model that would need a fourth is refused.

## Where it is in the product

**Platform administrator.** Settings, Data & Storage, **Search & Indexing** shows five panels:

| Panel | Shows |
|---|---|
| **Served models** | Every model a server answers for: dimensions, precision, number of servers, tenants using it, memory, fingerprint. A model that any tenant uses must stay running. |
| **Spaces** | Each space with its state, health (**Serving**, **Model not served**, **No recorded identity**), tenants, document count and size, and how many of the allowed live spaces are in use. |
| **Personal scope model** | Moves the personal scope to another served model. |
| **Models organizations may choose** | The allow-list (below). |
| **Runs** | Every rebuild, copy and tenant move, newest first, with **Cancel move** and **Roll back**. |

Changing these screens needs deployment scope: on a deployment that hosts several organizations
that is a super admin. The routes are refused under a support-access grant.

**Organization administrator.** A **Search model** card in the organization settings shows the
current model, the models the platform allows, the share of files that are not English, an
estimate (all of the organization's files are re-embedded), the run status and a rollback. It is
only there when the `search.model_choice` capability is on (off by default) and the person is an
organization administrator; a platform administrator does not get it by being one. The community
edition has no organizations, so it has no card.

The language suggestion quotes committed benchmark numbers (MIRACL-es, nDCG@10: 0.657 for
`all-MiniLM-L6-v2`, 0.762 for `paraphrase-multilingual-MiniLM-L12-v2`), never a measurement of the
organization's own files. It appears once at least 20 % of the files with a known language are not
English and the current model is not multilingual.

## The allow-list

Organization administrators can only pick from the platform allow-list, and only models that a
server also serves. The platform administrator edits the list under **Models organizations may
choose**; a name outside the model catalog is refused.

Until a list has been saved, organizations are offered only the personal scope's current model:
nothing reaches another model until you allow it. The personal scope itself is not limited by the
list.

## Serving more than one model

Start one text-embeddings-inference container per model, each in its own slot (`a`, `b`, `c`):

```bash
./opentr.sh start dev --with-embeddings=a,b
```

and keep `SEARCH_EMBEDDING_PROVIDER=remote`. Slots, pinned models and the per-slot budget check are
in [TEI embedding server](./embeddings-server.md). A model only counts as served when its
fingerprint matches the one the move names, so a different revision or precision of the same model
is a different space.

If a space's model stops being served, or an index has no recorded identity, that space's semantic
leg is switched off and its tenants get keyword results (the **Health** column says why). A space is
never queried with a different model.

## Moving a tenant

A move is refused, with a fixed sentence and HTTP 409, when:

| Refusal | Cause |
|---|---|
| not in the catalog / not on the allow-list / not served | the model is unknown, not allowed for this tenant, or no server serves it |
| too many spaces | another space would exceed `SEARCH_EMBEDDING_MAX_SPACES` |
| provider is not remote | `SEARCH_EMBEDDING_PROVIDER` is not `remote` |
| same model | the tenant already uses that model |
| a move is open | the tenant already has a move running or inside its retention window |
| a rebuild or move is in progress | only one runs at a time across the deployment |
| disk | the copy of the tenant's documents would push the OpenSearch disk past its high watermark |

Otherwise the move is queued and runs in the background:

1. **Create** the target space's index family if no tenant uses that model yet.
2. **Copy** the tenant's completed files in batches, embedding with the target model. The tenant
   keeps reading and writing its old space meanwhile, so nothing is ever empty or mixed.
3. **Catch up and verify.** Files written during the copy are copied again, then the tenant's
   document counts and access data are compared between the two spaces.
4. **Switch over.** The tenant's space is changed in one database step. About a minute later a last
   pass collects writes that were in flight at that moment.
5. **Retain.** The tenant's documents stay in the old space for
   `SEARCH_INDEX_ROLLBACK_RETENTION_HOURS` (default 168, seven days). Access changes, renames and
   erasures reach both copies in that time.
6. **Retire.** When the window ends, the hourly maintenance deletes the tenant's documents from the
   old space, checks that none remain, and records the number deleted in the audit log. A space
   that no tenant and no other retained copy uses is deleted with them. The original index family
   is never deleted.

A move that fails verification before the switch is abandoned: the tenant stays on its old space
and the copy is removed. A worker that dies mid-move is picked up again by the hourly maintenance.

A legal hold does not stop a move: the documents of a held file are derived copies of its frozen
record, and they are copied into the new space like any other, so a held file stays searchable.

## Cancel and roll back

- **Cancel** is possible only while a move is still building. The copy in the target space is
  removed and the tenant never leaves its space.
- **Roll back** is possible only for a finished move inside its window. Files written to the new
  space since the switch are embedded again with the old model, checked, and the tenant switches
  back; the copy in the moved-to space is then removed. It needs the old model to be served and the
  remote provider, and is refused otherwise ("The previous embedding model is no longer served, so
  it cannot be restored."). So do not stop a model's server while a move onto another model is
  still inside its window.

The Runs panel shows when the rollback window ends.

## Limits to know about

- **Moves need the remote provider** (above). There is no in-place model change from the Settings
  page under the default provider. A whole-deployment rebuild with another model is still an
  administrator API call (`POST /api/search/rebuild` with `model_name`).
- **The memory budget is not measured yet.** The **Memory** column of the Served models panel reads
  *Not measured yet* because the model catalog carries no measured RAM or VRAM. The budget check
  that `opentr.sh` runs before starting slots uses estimates (1024 MB RAM plus 256 MB overhead per
  CPU slot against `EMBEDDINGS_RAM_BUDGET_MB`, default 4096; 800 MB VRAM plus 400 MB CUDA context per
  GPU slot against `EMBEDDINGS_GPU_BUDGET_MB`, default 1200). Treat them as a guard against
  obvious overcommit, not as sizing.
- **A move re-embeds every file of the tenant**, so its duration depends on how fast the embedding
  servers are. The cost estimate in the organization card is a file count, not a time.
- **Keyword ranking shifts slightly** when a tenant moves, because keyword statistics are per
  index.
- Scores are never merged across spaces, and a tenant never searches two models at once.

## API

All of these return a fixed sentence and 409 for a refusal, 503 when the cluster or the broker is
down, and a public id (uuid) for every space and run.

| Route | Who | Does |
|---|---|---|
| `GET /api/search/spaces` | platform admin | served models, spaces, allow-list |
| `PUT /api/search/allowed-models` | platform admin | save the allow-list |
| `PUT /api/search/personal-model` | platform admin | move the personal scope |
| `GET /api/search/space-runs?cursor=` | platform admin | runs, cursor-paged |
| `POST /api/search/space-runs/{uuid}/cancel`, `/rollback` | platform admin | cancel or roll back one run |
| `GET`, `POST /api/search/rebuild` | administrator | whole-deployment rebuild: report the index topology and the active run, or start a rebuild (optionally with another `model_name`) |
| `POST /api/search/rebuild/cancel` | administrator | stop a whole-deployment rebuild while it is still building |
| `POST /api/search/rebuild/rollback` | administrator | swap back to the previous index inside the rollback window |
| `POST /api/search/rebuild/finish` | administrator | end the rollback window now and delete the previous index |
| `GET`, `PUT /api/org-admin/search-model` | organization admin | view, or move the organization |
| `GET /api/org-admin/search-model/language-mix` | organization admin | the language mix and committed scores |
| `POST /api/org-admin/search-model/cancel`, `/rollback` | organization admin | act on the organization's own open move |

The organization is always the caller's own: there is no organization parameter.
