# Database

OpenTranscribe uses PostgreSQL. **The Alembic migration chain in `backend/alembic/versions/` is the
sole authority for the schema.** This directory holds only this README; there is no SQL snapshot.

- [`backend/alembic/CLAUDE.md`](../backend/alembic/CLAUDE.md): writing a revision.
- [`backend/app/db/CLAUDE.md`](../backend/app/db/CLAUDE.md): the migration runner and schema changes.
- Backup, restore and reset: `./opentr.sh backup`, `./opentr.sh restore` and `./opentr.sh reset dev`
  (the last deletes data).
