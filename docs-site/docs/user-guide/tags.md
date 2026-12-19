---
---

# Tags

Tags are free-form labels on your media. Where a [collection](./collections.md) is a
place you put a file, a tag is a word you attach to it — a file can carry as many as
you like, and filtering by one narrows the gallery immediately.

## Opening tag management

Tags live behind the **Tags** button in the gallery toolbar, next to **Collections**.
There is no separate page: a tag is metadata about your library, not a place to
navigate to.

What opens depends on what you have selected:

| Selection | What opens | What you can do |
|---|---|---|
| Nothing | The **tag manager** | Create, rename, merge, delete, share |
| One file | The **tag editor** | Add tags, and remove them as chips |
| Several files | **Bulk apply** | Add a tag to all of them |

With files selected, **Add or Edit Tags** also appears in the **Organize** menu beside
**Add to Collection** — both attach metadata to a file.

![Manage Tags dialog listing tags with usage and source, and the details of the selected tag with Rename, Share and Delete](/img/screenshots/gallery/tags-manager.png)

### Why several files is add-only

With one file selected you see its tags as chips and can remove any of them. With
several, the chips are read-only and show their coverage instead — `on 3 of 5`.
Removing a tag that sits on three of five files has no single obvious meaning, while
adding one does. Long lists are capped, with `and N more tags` carrying the rest.

![/files/<id> > Tags: Near-match suggestion](/img/screenshots/transcript/transcript-tag-editor.png)

## Creating and applying tags

Type a name in the manager's **New tag** field, or in the editor when files are
selected. Names resolve to an existing tag whenever one matches: matching ignores
case, hyphens, underscores and repeated spaces, so `Q3 Review`, `q3-review` and
`q3_review` are all the same tag rather than three near-duplicates.

A *near* match is never applied silently, because nothing can split two tags apart once
they are combined. In the file page's tag editor, typing `q4-earnings` when `q3-earnings`
exists shows a prompt, “q4-earnings” looks close to the existing tag “q3-earnings”, with two
buttons: **Go with “q3-earnings”** attaches the existing tag, and **Make a new “q4-earnings”**
creates the one you typed. Nothing is created until you answer. The **New tag** field in the tag
manager has no such prompt: it creates exactly what you type unless the name folds onto an
existing tag, and then it tells you the name resolved to that tag.

The auto-labeler is the one exception to "never applied silently": it may attach a close
match on its own. Those tags carry a sparkle icon on the file page (**Auto-applied by AI**)
and show **Applied by AI** in the manager's Source field.

## Finding a tag

The manager's tools combine:

- **Search** narrows the list as you type.
- **Sort** by most-used or by name.
- **Tag filters** — **All**, **Not in use** (no file you can see carries it), and **Duplicates** (tags that
  normalize to the same name, grouped with a **Proposed survivor**). Under each group, **Near matches**
  lists similar but distinct names with a **% similar** figure; **Include “name” in the selection** adds one
  to the merge.
- **Tag ownership** filters by who the tag belongs to (below).

## Ownership: who can change a tag

Every tag reports one of three states, and the **Tag ownership** filter (**All**, **Mine**,
**Shared vocabulary**, **From shared media**) selects on them:

| State (filter) | Badge | What it means | What you can do |
|---|---|---|---|
| **Mine** | *(unmarked)* | You created it | Rename, merge, delete, share |
| **Shared vocabulary** | **Shared** | Part of the shared vocabulary every account sees | Filter and apply; only an admin can change it |
| **From shared media** | **Shared with me** | Belongs to someone else and reached you on media they shared | Filter and apply; only they can change it |

Tag names are unique **per person**, so you and a colleague can each have an
`interview` tag without colliding. Where a tag is not yours to change, the manager
does not offer Rename or Delete — the badge explains why.

## Sharing a tag

**Share…** gives a tag to specific people or groups. They can see it, filter by it and
apply it — so they use your word instead of coining a duplicate — while renaming,
merging and deleting stay with you. Revoking a share leaves every file tagged; only
reaching the tag by name in the picker goes away.

On a deployment that hosts several organizations, a personal tag can be shared only with people
who belong to no organization (and groups made only of them), and an organization's tag only
with members of that organization.

**Share with everyone** (admin only) publishes a tag into the shared vocabulary and
folds other people's identically-named tags into it, so the deployment converges on
one `Interview` instead of accumulating one per person. Their files keep the tag.

On a deployment that hosts several organizations, changing the shared vocabulary needs a
super admin, and only identically-named tags of the promoted tag's own workspace are folded
into it; other organizations' tags are left as they are.

A watch source stores tag names, and a name means the tag of the source's own workspace when that
workspace has one, and the shared tag otherwise. Renaming, merging or deleting a shared tag
therefore updates only the watch sources of workspaces that have no tag of that name of their own.

Every install also seeds a small shared vocabulary — `Important`, `Meeting`,
`Interview`, `Personal` — and typing one of those names attaches the shared tag rather
than forking a private copy.

## Tags on shared media

**Tags travel with the media they are on.** Share a collection and its files' tags
become visible to everyone you shared with: on the file's detail page, in their tag
picker, in the gallery filter, and in search.

Nothing is copied. Visibility is worked out from the file each time, which means:

- Tagging a shared file later shows up for recipients immediately.
- Unsharing removes those tags from their list again, with no cleanup step.
- Usage counts only ever count files *you* can see, so a shared tag never reveals how
  much its owner uses it elsewhere.

A recipient tagging the same file with a word already on it attaches the **existing**
tag rather than creating a second one, so a shared file never carries the same word
twice.

## Renaming, merging and deleting

Select a tag to see what it touches: its usage, its origin, and the files carrying it,
each clickable through to the file.

Merge, delete and a rename that folds into another tag each show what they would touch
**before** they act: **Files you can see** and **N files overall**, so you learn about files
beyond your own library — a shared tag can reach further than you can see. A merge, or a rename
into an existing name, shows this as a **Review before applying** panel with the **Merge** or
**Merge with that tag** button. A delete asks in a confirmation dialog: “Delete "name"? It is on
N of your files, and M in total across the deployment. This cannot be undone.” Cancel leaves the
tag untouched.

![Review before applying dialog asking to confirm deleting the tag Flood risk, used on 2 files](/img/screenshots/settings/24-tag-delete-confirmation.png)

Renaming to a name that already belongs to another tag is a **merge**, and says so
before applying anything. Merging is the least reversible action here, so when you
merge a collision cluster the surviving name is always chosen explicitly.

## Files under a legal hold

A file under a [legal hold](./legal-holds.md) is listed under a locked **Legal hold** entry that the application works out for you. It is not a real tag: you cannot rename, delete or apply it, and it goes away when the last hold is released. You also cannot add tags to, or remove tags from, a held file, and a tag that a held file carries cannot be merged away or deleted.

## Related

- [Collections](./collections.md) — grouping files rather than labeling them
- [Search and Filters](./search-and-filters.md) — combining tags with other filters
- [Uploading Files](./uploading-files.md#organizing-during-upload) — tagging at upload time
