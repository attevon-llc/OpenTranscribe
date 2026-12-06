//! A batch through any [`Executor`]: cut into passes, padded, run, read back and reassembled.
//!
//! The one driver of the device path, shared by the CUDA backend and the host emulation, so the
//! CPU tests exercise the same pass splitting, padding and row bookkeeping the GPU runs.

use crate::backend::Output;
use crate::batch::TokenBatch;
use crate::error::EncoderError;
use crate::families;
use crate::graph::{self, PassKey};
use crate::heads::device::{TailWeights, Used, concat, finish};
use crate::manifest::Manifest;
use crate::program::{ArenaSizes, Executor, PassInputs, Precision, Program, Readback};
use crate::reference::Stages;

/// The programs of one model, built on first use per [`PassKey`].
#[derive(Debug, Clone)]
pub struct Programs {
    manifest: Manifest,
    precision: Precision,
    built: Vec<Program>,
}

impl Programs {
    /// The programs of `manifest`. The CUDA backend checks [`families::support`] first; the
    /// host emulation runs any width.
    ///
    /// # Errors
    ///
    /// [`EncoderError::Unsupported`] when the head has no device operations.
    pub fn new(manifest: &Manifest) -> Result<Self, EncoderError> {
        Self::at(manifest, Precision::Fp16)
    }

    /// [`Self::new`] in `precision` (what [`Self::arena_sizes`] sizes).
    ///
    /// # Errors
    ///
    /// As [`Self::new`].
    pub fn at(manifest: &Manifest, precision: Precision) -> Result<Self, EncoderError> {
        crate::heads::device::support(manifest).map_err(EncoderError::Unsupported)?;
        Ok(Self {
            manifest: manifest.clone(),
            precision,
            built: Vec::new(),
        })
    }

    /// The precision the programs run in.
    #[must_use]
    pub fn precision(&self) -> Precision {
        self.precision
    }

    /// The model's manifest.
    #[must_use]
    pub fn manifest(&self) -> &Manifest {
        &self.manifest
    }

    /// The program of `key`.
    ///
    /// # Errors
    ///
    /// [`EncoderError::Unsupported`] as [`Self::new`].
    pub fn get(&mut self, key: PassKey) -> Result<&Program, EncoderError> {
        let index = match self.built.iter().position(|p| p.key == key) {
            Some(i) => i,
            None => {
                let program = families::program(&self.manifest, key, self.precision)
                    .map_err(EncoderError::Unsupported)?;
                self.built.push(program);
                self.built.len() - 1
            }
        };
        self.built
            .get(index)
            .ok_or_else(|| EncoderError::Unsupported("no program".into()))
    }

    /// Every key the model may run: rows up to its `max_seq_length`.
    #[must_use]
    pub fn keys(&self) -> Vec<PassKey> {
        graph::keys(self.manifest.max_seq_length)
    }

    /// The arena the largest of the model's passes needs.
    ///
    /// # Errors
    ///
    /// [`EncoderError::Unsupported`] as [`Self::new`].
    pub fn arena_sizes(&mut self) -> Result<ArenaSizes, EncoderError> {
        let mut sizes = ArenaSizes::default();
        for key in self.keys() {
            let precision = self.precision;
            sizes = sizes.max(self.get(key)?.needs_at(precision));
        }
        Ok(sizes)
    }

    /// The tensors the device keeps in FP32.
    ///
    /// # Errors
    ///
    /// [`EncoderError::Unsupported`] as [`Self::new`].
    pub fn f32_weights(&mut self) -> Result<Vec<String>, EncoderError> {
        let key = PassKey {
            class: 1,
            bucket: graph::LENGTH_BUCKETS[0],
        };
        Ok(self.get(key)?.f32_weights())
    }
}

/// What a model takes on the device, known before it loads: what the VRAM governor leases.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Footprint {
    /// Bytes of its weights as [`crate::device::weights::DeviceWeights::upload`] stores them: two
    /// per value, four for the tensors the heads keep in FP32 (four for every value in
    /// [`Precision::Fp32`]).
    pub weights_bytes: u64,
    /// The arena its largest pass needs.
    pub arena: ArenaSizes,
}

/// The device footprint of `manifest`'s model. The manifest's tensor table may be empty
/// ([`crate::export::describe_encoder`]): only the family, dimensions, head and row limit count.
/// The position tables a relative-attention model (MPNet, DeBERTa-v2) derives at upload are
/// not counted: they are known only from the weights. Every BERT, RoBERTa/XLM-R and DistilBERT
/// model has none.
///
/// # Errors
///
/// [`EncoderError::Unsupported`] as [`Programs::new`].
pub fn footprint(manifest: &Manifest) -> Result<Footprint, EncoderError> {
    footprint_at(manifest, Precision::Fp16)
}

