//! The neural half of spaCy `en_core_web_sm` 3.8.0 on the CPU, with exact parity against
//! spaCy 3.8.18 / thinc 8.3.14 (v0.8.0 full Rust pipeline plan, section 4).
//!
//! The crate reads the package's own thinc model files and runs, in `f32` as thinc's
//! `NumpyOps` does: the two `Tok2Vec` chains (`MultiHashEmbed` + `MaxoutWindowEncoder`), the
//! tagger's softmax layer, the transition-based parser model, the arc-eager and BILUO transition
//! systems with spaCy's greedy loop, and `nonproj.deprojectivize`. Its input per document is the
//! per-token attribute hashes the tokenizer produces (`ot-spacy` supplies them); its output is
//! tags, heads, dependency labels, sentence starts and entities.
//!
//! It depends on no engine crate and on no CUDA crate (`tests/layering.rs` in
//! `ot-engine-server`): the models are small and sequential, so they run on the CPU (plan
//! section 3.1).
