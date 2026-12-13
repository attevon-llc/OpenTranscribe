//! The row counts each product site can present, so that the one cuBLASLt
//! algorithm of a product is chosen among the algorithms that run at **every** one of them.
//!
//! A product's rows are the batch it is run over: the encoder's `windows × 1500` (or `× 3000`
//! for conv1), the decoder's `span × width`, the mel's `windows × 3001`. A fixed algorithm fixes
//! the tile, the stages and the split-K count, so each output element is summed in the same order
//! whatever the rows are (cuBLAS "GEMM algorithms numerical behavior",
//! <https://docs.nvidia.com/cuda/cublas/index.html>); the sets only bound which algorithms may be
//! picked. A row count outside a set still gets the site's algorithm when cuBLASLt accepts it, and
//! [`super::invariant::InvariantPlans`] refuses the product when it does not, never falling back
//! to another algorithm.

use crate::encoder::BATCH_CLASSES;
use crate::manifest::Dims;
use crate::mel::ROWS_PER_WINDOW;

/// Where a product comes from: one fixed algorithm per [`Site`] and product shape.
#[derive(Debug, Clone, Copy, PartialEq, Eq, PartialOrd, Ord, Hash)]
pub enum Site {
    /// The device log-mel's DFT product.
    Mel,
    /// The encoder's convolutions, projections and the decoder layers' cross K/V of its output.
    Encoder,
    /// The decoder's projections.
    Decoder,
    /// The decoder's logits, FP32 output.
    Logits,
    /// The unfused encoder attention's score and value products (a card without the fused
    /// kernel): one window and one head per product, so its rows are always the window's frames.
    Attention,
}

impl Site {
    /// Every site.
    pub const ALL: [Self; 5] = [
        Self::Mel,
        Self::Encoder,
        Self::Decoder,
        Self::Logits,
        Self::Attention,
    ];

    /// The name in tune files and reports.
    #[must_use]
    pub fn name(self) -> &'static str {
        match self {
            Self::Mel => "mel",
            Self::Encoder => "encoder",
            Self::Decoder => "decoder",
            Self::Logits => "logits",
            Self::Attention => "attention",
        }
    }
}

/// Groups of the widest decode lane the engine configuration allows
/// (`native.lane.groups`, `ot-engine-config`).
const MAX_GROUPS: usize = 64;

/// Rows per group of the widest lane (`native.lane.width`, [`crate::search::MAX_BEAM_SIZE`]).
const MAX_WIDTH: usize = 8;

/// Windows the host featurisation batches ([`crate::mel::device::HOST_FEATURES_BATCH`]).
const MAX_MEL_BATCH: usize = 16;

/// Rows of the engine's default decode lane: 8 groups of beam 5. A full lane is where the
/// decoder spends its steps, so its products are timed there.
const DEFAULT_LANE_ROWS: usize = 40;

/// Windows of the representative batch the encoder and the mel are timed at.
const TIMED_WINDOWS: usize = 8;

/// The row counts of every site.
#[derive(Debug, Clone, Default, PartialEq, Eq)]
pub struct RowSets {
    check: [Vec<usize>; 5],
    timing: [Vec<usize>; 5],
}

fn index(site: Site) -> usize {
    match site {
        Site::Mel => 0,
        Site::Encoder => 1,
        Site::Decoder => 2,
        Site::Logits => 3,
        Site::Attention => 4,
    }
}

fn sorted(mut rows: Vec<usize>) -> Vec<usize> {
    rows.sort_unstable();
    rows.dedup();
    rows
}

impl RowSets {
    /// Every row count a lane the engine may configure can present: encoder batches of 1 to 16
    /// windows of `dims`, decoder spans of up to 64 groups of up to 8 rows (a span is at most the
    /// lane's groups, and every group count is a span of some lane), the mel's batches of up to
    /// 16 windows. Timing uses a batch of 8 windows and the full default decode lane of 40 rows
    /// (beam 5 over 8 groups).
    #[must_use]
    pub fn bounded(dims: &Dims) -> Self {
        let encoder_batches = 1..=BATCH_CLASSES[BATCH_CLASSES.len() - 1];
        let encoder = encoder_batches
            .flat_map(|w| [w * dims.max_source_positions, w * dims.input_frames()])
            .collect();
        let decoder = (1..=MAX_GROUPS)
            .flat_map(|span| (1..=MAX_WIDTH).map(move |width| span * width))
            .collect::<Vec<_>>();
        let mut sets = Self::mel();
        sets.check[index(Site::Encoder)] = sorted(encoder);
        sets.check[index(Site::Decoder)] = sorted(decoder.clone());
        sets.check[index(Site::Logits)] = sorted(decoder);
        sets.timing[index(Site::Encoder)] = vec![TIMED_WINDOWS * dims.max_source_positions];
        sets.timing[index(Site::Decoder)] = vec![DEFAULT_LANE_ROWS];
        sets.timing[index(Site::Logits)] = vec![DEFAULT_LANE_ROWS];
        sets.check[index(Site::Attention)] = vec![dims.max_source_positions];
        sets.timing[index(Site::Attention)] = vec![dims.max_source_positions];
        sets
    }

