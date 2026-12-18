# Whitepaper sources

## Review status (2026-12-08)

**Is it reviewable yet? Not for an external review.** The paper can be reviewed internally for its
design today: the architecture (each claim tied to the file it was checked against), the methods, the
pre-registration with its three dated amendments, the dataset licence audit, the bibliography
(41 verified entries), related work, threats to validity, the data, licence and ethics statements and
the reproducibility pointers are complete, and the draft builds with no undefined reference and no
overfull box. It has no results: no accuracy leg and no timing window has run, so every result slot
is still a `\todo` and `build.sh` refuses to build it on purpose. An external review needs, in order:
(1) the engine freeze tag `paper/v080-sut-<date>`, which needs the first green integration wave
(blocker B-3); (2) the engine image fix for `libcublas.so.13` (B-4); (3) the pre-registration
committed as final with its hash quoted (B-7); (4) the accuracy legs A-C, A-B, A-A and A-Bfp16 on
the amended sets (AMI test 16 + ICSI s8; none run; A-C needs B-3 and B-4, the v0.7.0 legs have no
open blocker); (5) windows W1 and W2 (H1, H3,
H5, H7; dry-run ok, ready after B-3, B-4, B-7) and W3 to W6 for the descriptive slots F3-4 to F3-7
(W3 and W4 also blocked by B-5, W5 and W6 ready after B-3 and B-4); (6) the generated numbers and
figures, and removal of the hand-typed preliminary section; (7) the venue (O-8: arXiv preprint plus the project docs site unless decided otherwise). Author,
affiliation and competing interests are set, and the podcast recording stays excluded from the
paper (it remains a local development test only). W7 to W13 (T8, concurrency, 8 GB, cold start, components) serve research questions
this paper does not claim; they also wait on B-8 (the driver defaults and T8 still name the excluded
recording) and, for W12, on B-6.

The Rust engine paper. Numbers and figures are generated, never typed:

```bash
backend/venv/bin/python scripts/bench/paper_benchmark.py stats      # stats.json from the committed results
backend/venv/bin/python scripts/bench/paper_benchmark.py numbers --stats <the stats.json written by `stats`>
backend/venv/bin/python scripts/bench/paper_benchmark.py figures --stats <the stats.json written by `stats`>
scripts/bench/paper_bench/build.sh                                 # all of the above, then latexmk
```

`numbers.tex` and `figures/` are written by those commands; `build.sh` fails while a todo marker or
an undefined reference remains. A layout check of the unfinished draft builds a scratch copy instead
(`latexmk -pdf` on the `.tex` and `references.bib` copied under `.claude/tmp/`). Every empty result slot in the draft is a todo on purpose, so an
unfinished paper cannot be built for publication. `preregistration.md` is committed before the
first timing window; the plan is the research benchmark design notes.

| File | What |
|---|---|
| `opentranscribe_engine.tex` | the draft: architecture as built (each claim has a comment naming the file it was checked against), methods, preliminary measurements, result slots, deviations |
| `preregistration.md` | hypotheses, tests and margins; "Open items before T-1" lists what must be decided before it is final |
| `RUNBOOK.md` | how to run the benchmark: blockers, systems, datasets, host protocol, every command per leg and window, gaps |
| `datasets.md` | licence audit of every dataset the study uses or mentions: official sources, access dates, verdicts, attribution text, exclusions |
| `references.bib` | every work the draft cites, each checked against the publisher's record (natbib, `plainnat`) |

One exception to "never typed": the draft's **Preliminary measurements** section quotes
`docs/results/benchmarks/v080/wave9-preliminary.md` (correctness-test by-products of the 2026-12-07 integration run on a
shared host). It is not timing-grade, supports no hypothesis, and is removed or replaced by
generated numbers before the review pass.
