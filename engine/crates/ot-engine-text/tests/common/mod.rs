//! The native backends' test world: [`ot_engine_text::fake::tiny`]'s model sets and pool, with
//! a placement that runs the host reference and counts loads, passes and rows.

use std::path::PathBuf;
use std::sync::Arc;
use std::sync::atomic::{AtomicUsize, Ordering};
use std::time::Duration;

use ot_encoder::export::{ExportOptions, Exported, describe_encoder, export_encoder};
use ot_encoder::manifest::{Manifest, WeightDtype};
use ot_encoder::program::ArenaSizes;
use ot_encoder::reference::bert::HostEncoder;
use ot_encoder::runner::Footprint;
use ot_encoder::span::{SpanBackend, SpanBatch, SpanScores};
use ot_encoder::{EncoderBackend, EncoderError, Output, TokenBatch};
use ot_engine_config::TextRole;
use ot_engine_core::{Class, FairnessKey, Readiness};
use ot_engine_gpu::{EvictingGovernor, ModelRegistry};
use ot_engine_text::fake::tiny;
use ot_engine_text::native::{EncoderPool, HostPlacement, Placement, build};
use ot_engine_text::{
    Admit, LaneConfig, Role, RoleSelection, TextService, TextTokenizer, TokenizerOptions,
};

pub(crate) const BULK: Admit = Admit {
    class: Class::Bulk,
    key: FairnessKey([0; 16]),
};

pub(crate) fn texts(v: &[&str]) -> Vec<String> {
    v.iter().map(|s| (*s).to_owned()).collect()
}

fn options(name: &str) -> ExportOptions {
    let info = tiny::info(name);
    ExportOptions {
        dtype: WeightDtype::F32,
        repository: Some(info.id),
        revision: Some(info.revision),
        license: "Apache-2.0".into(),
    }
}

/// What the model computes for `rows`, called directly on the FP32 host encoder.
pub(crate) fn host_output(name: &str, rows: &[Vec<u32>], types: Option<Vec<Vec<u32>>>) -> Output {
    let exported: Exported = export_encoder(&tiny::source(name), &options(name)).unwrap();
    let model = HostEncoder::new(&exported).unwrap();
    let pad = model.manifest().dims.pad_token_id;
    let batch = TokenBatch::from_rows(rows, types.as_deref(), pad).unwrap();
    model.run(&batch).unwrap()
}

/// The device footprint of a tiny set, as the pool computes it before loading.
pub(crate) fn footprint(name: &str) -> Footprint {
    let manifest: Manifest = describe_encoder(&tiny::source(name), &options(name)).unwrap();
    ot_encoder::runner::footprint(&manifest).unwrap()
}

/// The rows (no padding) and token types the set's tokenizer gives `texts`, as pairs after
/// `query` when given.
pub(crate) fn encoded_rows(
    dir: &std::path::Path,
    texts: &[String],
    query: Option<&str>,
) -> (Vec<Vec<u32>>, Option<Vec<Vec<u32>>>) {
    let tok = TextTokenizer::from_file(
        &dir.join("tokenizer.json"),
        &TokenizerOptions {
            max_length: tiny::MAX_TOKENS,
            pad_token: "[PAD]".into(),
        },
    )
    .unwrap();
    let enc = match query {
        Some(q) => tok.encode_pairs(q, texts).unwrap(),
        None => tok.encode_batch(texts).unwrap(),
    };
    let mut rows = Vec::new();
    let mut types = Vec::new();
    for e in enc {
        let n = e.attention_mask.iter().filter(|&&m| m == 1).count();
        rows.push(e.ids[..n].to_vec());
        types.push(e.type_ids[..n].to_vec());
    }
    (rows, Some(types))
}

/// The host reference, counting what the pool asks of it (clones share the counts).
#[derive(Debug, Default, Clone)]
pub(crate) struct CountingPlacement {
    pub opens: Arc<AtomicUsize>,
    pub passes: Arc<AtomicUsize>,
    pub max_rows: Arc<AtomicUsize>,
    /// Span models opened, span passes run and the most rows one span pass held.
    pub span_opens: Arc<AtomicUsize>,
    pub span_passes: Arc<AtomicUsize>,
    pub span_max_rows: Arc<AtomicUsize>,
}

