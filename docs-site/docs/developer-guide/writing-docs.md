---
title: Writing documentation
description: How to add a docs page, the MDX rules that fail the build, images and blog posts.
---

Part of [Contributing](./contributing.md). Build check: `cd docs-site && npm run build`.

## Creating a page

1. Create a Markdown file in the matching directory under `docs/`.
2. Add front matter (`title` and `description`):

   ```markdown
   ---
   title: Page Title
   description: One sentence on what the page covers.
   ---

   # Page Heading
   ```

3. **Add the page to `sidebars.ts`.** The sidebar is an explicit list, not generated from the
   file tree, so a page that is not listed there is not reachable from the navigation.
4. Run `npm run build` and fix any broken link or anchor it reports.

Describe the UI with its real labels from `frontend/src/lib/i18n/locales/en.json`, and make
claims about processing match the code, not intent.

## Markdown features

Docusaurus admonitions, tabs and syntax-highlighted code blocks all work, as do Mermaid diagrams
(`markdown.mermaid` is enabled).

```markdown
:::tip Pro Tip
This is a helpful tip!
:::

:::warning
Be careful with this!
:::
```

**Comments and blog truncation: MDX form only.** Every `.md` file here is
compiled as MDX, which parses `{ ... }` as a JavaScript expression and rejects HTML comments.
Use the MDX forms:

```markdown
{/* an ordinary comment */}

{/* truncate */}
```

The CommonMark spellings (`<!-- comment -->`, `<!-- truncate -->`) fail the build. Custom heading
IDs are not used: link to the generated slug (see `docs-site/CLAUDE.md`).

Files whose name starts with `_` are partials, never routed; import them as MDX components.

## Adding images

Put images under `static/img/` (screenshots under `static/img/screenshots/<area>/`) and
reference them with an absolute path:

```markdown
![Alt text](/img/screenshots/gallery/example.png)
```

### Refreshing the screenshots

Screenshots and the workflow GIF are captured from a throwaway `--fresh` stack seeded with the demo
bundle (never the live data). One command does it all: it starts `--fresh docs` with the mock LLM,
seeds the bundle, captures the manifest groups (`static/img/screenshots/shots.toml`), assembles the
GIF and destroys the stack:

```bash
scripts/dev/docs-screenshots.sh --bundle <demo bundle folder>   # add --dry-run to print the plan
```

Build the bundle as described in [Build the public demo seed bundle](../operations/public-demo-seed-bundle.md).
Run it when no other stack work is in flight, then review the changed images before committing.

## Blog posts

Posts live in `blog/` as `YYYY-MM-DD-slug.md`:

```markdown
---
slug: v0.6.0-release
title: "Post title"
authors: [opentranscribe]
tags: [release, features]
---

Summary shown on the blog index.

{/* truncate */}

The rest of the post.
```

- `slug` must be unique across the blog.
- `authors` must be keys from `blog/authors.yml` (currently `opentranscribe` and `davidamacey`).
- Take `tags` from `blog/tags.yml`; add a tag there before using a new one.
- `draft: true` keeps a post out of the production build (it still shows in `npm start`). Remove
  it, and rename the file to the publication date, when the release goes out.
