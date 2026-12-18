# frontend/src/components/settings/localModels

The local model library. The library-wide rules (install, remove, activate, polling, errors by
code) are in `../CLAUDE.md`, section "Local models".

## Precision (`PrecisionChoice`)

- The options are the catalog's `precisions`: the engine's list for that model, default first.
  Never hard-code them; a CPU engine lists FP32 alone (shown as a fact, no select).
- Each option carries `trade` (measured, from `backend/app/services/local_models/local_asr_precision.py`) or null,
  which renders "not measured" and never a number.
- Choosing another precision opens the disclosure first; only a confirmed choice is dispatched,
  and the library sends it (`POST /admin/local-models/precision`). The engine runs it as a job
  (an INT8 copy is converted first, with a percentage), so the catalog polls like an install.
- `precision_pending` means the choice applies at the model's next load (the default model: the
  engine's next start); the row says so.
- User docs: `docs-site/docs/features/model-precision.md`.
