# Concurrent-user load test

Simulates many signed-in people using OpenTranscribe at once and records what the web tier, the
database pool, Postgres, the queues and the GPU workers do under that load. It complements the
single-request query review in `../query-review/` (issue #1337): that tool measures what one request
costs at data scale; this one measures what hundreds of concurrent requests do to each other.

The runbook (preparing the stack, personas, load shapes, fault injection, reading a run) is the
"Concurrent users" section of
[Scale and query performance testing](../../../../docs-site/docs/developer-guide/performance-testing.md).
Background and the audit this test checks: `docs/design/concurrency_foundations_plan.md`.

It runs only against a local, isolated `--fresh` stack: `locustfile.py`, `sampler.py` and `run.sh`
refuse anything else, and the sampler refuses GPU 0.

## Files

| Path | What |
|---|---|
| `run.sh` | one profile: creates the run directory, starts the sampler, runs Locust, writes the summary |
| `locustfile.py`, `scenario.py`, `personas_*.py`, `phrasebook.py`, `routes.py`, `ws_listener.py` | the scenario and personas |
| `profiles.py`, `thresholds.toml` | the load shapes and the pass/fail thresholds |
| `sampler.py`, `summarize.py`, `fault_inject.py` | resource sampler, report, engine fault injection |
| `tools/` | recorded-pass helpers (`chain.sh`, `run_profile.sh`, `build_snapshot.sh`, `fidelity_ab.py`, ...) |
| `requirements.txt` | Locust, installed in its own venv, never in `backend/venv` |

## Run

```bash
scripts/bench/perf/load/run.sh --fresh perf1337 --profile smoke    # smoke, steady, ramp, spike, soak, pipeline
```
