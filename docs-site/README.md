# OpenTranscribe Documentation Site

Source for the OpenTranscribe documentation website, built with [Docusaurus](https://docusaurus.io/)
3 and published at <https://docs.opentranscribe.app>. The same site is also built into the
`opentranscribe-docs` image that the app serves at `/docs/` for offline use.

Maintainer notes (generated content, MDX gotchas, what to check when writing pages) are in
[`CLAUDE.md`](CLAUDE.md). Read it before editing.

## Quick Start

Requires Node 24 or newer (`package.json` `engines`); `.nvmrc` pins 26, which CI and the Docker
build use.

```bash
cd docs-site
npm ci            # or npm install
npm start         # dev server with live reload, http://localhost:3000
npm run build     # static site into build/
npm run serve     # serve the built site locally
```

`npm run build` fails on any broken link or broken heading anchor (`onBrokenLinks` and
`onBrokenAnchors` are `throw`), so it doubles as the link checker. If a failed build leaves the
next one hanging with no progress, run `npx docusaurus clear` and build again.

To build the way the in-app copy is built (pages served under `/docs/`):

```bash
DOCS_BASE_URL=/docs/ npm run build
```

## Writing and maintaining

- Writing pages, Markdown features, images and blog posts: [contributing guide](docs/developer-guide/contributing.md).
- Generated content, MDX gotchas and the deploy workflow: [`CLAUDE.md`](CLAUDE.md).
- [Docusaurus documentation](https://docusaurus.io/docs); report problems in
  [GitHub Issues](https://github.com/attevon-llc/OpenTranscribe/issues).