/// [`footprint`] in `precision`.
///
/// # Errors
///
/// As [`footprint`].
pub fn footprint_at(manifest: &Manifest, precision: Precision) -> Result<Footprint, EncoderError> {
    let mut programs = Programs::at(manifest, precision)?;
    let keep_f32 = programs.f32_weights()?;
    let weights_bytes = crate::layout::manifest_shapes(manifest)
        .iter()
        .map(|(name, shape)| {
            let width = if precision == Precision::Fp32 || keep_f32.contains(name) {
                4
            } else {
                2
            };
            shape.iter().product::<usize>() as u64 * width
        })
        .sum();
    Ok(Footprint {
        weights_bytes,
        arena: programs.arena_sizes()?,
    })
}

/// The batch's passes, or [`EncoderError::TooLong`] for a row past the largest bucket.
pub(crate) fn plan(batch: &TokenBatch) -> Result<Vec<graph::Pass>, EncoderError> {
    graph::passes(batch.lengths()).ok_or_else(|| EncoderError::TooLong {
        len: batch.lengths().iter().copied().max().unwrap_or(0),
        max: graph::LENGTH_BUCKETS[graph::LENGTH_BUCKETS.len() - 1],
    })
}

/// Uploads one pass's inputs and runs its program, leaving its activations in the arena (the
/// span model reads the last hidden state there).
pub(crate) fn launch<'p, E: Executor + ?Sized>(
    exec: &mut E,
    programs: &'p mut Programs,
    (batch, p): (&TokenBatch, &graph::Pass),
    stages: Option<&mut Stages>,
) -> Result<&'p Program, EncoderError> {
    let inputs = PassInputs::new(
        batch,
        p.rows.clone(),
        p.key,
        programs.manifest.dims.pad_token_id,
        programs.manifest.family.has_token_types(),
    )?;
    exec.upload(&inputs)?;
    let program = programs.get(p.key)?;
    exec.execute(program, stages)?;
    Ok(program)
}

/// Runs one pass's program and reads back what its head left.
fn pass<E: Executor + ?Sized>(
    exec: &mut E,
    programs: &mut Programs,
    (batch, p): (&TokenBatch, &graph::Pass),
    stages: Option<&mut Stages>,
    tail: &TailWeights,
) -> Result<Output, EncoderError> {
    let manifest = programs.manifest.clone();
    let program = launch(exec, programs, (batch, p), stages)?;
    let values = match &program.readback {
        Readback::Scores { logits, scores, .. } => (exec.read(*logits)?, Some(exec.read(*scores)?)),
        Readback::Embeddings { values, .. } => (exec.read(*values)?, None),
        Readback::Tokens { x, .. } => (exec.read(*x)?, None),
    };
    let used = Used {
        lengths: batch.lengths().get(p.rows.clone()).unwrap_or(&[]),
        bucket: p.key.bucket,
    };
    Ok(finish(&manifest, &program.readback, values, used, tail))
}

/// The model's output for `batch` on `exec`.
///
/// # Errors
///
/// [`EncoderError`] when the batch does not fit the model or a pass fails.
pub fn run<E: Executor + ?Sized>(
    exec: &mut E,
    programs: &mut Programs,
    batch: &TokenBatch,
    tail: &TailWeights,
) -> Result<Output, EncoderError> {
    batch.check(&programs.manifest)?;
    let mut parts = Vec::new();
    for p in plan(batch)? {
        parts.push(pass(exec, programs, (batch, &p), None, tail)?);
    }
    concat(parts).ok_or_else(|| EncoderError::Shape("passes of different heads".into()))
}

/// The output and the stage activations (`emb`, `layer<k>`) of a batch that fits one pass, each
/// stage as [`valid_tokens`] (`[Σ len][d]`), the form the host reference's stages are compared in.
///
/// # Errors
///
/// [`EncoderError::Shape`] when the batch needs more than one pass; as [`run`] otherwise.
pub fn stages<E: Executor + ?Sized>(
    exec: &mut E,
    programs: &mut Programs,
    batch: &TokenBatch,
    tail: &TailWeights,
) -> Result<(Stages, Output), EncoderError> {
    batch.check(&programs.manifest)?;
    let passes = plan(batch)?;
    let [only] = passes.as_slice() else {
        return Err(EncoderError::Shape(format!(
            "a stage run takes one pass; this batch needs {}",
            passes.len()
        )));
    };
    let mut raw = Stages::new();
    let output = pass(exec, programs, (batch, only), Some(&mut raw), tail)?;
    let d = programs.manifest.dims.hidden_size;
    let stages = raw
        .into_iter()
        .map(|(name, values)| {
            (
                name,
                valid_tokens(&values, only.key.bucket, batch.lengths(), d),
            )
        })
        .collect();
    Ok((stages, output))
}

/// The valid tokens of every row of `[rows][seq][d]` activations, concatenated: `[Σ len][d]`.
#[must_use]
pub fn valid_tokens(values: &[f32], seq: usize, lengths: &[usize], d: usize) -> Vec<f32> {
    lengths
        .iter()
        .enumerate()
        .flat_map(|(r, &len)| {
            values
                .get(r * seq * d..(r * seq + len) * d)
                .unwrap_or(&[])
                .iter()
                .copied()
        })
        .collect()
}
