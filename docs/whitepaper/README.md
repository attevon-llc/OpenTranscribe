# Whitepaper sources

The Rust engine paper. Numbers and figures are generated, never typed:

```bash
backend/venv/bin/python scripts/paper_benchmark.py stats      # stats.json from the committed results
backend/venv/bin/python scripts/paper_benchmark.py numbers --stats docs/benchmark-results/v080/paper/stats.json
backend/venv/bin/python scripts/paper_benchmark.py figures --stats docs/benchmark-results/v080/paper/stats.json
scripts/paper_bench/build.sh                                 # all of the above, then latexmk
```

`numbers.tex` and `figures/` are written by those commands; `build.sh` fails while a todo marker or
an undefined reference remains. `preregistration.md` is committed before the first timing window;
the plan is `docs/design/v080_research_benchmark_plan.md`.
