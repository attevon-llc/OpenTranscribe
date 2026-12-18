//! Pass shapes and the graph cache keyed by them ("graphs per (batch
//! class, length bucket 64/128/256/512)", and 1024 for GLiNER's rows past 512 tokens.
//!
//! A device pass runs `class` rows of `bucket` tokens. Rows are padded up to the bucket and the
//! batch up to the class, so a model needs at most one CUDA graph per [`PassKey`], captured on
//! first use (cudakit guide section 6: run eagerly once so every product is planned, then
//! capture). The scheme is `ot-whisper`'s batch classes (`ot_whisper::encoder::BATCH_CLASSES`)
//! with a second axis, the row length, because text rows are not all 30 s windows.
//!
//! `MAX_PASS_TOKENS` bounds `class · bucket`, so the activation arena (`crate::arena`) has one
//! size per model whatever the mix: 8 rows of 1024, 16 of 512, 32 of 256 or 64 of 128 or 64.
//! Only a model whose `max_seq_length` passes 512 gets the 1024 bucket (GLiNER, whose DeBERTa-v3
//! has no position table; every BERT-family model here stops at its table's 512).
//!
//! `GraphSlots` is the cache, generic over what is cached so its bookkeeping is tested on the
//! CPU: an entry belongs to one arena generation, and a grown arena (new buffer addresses)
//! invalidates every graph recorded against the old one.

use std::ops::Range;

/// Padded row lengths a pass runs at.
pub const LENGTH_BUCKETS: [usize; 5] = [64, 128, 256, 512, 1024];

/// Rows a pass runs at.
pub(crate) const BATCH_CLASSES: [usize; 7] = [1, 2, 4, 8, 16, 32, 64];

/// Most tokens (`class · bucket`) one pass holds.
pub(crate) const MAX_PASS_TOKENS: usize = 8192;

/// The shape of one device pass: `class` rows of `bucket` tokens.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, PartialOrd, Ord)]
pub struct PassKey {
    /// Rows, one of `BATCH_CLASSES`.
    pub class: usize,
    /// Tokens per row, one of [`LENGTH_BUCKETS`].
    pub bucket: usize,
}

impl PassKey {
    /// Tokens in the pass.
    #[must_use]
    pub(crate) fn tokens(self) -> usize {
        self.class * self.bucket
    }
}

/// The smallest bucket that holds a row of `len` tokens, if any does.
#[must_use]
pub fn length_bucket(len: usize) -> Option<usize> {
    LENGTH_BUCKETS.iter().copied().find(|&b| b >= len.max(1))
}

/// The largest class a pass of `bucket`-token rows may have.
#[must_use]
pub(crate) fn max_class(bucket: usize) -> usize {
    BATCH_CLASSES
        .iter()
        .copied()
        .filter(|&c| c * bucket.max(1) <= MAX_PASS_TOKENS)
        .max()
        .unwrap_or(1)
}

/// The smallest class that holds `rows` rows of `bucket` tokens, if one does.
#[must_use]
pub(crate) fn batch_class(rows: usize, bucket: usize) -> Option<usize> {
    BATCH_CLASSES
        .iter()
        .copied()
        .find(|&c| c >= rows.max(1) && c <= max_class(bucket))
}

/// Every key a model whose rows are at most `max_len` tokens may run.
#[must_use]
pub(crate) fn keys(max_len: usize) -> Vec<PassKey> {
    let top = length_bucket(max_len).unwrap_or(0);
    LENGTH_BUCKETS
        .iter()
        .filter(|&&b| b <= top)
        .flat_map(|&bucket| {
            BATCH_CLASSES
                .iter()
                .filter(move |&&c| c <= max_class(bucket))
                .map(move |&class| PassKey { class, bucket })
        })
        .collect()
}

/// One pass of a batch: its key and the batch rows it carries (`rows.len() <= key.class`).
#[derive(Debug, Clone, PartialEq, Eq)]
pub(crate) struct Pass {
    /// The pass shape.
    pub key: PassKey,
    /// The batch rows, in order.
    pub rows: Range<usize>,
}

/// The passes that run a batch with row `lengths`, in row order: the bucket fits the longest row
/// of the batch and the rows are cut into runs of the largest class that bucket allows. `None`
/// when a row is longer than the largest bucket.
#[must_use]
pub(crate) fn passes(lengths: &[usize]) -> Option<Vec<Pass>> {
    let longest = lengths.iter().copied().max()?;
    let bucket = length_bucket(longest)?;
    let step = max_class(bucket);
    let mut out = Vec::new();
    let mut start = 0;
    while start < lengths.len() {
        let end = (start + step).min(lengths.len());
        let class = batch_class(end - start, bucket)?;
        out.push(Pass {
            key: PassKey { class, bucket },
            rows: start..end,
        });
        start = end;
    }
    Some(out)
}

/// Captured graphs (or anything else per pass shape), each tied to the arena generation it was
/// recorded against.
#[derive(Debug)]
pub(crate) struct GraphSlots<G> {
    // A Vec, not a map: at most 22 keys, and drop order is the insertion order.
    slots: Vec<(PassKey, u64, G)>,
}

