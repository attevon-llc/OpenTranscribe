# The measured embedding window — detail

`all-MiniLM-L6-v2` **as OpenSearch ML Commons deploys it truncates at 128 wordpieces**, not
the ~256 the #383 review addendum (G8) assumed. Measured three ways against the isolated
stack; reproduce with `scripts/bench/measure_embedding_window.py`:

| Probe | Appending stops changing the vector at |
|---|---|
| single-wordpiece filler | 126 words |
| rare multi-wordpiece words | 35 words (≈126 pieces) |
| real QMSum transcript text | 92 words → **1.37 wordpieces/word** |

Nothing in the model's ML Commons record states this (`all_config` advertises
`max_position_embeddings: 512`), so it is only knowable by asking the model. The
consequence: a 150–200 word digest would have had **more than half its text absent from its
own vector**, silently — a truncated embedding is a perfectly valid embedding of the wrong
text. Hence sectioned digests, ~55 target / 70 hard-cap words each, derived in `sizing.py`
rather than chosen. `tests/integration/test_embedding_window_truncation.py` re-measures
against the live model, with a negative control that fails if the window ever grows.
