//! Parity of `ot-spacy-nn` against spaCy 3.8.18 / thinc 8.3.14 on oracle dumps written by
//! `scripts/bench/spacy_oracle/dump_nn.py`.
//!
//! Two golden sets, each checked against a sha256 manifest before use:
//!
//! * in-house strings, committed in `tests/fixtures/goldens` (`dump_nn.py --in-house`);
//! * Earnings-21 speaker turns, third-party text kept outside git in the main checkout's
//!   `benchmark/model_parity/spacy-nn/goldens` (or `OT_SPACY_E21_GOLDENS`), pinned by
//!   `tests/fixtures/e21-goldens.sha256`. Every Earnings-21 turn (`--goldens 0 --detail final`,
//!   `benchmark/model_parity/spacy-nn/e21`) is pinned by `tests/fixtures/e21-final.sha256` and
//!   checked with `examples/spacy_nn_bench`.
//!
//! `replay` on the in-house set needs only the committed `moves` files and runs everywhere.
//! Everything else is opt-in (`#[ignore]` with the reason): the model weights come from
//! `OT_SPACY_PACKAGE_DIR` (an unpacked `en_core_web_sm-3.8.0` directory), and a missing or
//! altered Earnings-21 directory fails the test rather than skipping it:
//!
//! ```text
//! OT_SPACY_PACKAGE_DIR=.../site-packages/en_core_web_sm/en_core_web_sm-3.8.0 \
//!     cargo test -p ot-spacy-nn --test nn -- --include-ignored --nocapture
//! ```

mod common;
mod end_to_end;
mod layers;
mod params;
mod replay;