impl<G> Default for GraphSlots<G> {
    fn default() -> Self {
        Self { slots: Vec::new() }
    }
}

impl<G> GraphSlots<G> {
    /// The entry for `key` recorded against arena `generation`. Entries of any other generation
    /// are dropped first: their buffers may be gone.
    pub(crate) fn get(&mut self, key: PassKey, generation: u64) -> Option<&G> {
        self.slots.retain(|(_, g, _)| *g == generation);
        self.slots
            .iter()
            .find(|(k, _, _)| *k == key)
            .map(|(_, _, graph)| graph)
    }

    /// Stores `graph` for `key` at `generation`, replacing an older entry.
    pub(crate) fn insert(&mut self, key: PassKey, generation: u64, graph: G) {
        self.slots.retain(|(k, g, _)| *k != key && *g == generation);
        self.slots.push((key, generation, graph));
    }

    /// Entries held.
    #[must_use]
    pub(crate) fn len(&self) -> usize {
        self.slots.len()
    }

    /// Whether no entry is held.
    #[cfg(test)]
    #[must_use]
    pub(crate) fn is_empty(&self) -> bool {
        self.slots.is_empty()
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn every_length_from_1_to_1024_has_the_smallest_bucket_that_holds_it() {
        for len in 1..=1024 {
            let bucket = length_bucket(len).unwrap_or(0);
            assert!(bucket >= len, "{len} in {bucket}");
            let smaller = LENGTH_BUCKETS.iter().filter(|&&b| b < bucket).max();
            assert!(
                smaller.is_none_or(|&b| b < len),
                "{len} fits a smaller bucket"
            );
        }
        assert_eq!(length_bucket(64), Some(64));
        assert_eq!(length_bucket(65), Some(128));
        assert_eq!(length_bucket(512), Some(512));
        assert_eq!(length_bucket(513), Some(1024));
        assert_eq!(length_bucket(1024), Some(1024));
        assert_eq!(length_bucket(1025), None);
    }

    #[test]
    fn classes_stay_inside_the_token_budget() {
        assert_eq!(max_class(1024), 8);
        assert_eq!(max_class(512), 16);
        assert_eq!(max_class(256), 32);
        assert_eq!(max_class(128), 64);
        assert_eq!(max_class(64), 64);
        assert_eq!(batch_class(3, 512), Some(4));
        assert_eq!(batch_class(17, 512), None);
        for key in keys(512) {
            assert!(key.tokens() <= MAX_PASS_TOKENS, "{key:?}");
        }
        // A model limited to 256 tokens never gets a 512 graph.
        assert!(keys(256).iter().all(|k| k.bucket <= 256));
        assert_eq!(keys(512).len(), 7 + 7 + 6 + 5);
        // A model past 512 (GLiNER) gets 1024 graphs of at most 8 rows.
        assert_eq!(keys(1024).len(), 7 + 7 + 6 + 5 + 4);
        for key in keys(1024) {
            assert!(key.tokens() <= MAX_PASS_TOKENS, "{key:?}");
        }
    }

    #[test]
    fn a_large_batch_is_cut_into_passes_that_cover_every_row_once() {
        let lengths: Vec<usize> = (0..40).map(|i| 1 + (i * 37) % 300).collect();
        let passes = passes(&lengths).unwrap_or_default();
        // The longest row is 299 tokens: bucket 512, at most 16 rows a pass.
        assert!(passes.iter().all(|p| p.key.bucket == 512));
        let covered: Vec<usize> = passes.iter().flat_map(|p| p.rows.clone()).collect();
        assert_eq!(covered, (0..40).collect::<Vec<_>>());
        assert_eq!(
            passes.iter().map(|p| p.key.class).collect::<Vec<_>>(),
            vec![16, 16, 8]
        );
        assert!(super::passes(&[1025]).is_none());
        let long = super::passes(&[700, 3, 9]).unwrap_or_default();
        assert_eq!(
            long.iter()
                .map(|p| (p.key, p.rows.clone()))
                .collect::<Vec<_>>(),
            vec![(
                PassKey {
                    class: 4,
                    bucket: 1024
                },
                0..3
            )]
        );
        assert!(super::passes(&[]).is_none());
    }

    #[test]
    fn a_new_arena_generation_drops_every_older_graph() {
        let (a, b) = (
            PassKey {
                class: 1,
                bucket: 64,
            },
            PassKey {
                class: 2,
                bucket: 64,
            },
        );
        let mut slots = GraphSlots::default();
        slots.insert(a, 0, "a0");
        slots.insert(b, 0, "b0");
        assert_eq!(slots.get(a, 0), Some(&"a0"));
        assert_eq!(slots.get(b, 1), None);
        assert!(slots.is_empty());
        slots.insert(a, 1, "a1");
        slots.insert(a, 1, "a1'");
        assert_eq!(slots.len(), 1);
        assert_eq!(slots.get(a, 1), Some(&"a1'"));
    }
}
