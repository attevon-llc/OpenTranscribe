# frontend/src/components/tags — the tag manager

## Purpose

The tag library surface: list, filter, rename, merge, delete, review auto-labeled
tags, and promote one into the shared vocabulary. Bulk _apply_ across a gallery
selection is not here — that is `gallery/BulkTagModal.svelte`.

## Key files

- `TagManagerModal.svelte` — the coordinator, and the only component here that
  fetches the tag library. It is a **body**, not a modal: `routes/+page.svelte` wraps it in
  `ui/BaseModal`, the same chrome the collections dialog uses, so the two siblings cannot
  drift on backdrop, radius, header or close affordance. Opened from the gallery's
  **Tags** button when nothing is selected (a selection opens the bulk flow instead),
  mirroring `CollectionsPanel`'s `viewMode`. It is layout only: the state and the
  actions live in `tagManagerState.svelte.ts` (`TagManagerState`, a class of `$state`
  fields, unit-tested without rendering); the other components here are presentational and
  call callback props (`onselect`, `onconfirmmerge`, ...) to hand intent up.
- `TagShareModal.svelte` — grants to users/groups (`v386`), reusing
  `sharing/ShareTargetSearch` so finding a target works as it does for a collection. Owns its own share
  requests (`listTagShares` / `shareTag` / `revokeTagShare`); opened from
  `TagManagerModal`, which reloads the tag list from its `onchanged` callback.
- `TagList.svelte` — the listbox, in flat or collision-cluster mode. Exports
  `TagListEntry`, `TagSelectDetail` and `tagOriginKey` from its module script.
  Owns roving tabindex, Shift-range and cluster-group selection.
- `TagDetailPanel.svelte` — one selected tag. `TagBulkSummary.svelte` — several,
  including the survivor picker that fronts a merge. Both ask before a destructive change
  through `ImpactConfirm.svelte` (a warning panel for a merge or a rename that folds into
  another tag, a confirmation dialog for a delete) and share `tag-panels.css`.
- `TagFilterBar.svelte` — the three view tabs (all / unused / colliding) plus the ownership scope picker.

## Conventions / patterns

- **Nothing here recomputes what the backend ships.** Usage counts, collision
  clustering, ranked near matches and the suggested survivor
  all arrive decided and are rendered as received.
- The coordinator owns state; children take props and callback props. Don't move
  fetches down into a child.
- **Latest request wins.** Loads that can overlap (the library, an impact preview, one tag's
  files) go through `latestOnly` (`$lib/utils/latestOnly`); `dropPreviews()` calls its
  `invalidate()` so a preview still in flight when the selection changes is discarded.
- Arrays and API rows in the state class are `$state.raw`: they are only ever replaced, so they
  need no deep proxy. `ImpactConfirm` re-arms its dialog on every new impact object.

## Gotchas

- **Review is gone, deliberately.** Accept/reject asked users to judge an AI tag with no
  media on screen; that belongs on the file detail page. The endpoints went with it —
  do not reintroduce a review UI here without a way to see the recording.
- Chips come from `ui/MetadataChips`, shared with `CollectionsPanel`, which composes
  `ui/Chip`. One selected file gets removable chips; several get read-only chips with an
  `on N of M` count and a cap, because removing across a mixed selection is ambiguous
  and 100 selected files would otherwise render the whole library.

- **Three ownership values, not a boolean** (`$lib/types/tag`): `mine`,
  `system` (the shared vocabulary), `shared_with_me` (someone else's, visible
  only because they shared the media it sits on). Write gates follow the server's verdict,
  `Tag.can_write` (the backend's `_writable_tag_ids`) — a `shared_with_me` tag answers **404**
  to every mutation, so the UI must not render Rename/Delete for it. The badge explains the
  absence instead. Promote keeps the one client-side rule, `canWriteSystemTags(role,
tenancyMode)` plus "every tag is mine" (`$lib/types/tag`).
- **`is_shared` means the opposite elsewhere in this app** (`CollectionWithCount`
  uses it for "shared _with_ me"). That collision is why tags carry `ownership`
  rather than a boolean — don't reintroduce one.
- **The scope picker's values ARE the ownership values.** `GET /tags?scope=` takes
  the same four strings, so a scoped request returns rows reporting that
  ownership. Renaming one side without the other silently breaks the filter;
  `TagManagerModal.contract.test.ts` pins the pairing.
- **Cluster members must carry `ownership` through `buildIndex`**, or the same
  tag is gated one way in the flat list and another in cluster view.
- **A typed name may not be the applied tag** — resolution is normalized-exact,
  so `Q3 Review` can land on `q3-review`. Surfaces that report success name the
  tag that was actually applied, never the string the user typed.
- Promotion is admin-only and only ever offered for an `ownership === 'mine'`
  tag: a system tag is already shared, and a `shared_with_me` one is not yours
  to publish.
