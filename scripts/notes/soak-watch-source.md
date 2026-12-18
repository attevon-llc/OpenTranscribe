# Soak through a watch source

A long soak drives the stack the way a user's library does: a local watch source imports a folder
and the pipeline processes what it finds. Nothing uploads media for you and nothing times files
itself; throughput, latency and stage real-time factors are read back from the app's own tables
(`file_pipeline_timing`, `pipeline_stage_record`, see `docs-site/docs/developer-guide/performance-testing.md`).

**Needs `ENABLE_BENCHMARK_TIMING=true`** in the stack's `.env` (backend and celery workers; restart
them with `./opentr.sh restart-backend`). Without it those tables stay empty and `soak-report` FAILS
with that reason rather than reporting an empty pass.

Tools: `scripts/bench/soak_corpus_manifest.py` (selection and folder), `scripts/bench/stack-app-runs.py soak-monitor`
(samples, starts nothing), `scripts/bench/stack-app-runs.py soak-report` (verdict). Run them with the backend
venv's interpreter.

1. **Materialise a selection.** The corpus is a local media folder with a `manifest.tsv` (columns
   `path`, `file_duration_s`, `status`). The folder must sit under the stack's `WATCH_HOST_PATH` and
   on the corpus's filesystem: files are hardlinked, never copied (the scanner skips symlinks).

   ```bash
   export OT_SOAK_CORPUS_ROOT=<corpus dir>
   soak_corpus_manifest.py --manifest <corpus>/manifest.tsv --select soak --seed 7 \
       --materialize "$WATCH_HOST_PATH/soak-sel" --out soak-selection.json
   ```

   `--select speed` (stratified, `--per-tier`) and `--select long` (`--count`) work the same.
   `soak-sel.selection.json` is written beside the folder with the parameters and seed.
2. **Start the monitor first** (the report reads the database over its window; files imported
   before it starts are not counted):

   ```bash
   stack-app-runs.py soak-monitor --fresh <name> --out OUT --label l3 --source <source uuid> \
       --seconds 21600 --sample-every 15
   ```

   The source uuid does not exist yet: create the source (next step) and start the monitor straight
   after, or use `--until-done` for a run that ends when the import has.
3. **Create the local watch source** on the folder (relative to the watch root) and trigger a scan
   (`backend/app/api/endpoints/watch_sources/watch_sources.py`; the UI's Settings, Watch Sources does the same):

   ```bash
   curl -s -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
     -d '{"name":"soak","source_type":"local","local_path":"soak-sel","recursive":true,
          "polling_interval_minutes":1}' "$API/api/watch-sources"        # -> {"uuid": ...}
   curl -s -X POST -H "Authorization: Bearer $TOKEN" "$API/api/watch-sources/$UUID/scan"
   ```

   Imports run serially inside a scan, capped per scan by the admin setting
   `watch.max_imports_per_scan`; raise it for a large selection. A file must be older than
   `watch.file_stability_seconds` (hardlinks keep the corpus file's age, so this holds).
4. **Judge it**, reading the window from the stack's database:

   ```bash
   stack-app-runs.py soak-report OUT/runs/l3 --fresh <name> [--explained FILE]
   ```

   Writes `report.md` and `db-window.json` (re-run later without the stack: omit `--fresh`). Exit
   0 pass, 1 fail, 2 not enough duration (under 2 h) for the trend checks.

Pass criteria: no unexplained failed file (every failure listed with its recorded reason); VRAM
and each container's memory last-hour median within 10% of the second hour's; audio hours completed
in the last hour not more than 10% below the second hour's; engine `/healthz` ready in every
sample; `RestartCount` unchanged. The report also gives, per hour, files, audio hours and the
end-to-end, user-perceived and fully-indexed p50/p95/max, and per stage the real-time factor p50/p95.
