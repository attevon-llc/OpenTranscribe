# E2E Tests for OpenTranscribe

Browser tests (pytest-playwright) that drive the real frontend and backend. Rules, fixtures,
markers, auth-versus-testing conventions and the `RUN_*` gates are in
[`CLAUDE.md`](CLAUDE.md); the overall picture is in the
[testing guide](../../../docs-site/docs/developer-guide/testing.md).

## Run

The dev stack must be up (`./opentr.sh start dev`) and the browser installed once with
`playwright install chromium` inside `backend/venv`. Then use the runner scripts:

```bash
./scripts/test/e2e/run-e2e.sh                 # full suite, headless
./scripts/test/e2e/run-e2e-smoke.sh           # smoke subset
DISPLAY=:11 backend/venv/bin/pytest backend/tests/e2e/ -v --headed
```

`E2E_FRONTEND_URL` / `E2E_BACKEND_URL`, or `run-e2e.sh --fresh <name>`, retarget an isolated
stack. The suite has its own `pytest.ini`. Media fixtures are generated with ffmpeg into
`fixtures/` (gitignored). E2E tests must never persist changes to dev data.

## Styling A/B tool

`styling_ab.py` is not a pytest suite: it compares two frontends screen by screen through
`scripts/test/e2e/styling-ab.sh`. Usage, self-check and negative control:
[Before/after screenshots of a styling change](../../../docs-site/docs/developer-guide/testing.md#beforeafter-screenshots-of-a-styling-change).
