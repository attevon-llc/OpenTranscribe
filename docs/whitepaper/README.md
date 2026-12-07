# Whitepaper sources

The Rust engine paper. Numbers and figures are generated, never typed:

```bash
backend/venv/bin/python scripts/paper_benchmark.py stats      # stats.json from the committed results
backend/venv/bin/python scripts/paper_benchmark.py numbers --stats <the stats.json written by `stats`>
backend/venv/bin/python scripts/paper_benchmark.py figures --stats <the stats.json written by `stats`>
scripts/paper_bench/build.sh                                 # all of the above, then latexmk
```

`numbers.tex` and `figures/` are written by those commands; `build.sh` fails while a todo marker or
an undefined reference remains. Every empty result slot in the draft is a todo on purpose, so an
unfinished paper cannot be built for publication. `preregistration.md` is committed before the
first timing window; the plan is `docs/design/v080_research_benchmark_plan.md`.

| File | What |
|---|---|
| `opentranscribe_engine.tex` | the draft: architecture as built (each claim has a comment naming the file it was checked against), methods, preliminary measurements, result slots, deviations |
| `preregistration.md` | hypotheses, tests and margins; "Open items before T-1" lists what must be decided before it is final |
| `RUNBOOK.md` | how to run the benchmark: blockers, systems, datasets, host protocol, every command per leg and window, gaps |

One exception to "never typed": the draft's **Preliminary measurements** section quotes
`docs/benchmark-results/v080/wave9-preliminary.md` (Wave 9 correctness-test by-products from a
shared host). It is not timing-grade, supports no hypothesis, and is removed or replaced by
generated numbers before the review pass.