struct CountingSpan {
    inner: Box<dyn SpanBackend>,
    passes: Arc<AtomicUsize>,
    max_rows: Arc<AtomicUsize>,
}

impl SpanBackend for CountingSpan {
    fn manifest(&self) -> &Manifest {
        self.inner.manifest()
    }
    fn scores(&self, batch: &SpanBatch) -> Result<Vec<SpanScores>, EncoderError> {
        self.passes.fetch_add(1, Ordering::SeqCst);
        self.max_rows.fetch_max(batch.len(), Ordering::SeqCst);
        self.inner.scores(batch)
    }
}

struct Counting {
    inner: Box<dyn EncoderBackend>,
    passes: Arc<AtomicUsize>,
    max_rows: Arc<AtomicUsize>,
}

impl EncoderBackend for Counting {
    fn manifest(&self) -> &Manifest {
        self.inner.manifest()
    }
    fn run(&self, batch: &TokenBatch) -> Result<Output, EncoderError> {
        self.passes.fetch_add(1, Ordering::SeqCst);
        self.max_rows.fetch_max(batch.rows(), Ordering::SeqCst);
        self.inner.run(batch)
    }
}

impl Placement for CountingPlacement {
    fn dtype(&self) -> WeightDtype {
        WeightDtype::F32
    }
    fn plan(&self, _arena: ArenaSizes) {}
    fn open(&self, src: &Exported) -> Result<Box<dyn EncoderBackend>, EncoderError> {
        self.opens.fetch_add(1, Ordering::SeqCst);
        Ok(Box::new(Counting {
            inner: HostPlacement.open(src)?,
            passes: Arc::clone(&self.passes),
            max_rows: Arc::clone(&self.max_rows),
        }))
    }
    fn open_span(&self, src: &Exported) -> Result<Box<dyn SpanBackend>, EncoderError> {
        self.span_opens.fetch_add(1, Ordering::SeqCst);
        Ok(Box::new(CountingSpan {
            inner: HostPlacement.open_span(src)?,
            passes: Arc::clone(&self.span_passes),
            max_rows: Arc::clone(&self.span_max_rows),
        }))
    }
}

/// The tiny sets on a counting host placement over a fake 8 GiB card.
pub(crate) struct World {
    pub root: tempfile::TempDir,
    pub governor: Arc<EvictingGovernor>,
    pub registry: ModelRegistry,
    pub placement: CountingPlacement,
    pub pool: EncoderPool,
}

impl World {
    /// Batches wait up to `delay` and hold up to `max_batch` calls.
    pub(crate) fn new(delay: Duration, max_batch: u32) -> Self {
        Self::with_residency(delay, max_batch, Duration::from_secs(120))
    }

    /// [`Self::new`] whose models may be evicted `min_residency` after their last use.
    pub(crate) fn with_residency(delay: Duration, max_batch: u32, min_residency: Duration) -> Self {
        let placement = CountingPlacement::default();
        let (pool, governor, registry) = tiny::pool_with_residency(
            Arc::new(placement.clone()),
            (delay, max_batch),
            min_residency,
        );
        Self {
            root: tempfile::tempdir().unwrap(),
            governor,
            registry,
            placement,
            pool,
        }
    }

    /// The set directory of a tiny model.
    pub(crate) fn dir(&self, name: &str) -> PathBuf {
        tiny::set_dir(self.root.path(), name).unwrap()
    }

    /// A ready service of every role in `roles`.
    pub(crate) fn service(&self, roles: &[(Role, &str)]) -> TextService {
        let sets = tiny::sets(self.root.path(), roles).unwrap();
        let (backends, skipped) = build(Some(&self.pool), &sets, &RoleSelection::All);
        assert!(skipped.is_empty(), "{skipped:?}");
        let ready = Readiness::new();
        ready.set_ready();
        TextService::start(
            backends,
            &RoleSelection::from_config(&[TextRole::All]),
            LaneConfig {
                queue_size: 64,
                workers: 8,
                backfill_min_share: 0.05,
                backfill_max_running: None,
            },
            ready,
        )
        .unwrap()
    }
}
