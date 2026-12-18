# frontend/src/components/tagsEditor

## Purpose

The presentational pieces of `components/tags/TagsEditor.svelte`, the file-detail tag editor.
The editor owns the library, the file's tags and every request; these take props and call
callback props.

## Key files

- `AppliedTags.svelte` — the tags on the file with their remove buttons (`.tag`, `.ai-tag`,
  `.tag-remove`; unit and e2e selectors use them).
- `NearMatchPrompt.svelte` — "did you mean an existing tag?" with the accept and decline buttons
  (`.near-match`).
- `LibraryPicker.svelte` — the few most-used tags worth one click plus the searchable list of the
  rest.

## Gotchas

- The editor edits its own copy of `tags` and tells its parent through `ontagsupdated`; a new list
  from the parent replaces that copy. Do not mutate the prop array.
- A name that is not in the loaded library is checked with `GET /tags/similar` (`findSimilarTag`)
  before anything is created; a failed check creates nothing. The similarity rule lives only in
  the backend.
- A typed name may not be the applied tag (see `components/tags/CLAUDE.md`): the editor reports
  the tag the server returned.
