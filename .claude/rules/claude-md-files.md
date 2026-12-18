---
paths:
  - "**/CLAUDE.md"
  - "docs/agent-workflow/**"
---

# Writing and editing `CLAUDE.md` files

- A `CLAUDE.md` is pointer-shaped: purpose, key files, rules, traps, checks. Target 200 lines or fewer; long detail lives in the page that owns it (`docs-site/docs/`, `docs/agent-workflow/`, `scripts/notes/`) and the file links to it.
- Keep what applies in that directory only. Repo-wide rules stay in the root `CLAUDE.md`; never copy them into a nested file.
- Every path in backticks must exist. Write repo-rooted paths (`scripts/dev/lane-check.sh`), not bare script names, and run `backend/venv/bin/python scripts/guards/check_doc_references.py --empty` and `check_docs_vs_code.py --empty` before committing.
- When code or a guard now enforces a rule, delete the prose and name the guard instead. Never delete an owner rule or an incident lesson: move it, intact, to the linked page.
- Public text names no contributors, vendors or private repositories.
- Scripts live under `scripts/{build,dev,test,guards,ops,security,bench,release,release-tests,engine,lib,cli}/`; compose files under `deploy/compose/`.
