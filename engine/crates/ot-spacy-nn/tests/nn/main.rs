//! Parity of `ot-spacy-nn` against spaCy 3.8.18 / thinc 8.3.14 on the committed goldens
//! (`tests/fixtures/goldens`, written by `scripts/spacy_oracle/dump_nn.py`).
//!
//! `replay` needs only the committed `moves` files and runs everywhere. The tests that need the
//! model weights (`params`, `layers`, `end_to_end`) are ignored by default and run with
//! `OT_SPACY_PACKAGE_DIR` pointing at an unpacked `en_core_web_sm-3.8.0` directory:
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
