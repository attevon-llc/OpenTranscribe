# docs-site — the Docusaurus documentation site

Repo-wide rules live in the root `CLAUDE.md`. Build check: `cd docs-site && npm ci && npm run
build` (`onBrokenLinks` and `onBrokenAnchors` are `throw`, so a broken link or anchor fails it).
Pages live in `docs/`, the sidebar is the explicit list in `sidebars.ts` (a page not listed there
is unreachable from the navigation).

⚠️ A build that FAILED (e.g. an MDX compile error) can leave the bundler's persistent cache in a
state where the next `npm run build` sits at "Creating an optimized production build..." at 0%
CPU forever (observed twice on 2026-10-11, 25+ min each). `npx docusaurus clear` and rebuild:
the clean build then finished in under 2 minutes.

## Generated content: edit the source, never the output

Two kinds of content here are produced from code and checked for drift. Hand-editing the output
fails CI.

| Output | Source | Regenerate | Drift check |
|---|---|---|---|
| `docs/installation/_generated/*.md` (images, provider speakers/timing, validity matrix), imported by `docs/installation/deployment-variants.md` | `scripts/build/docker-build-push.sh list-platforms`, `scripts/security/security-scan.sh list-repos`, `ASR_PROVIDER_CATALOG`, `backend/app/services/transcription/pipeline_plan.py` (`resolve_pipeline_plan`) | `backend/venv/bin/python scripts/build/generate-pipeline-docs.py --write` | `--check` in CI's backend job, `backend/tests/unit/transcription/test_pipeline_docs_tables.py` |
| `static/architecture/*.html` (the `/architecture` page) | `architecture-diagrams/specs/*.json` | `scripts/build/generate-architecture-diagrams.sh [name]` (needs Archify; see `architecture-diagrams/README.md`) | `architecture-diagram-drift` pre-commit hook, `backend/tests/unit/tooling/test_architecture_diagram_drift.py` |

So a change to the ASR catalog, the pipeline plan or the image platform table is a docs change
too: regenerate the partials in the same commit. Never transcribe those facts into prose
elsewhere; link to `installation/deployment-variants.md#which-cloud-providers-return-speakers`
or `#which-combinations-are-valid` instead.

## Writing pages

- Partials start with `_` (never routed) and are imported as MDX components
  (`import X from './_generated/x.md'`). Comments in MDX are `{/* ... */}`, not `<!-- -->`.
- Custom heading ids: rely on the generated slug and link to it. The bare form (`## Title {#id}`)
  does NOT parse in this MDX setup and breaks the build
  (`backend/tests/unit/tooling/test_docs_heading_id_syntax.py` fails on it at commit time), and the
  comment form `{/* #id */}` builds but trips markdownlint (MD037, MD051).
- Describe UI with its real labels from `frontend/src/lib/i18n/locales/en.json`. A feature that
  only the API exposes (today: `disable_diarization` upload flag) must be described as API-only.
- Claims about processing must match `backend/app/services/transcription/pipeline_plan.py`, not intent: e.g.
  the `ENABLE_DIARIZATION` variable is gone (speaker detection follows each user's setting), lite has no local transcription or
  speaker detection, and the planner never aligns text to audio itself (a cloud model whose text has no
  times cannot receive speakers). Word re-timing by wav2vec2 forced alignment is a separate engine
  feature, off by default and enabled per language in the admin Engine panel
  (`engine.forced_alignment_languages`, `backend/app/core/constants/`).
