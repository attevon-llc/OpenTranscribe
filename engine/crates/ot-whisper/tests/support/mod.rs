//! Shared helpers of the search-kernel tests: the recorded CTranslate2 runs through the leg's
//! parser, and a small deterministic generator.

use std::path::Path;

use ot_whisper::kernels::leg::goldens::Goldens;

/// The committed fixture `fixtures/ct2_search.json`.
///
/// # Panics
///
/// When the fixture is missing or malformed.
pub(crate) fn goldens() -> Goldens {
    let path = Path::new(env!("CARGO_MANIFEST_DIR")).join("tests/fixtures/ct2_search.json");
    match Goldens::load(&path) {
        Ok(goldens) => goldens,
        Err(e) => panic!("{e}"),
    }
}

/// xorshift64: reproducible inputs without a dependency.
pub(crate) struct Rng(pub u64);

impl Rng {
    /// The next 64 random bits.
    pub(crate) fn next(&mut self) -> u64 {
        let mut x = self.0.max(1);
        x ^= x << 13;
        x ^= x >> 7;
        x ^= x << 17;
        self.0 = x;
        x
    }

    /// A random word.
    pub(crate) fn word(&mut self) -> u32 {
        (self.next() >> 32) as u32
    }

    /// A value in `0..n`.
    pub(crate) fn below(&mut self, n: usize) -> usize {
        (self.next() % n as u64) as usize
    }
}
