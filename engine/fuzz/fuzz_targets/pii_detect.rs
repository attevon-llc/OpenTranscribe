//! ot-pii over arbitrary text: every chunk is analysed or refused with an error, never a panic,
//! and stays under a time bound (a pathological input must not hang the redaction worker the
//! way an unbounded backtracking regex would).
#![no_main]

use std::sync::OnceLock;
use std::time::{Duration, Instant};

use libfuzzer_sys::fuzz_target;
use ot_pii::{Analyzer, NlpArtifacts, Token};

/// The app analyses at most 2,000 characters per call (`pii_presidio._MAX_CHARS`).
const MAX_CHARS: usize = 2000;
/// Measured: a 2,000-character chunk takes milliseconds; 2 s means something went quadratic.
const BOUND: Duration = Duration::from_secs(2);

fn analyzer() -> Option<&'static Analyzer> {
    static ANALYZER: OnceLock<Option<Analyzer>> = OnceLock::new();
    ANALYZER.get_or_init(|| Analyzer::new().ok()).as_ref()
}

/// Whitespace tokens with their lowercase as the lemma: enough to drive the enhancer.
fn naive_nlp(text: &str) -> NlpArtifacts {
    let mut tokens = Vec::new();
    let mut idx = 0;
    for word in text.split(' ') {
        let len = word.chars().count();
        if len > 0 {
            tokens.push(Token {
                idx,
                len,
                lemma: word.to_lowercase(),
            });
        }
        idx += len + 1;
    }
    NlpArtifacts::new(tokens, |lemma| lemma.chars().all(|c| c.is_ascii_punctuation()))
}

fuzz_target!(|data: &[u8]| {
    let Some(analyzer) = analyzer() else {
        return;
    };
    let text: String = String::from_utf8_lossy(data).chars().take(MAX_CHARS).collect();
    let started = Instant::now();
    if let Ok(results) = analyzer.analyze(&text, &naive_nlp(&text)) {
        let len = text.chars().count();
        for r in results {
            assert!(r.start < r.end && r.end <= len, "span {}..{} outside 0..{len}", r.start, r.end);
        }
    }
    assert!(started.elapsed() < BOUND, "analyze took {:?}", started.elapsed());
});