    /// The row counts of one `site` alone, for a model whose products all run at that site (the
    /// wav2vec2 encoder, whose rows are `clips · frames` of every pass shape). No timing rows:
    /// an algorithm is chosen by the heuristic's order, among those every row count accepts.
    #[must_use]
    pub fn single(site: Site, check: Vec<usize>) -> Self {
        let mut sets = Self::default();
        sets.check[index(site)] = sorted(check);
        sets
    }

    /// Only the mel's batches, for a log-mel that runs without a model.
    #[must_use]
    pub fn mel() -> Self {
        let mut sets = Self::default();
        sets.check[index(Site::Mel)] = Self::mel_batches();
        sets.timing[index(Site::Mel)] = vec![TIMED_WINDOWS * ROWS_PER_WINDOW];
        sets
    }

    fn mel_batches() -> Vec<usize> {
        (1..=MAX_MEL_BATCH).map(|w| w * ROWS_PER_WINDOW).collect()
    }

    /// The row counts the algorithm of a `site` product must be accepted at.
    #[must_use]
    pub fn check(&self, site: Site) -> &[usize] {
        &self.check[index(site)]
    }

    /// The row counts a `site` product's candidates are timed at.
    #[must_use]
    pub fn timing(&self, site: Site) -> &[usize] {
        &self.timing[index(site)]
    }
}

#[cfg(test)]
mod tests {
    use super::{RowSets, Site};
    use crate::manifest::Dims;

    fn turbo() -> Dims {
        Dims {
            num_mel_bins: 128,
            max_source_positions: 1500,
            max_target_positions: 448,
            d_model: 1280,
            encoder_layers: 32,
            decoder_layers: 4,
            encoder_attention_heads: 20,
            decoder_attention_heads: 20,
            encoder_ffn_dim: 5120,
            decoder_ffn_dim: 5120,
            vocab_size: 51866,
        }
    }

    #[test]
    fn the_decoder_covers_every_span_of_every_configurable_lane() {
        let sets = RowSets::bounded(&turbo());
        let rows = sets.check(Site::Decoder);
        // A lone window of any width, the default lane of 8 groups at beam 5 and its spans, a
        // lane of 3 groups at beam 5 (spans 1, 2, 3) and the widest lane's largest span.
        for wanted in [1, 5, 8, 10, 15, 20, 40, 8 * 64] {
            assert!(rows.contains(&wanted), "{wanted} rows missing");
        }
        assert_eq!(rows.first(), Some(&1));
        assert_eq!(rows.last(), Some(&(64 * 8)));
        assert!(
            rows.windows(2).all(|w| w[0] < w[1]),
            "sorted, no duplicates"
        );
        assert_eq!(rows, sets.check(Site::Logits));
    }

    #[test]
    fn one_site_alone_keeps_its_rows_sorted_and_the_other_sites_empty() {
        let sets = RowSets::single(Site::Encoder, vec![30, 10, 30, 20]);
        assert_eq!(sets.check(Site::Encoder), [10, 20, 30]);
        assert!(sets.timing(Site::Encoder).is_empty());
        assert!(sets.check(Site::Decoder).is_empty());
    }

    #[test]
    fn the_encoder_covers_both_row_units_of_every_batch() {
        let sets = RowSets::bounded(&turbo());
        let rows = sets.check(Site::Encoder);
        // Windows x 1500 positions (every layer), windows x 3000 frames (conv1).
        for wanted in [1500, 3000, 8 * 1500, 16 * 1500, 16 * 3000] {
            assert!(rows.contains(&wanted), "{wanted} rows missing");
        }
        assert_eq!(sets.check(Site::Mel).first(), Some(&3001));
        assert_eq!(sets.check(Site::Mel).last(), Some(&(16 * 3001)));
    }

    #[test]
    fn timing_names_one_representative_batch_per_site() {
        let sets = RowSets::bounded(&turbo());
        assert_eq!(sets.timing(Site::Encoder), [8 * 1500]);
        assert_eq!(sets.timing(Site::Mel), [8 * 3001]);
        assert_eq!(sets.timing(Site::Decoder), [40]);
        assert_eq!(sets.check(Site::Attention), [1500]);
        assert_eq!(sets.timing(Site::Attention), [1500]);
    }

    #[test]
    fn the_mel_alone_has_no_other_site() {
        let sets = RowSets::mel();
        assert_eq!(
            sets.check(Site::Mel),
            RowSets::bounded(&turbo()).check(Site::Mel)
        );
        for site in [Site::Encoder, Site::Decoder, Site::Logits, Site::Attention] {
            assert!(sets.check(site).is_empty() && sets.timing(site).is_empty());
        }
    }
}
