//! [`CudaLane`]: the decode lane's device on CUDA, the [`LaneDevice`] that
//! [`crate::lane::WhisperLane`] drives.
//!
//! | [`LaneDevice`] method | Here |
//! |---|---|
//! | `prepare` | one eager step per span, then one captured graph of `steps` steps per span |
//! | `encode_segment` | [`DeviceEncoder::encode`] into the windows' K/V slots |
//! | `write_groups` | the host image's admission (`LaneArrays::start`), then that group's rows uploaded |
//! | `launch` | the span's graph replayed |
//! | `read_state`, `read_group` | downloads of the check's buffers |
//! | `align` | [`DeviceAligner::align`]: the windows' sequences as passes of rows, `walign_*`, the matrices and probabilities home |
//! | `read_capture` | [`DeviceAligner::read_capture`]: a decoding row's capture, one download |
//!
//! A lane built [`CudaLane::with_alignment`] aligns decoded windows in passes of rows outside
//! the step graphs (plan W1, [`super::pass`]), and captures the alignment heads of decoding rows
//! that ask for it inside them.
//!
//! The graphs follow scriptrs' `DecodeLane` (`src/cuda/decoder.rs:895-1266` at `fdc42fd`): a
//! step reads every per-row value from the lane buffers, so one graph per span replays any
//! mix of rows, and the span is the power of two that covers the last active group, so a lone
//! window does not pay for idle groups. Graph capture is cudakit's `Gpu::capture_nonempty`
//! (cudakit guide section 6).

use cudakit::Graph;

use super::DeviceError;
use super::align::DeviceAligner;
use super::decoder::{DeviceDecoder, StepBuffers};
use super::encoder::{CrossSlots, DeviceEncoder};
use super::model::DeviceModel;
use super::state::LaneBuffers;
use crate::align::{AlignMatrix, HeadAttention};
use crate::encoder::{BATCH_CLASSES, attention_flops, gemms};
use crate::input::WindowSource;
use crate::kernels::search::align::ITEM_WORDS;
use crate::lane::device::{AlignWindow, GroupReadback, GroupWrite, LaneDevice, LaneMirror, Launch};
use crate::lane::host::LaneArrays;
use crate::lane::state::LaneShape;
use crate::lane::{LaneError, LaneRules};
use crate::observe::{Direction, Memory, TransferKind};
use crate::reference::align::AlignPost;
use crate::xkv::XkvLayout;

/// Planning throughputs of the gate's estimates: FP16 tensor-core TFLOP/s on
/// the encoder's GEMMs and GB/s of weight and K/V reads in a decode step. Measured tables are to replace
/// them.
const ENCODE_TFLOPS: f64 = 30.0;
const STEP_GBPS: f64 = 700.0;

/// How a [`CudaLane`] launches its steps.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum StepLaunch {
    /// One captured graph per span: the default.
    Graphs,
    /// The step's kernels queued one by one, for comparison with the graphs.
    Eager,
}

/// The CUDA lane device over one [`DeviceModel`].
pub struct CudaLane<'m, 'r> {
    // Graphs first, so they drop before the buffers their replays touch.
    graphs: Vec<(usize, Graph)>,
    launch: StepLaunch,
    steps: usize,
    model: &'m DeviceModel<'r>,
    encoder: DeviceEncoder,
    decoder: DeviceDecoder,
    xkv: CrossSlots,
    buffers: LaneBuffers,
    aligner: Option<DeviceAligner>,
    image: LaneArrays,
}

impl std::fmt::Debug for CudaLane<'_, '_> {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("CudaLane")
            .field("shape", &self.buffers.shape)
            .field("launch", &self.launch)
            .field("graphs", &self.graphs.len())
            .finish_non_exhaustive()
    }
}

impl<'m, 'r> CudaLane<'m, 'r> {
    /// A lane of `shape` over `model` whose windows share `rules`: its buffers, one K/V slot per
    /// group, and an encoder for batches of up to `min(G, 16)` windows.
    ///
    /// # Errors
    ///
    /// [`DeviceError::Shape`] when `shape` is not `model`'s; cudakit's error when an area is not
    /// built for this device or an allocation fails.
    pub fn new(
        model: &'m DeviceModel<'r>,
        shape: LaneShape,
        rules: &LaneRules,
        launch: StepLaunch,
    ) -> Result<Self, DeviceError> {
        let dims = model.dims();
        if shape.layers != dims.decoder_layers
            || shape.d_model != dims.d_model
            || shape.frames != dims.max_source_positions
            || shape.positions != dims.max_target_positions
        {
            return Err(DeviceError::Shape(format!(
                "a lane of {shape:?} for a model of {dims:?}"
            )));
        }
        let runtime = model.runtime();
        let largest = BATCH_CLASSES[BATCH_CLASSES.len() - 1];
        let buffers = LaneBuffers::new(runtime.stream(), shape)?;
        let lane = Self {
            graphs: Vec::new(),
            launch,
            steps: 0,
            encoder: DeviceEncoder::new(model, shape.groups.min(largest))?,
            decoder: DeviceDecoder::new(model, &buffers, rules)?,
            xkv: CrossSlots::new(runtime, XkvLayout::new(&dims, shape.groups))?,
            buffers,
            aligner: None,
            image: LaneArrays::new(shape),
            model,
        };
        runtime.stream().synchronize()?;
        Ok(lane)
    }

    /// The lane with alignment: it captures `heads`, the manifest's `(layer, head)` alignment
    /// heads, in its alignment passes and on decoding rows that ask, and post-processes an
    /// alignment's as `post` says. Call before the lane's graphs are prepared.
    ///
    /// # Errors
    ///
    /// As [`DeviceAligner::new`].
    pub fn with_alignment(
        mut self,
        heads: &[[usize; 2]],
        post: AlignPost,
    ) -> Result<Self, DeviceError> {
        self.aligner = Some(DeviceAligner::new(
            self.model,
            &self.buffers.shape,
            heads,
            post,
        )?);
        self.model.runtime().stream().synchronize()?;
        Ok(self)
    }

    /// The lane with a device front end: windows of device PCM ([`WindowSource::Pcm`]) are
    /// featurised on the device and no feature crosses PCIe.
    ///
    /// # Errors
    ///
    /// As [`super::input::DeviceInput::new`].
    pub fn with_device_input(mut self) -> Result<Self, DeviceError> {
        self.encoder.with_device_input(self.model)?;
        self.model.runtime().stream().synchronize()?;
        Ok(self)
    }

    /// Steps graphs captured so far.
    #[must_use]
    pub fn graphs(&self) -> usize {
        self.graphs.len()
    }

    /// Queues `steps` steps over `span` groups.
    fn enqueue(&mut self, span: usize, steps: usize) -> Result<(), DeviceError> {
        let mut step = StepBuffers {
            lane: &mut self.buffers,
            xkv: &self.xkv,
            aligner: self.aligner.as_mut(),
        };
        for _ in 0..steps {
            self.decoder.enqueue(self.model, &mut step, span)?;
        }
        Ok(())
    }

    /// Captures one graph of `steps` steps over `span` groups.
    fn capture(&mut self, span: usize, steps: usize) -> Result<Graph, DeviceError> {
        let gpu = self.model.runtime().gpu();
        let (decoder, model) = (&mut self.decoder, self.model);
        let mut step = StepBuffers {
            lane: &mut self.buffers,
            xkv: &self.xkv,
            aligner: self.aligner.as_mut(),
        };
        // SAFETY: every buffer the step touches (the lane buffers, the K/V slots, the decoder's
        // scratch, the aligner's capture buffers and the model's weights) is allocated before the
        // capture and never reallocated
        // while the graph lives: the graph is a field of this lane, declared first so it drops
        // before them, and the model outlives the lane by its borrow. Every buffer is used on
        // the runtime's one stream only, and `enqueue` returns errors rather than panicking.
        unsafe {
            gpu.capture_nonempty(|| -> Result<(), DeviceError> {
                for _ in 0..steps {
                    decoder.enqueue(model, &mut step, span)?;
                }
                Ok(())
            })
        }
    }

    /// Expected milliseconds of one step over `span` groups: the decoder's weights, the logits
    /// projection and each group's K/V read once.
    fn step_ms(&self, span: usize) -> f64 {
        let dims = self.model.dims();
        let (d, ffn) = (dims.d_model as f64, dims.decoder_ffn_dim as f64);
        let per_layer = 6.0 * d * d + 2.0 * d * ffn;
        let weights = 2.0 * (dims.decoder_layers as f64 * per_layer + dims.vocab_size as f64 * d);
        let kv = (span * self.xkv.layout.slot_bytes()) as f64;
        (weights + kv) / (STEP_GBPS * 1e6)
    }
}

impl LaneDevice for CudaLane<'_, '_> {
    fn shape(&self) -> &LaneShape {
        &self.buffers.shape
    }

    fn prepare(&mut self, spans: &[usize], steps: usize) -> Result<(), LaneError> {
        self.graphs.clear();
        self.steps = steps;
        for &span in spans {
            // An idle lane: every kernel skips every row, so the eager step only plans the
            // products and loads what a capture may not.
            self.enqueue(span, 1)?;
            if self.launch == StepLaunch::Graphs {
                let graph = self.capture(span, steps)?;
                self.graphs.push((span, graph));
            }
        }
        self.model
            .runtime()
            .stream()
            .synchronize()
            .map_err(DeviceError::from)?;
        Ok(())
    }

    fn encode_segments(&self, _windows: usize) -> usize {
        1
    }

    fn encode_segment(
        &mut self,
        inputs: &[&WindowSource],
        slots: &[usize],
        _segment: usize,
    ) -> Result<(), LaneError> {
        for (batch, slot_batch) in inputs
            .chunks(self.encoder.max_batch())
            .zip(slots.chunks(self.encoder.max_batch()))
        {
            self.encoder
                .encode(self.model, batch, slot_batch, &mut self.xkv)?;
        }
        Ok(())
    }

    fn write_groups(&mut self, writes: &[GroupWrite]) -> Result<(), LaneError> {
        let stream = self.model.runtime().stream();
        for write in writes {
            let g = match write {
                GroupWrite::Start(s) => {
                    if s.capture && self.aligner.is_none() {
                        return Err(LaneError::Fit(
                            "the lane captures no alignment heads".into(),
                        ));
                    }
                    self.image.start(s)?;
                    s.group
                }
                GroupWrite::Clear(g) => {
                    self.image.clear(*g);
                    *g
                }
            };
            if g >= self.buffers.shape.groups {
                return Err(LaneError::Device(format!("group {g} outside the lane")));
            }
            self.buffers.upload_group(stream, &self.image, g)?;
            self.model.observer().transfer(
                Direction::H2d,
                TransferKind::Tokens,
                self.buffers.upload_group_bytes(),
                Memory::Pinned,
            );
        }
        Ok(())
    }

    fn launch(&mut self, span: usize, steps: usize) -> Result<(), LaneError> {
        if steps != self.steps {
            return Err(LaneError::Device(format!(
                "steps of {steps} for a lane prepared for {}",
                self.steps
            )));
        }
        match self.launch {
            StepLaunch::Graphs => {
                let graph = self
                    .graphs
                    .iter()
                    .find(|(s, _)| *s == span)
                    .map(|(_, g)| g)
                    .ok_or_else(|| LaneError::Device(format!("no graph for span {span}")))?;
                graph.launch().map_err(DeviceError::from)?;
            }
            StepLaunch::Eager => self.enqueue(span, steps)?,
        }
        Ok(())
    }

    fn wait(&mut self) -> Result<(), LaneError> {
        self.model
            .runtime()
            .stream()
            .synchronize()
            .map_err(DeviceError::from)?;
        Ok(())
    }

    fn read_state(&mut self, mirror: &mut LaneMirror) -> Result<(), LaneError> {
        let stream = self.model.runtime().stream();
        self.buffers.read_state(stream, mirror)?;
        let bytes = self.buffers.read_state_bytes();
        self.model
            .observer()
            .transfer(Direction::D2h, TransferKind::Tokens, bytes, Memory::Pinned);
        Ok(())
    }

    fn read_group(&mut self, group: usize, out: &mut GroupReadback) -> Result<(), LaneError> {
        let stream = self.model.runtime().stream();
        self.buffers.read_group(stream, group, out)?;
        let bytes = self.buffers.read_group_bytes();
        self.model
            .observer()
            .transfer(Direction::D2h, TransferKind::Tokens, bytes, Memory::Pinned);
        Ok(())
    }

    fn align(&mut self, windows: &[AlignWindow]) -> Result<Vec<AlignMatrix>, LaneError> {
        let aligner = self
            .aligner
            .as_mut()
            .ok_or_else(|| LaneError::Fit("the lane captures no alignment heads".into()))?;
        let matrices = aligner.align(self.model, &mut self.decoder, &self.xkv, windows)?;
        let observer = self.model.observer();
        observer.transfer(
            Direction::H2d,
            TransferKind::Control,
            (windows.len() * ITEM_WORDS * 4) as u64,
            Memory::Pinned,
        );
        // The matrices and the token probabilities of each pass: two copies.
        let probs: usize = matrices.iter().map(|m| m.text_token_probs.len() * 4).sum();
        let all: usize = matrices.iter().map(AlignMatrix::d2h_bytes).sum();
        observer.transfer(
            Direction::D2h,
            TransferKind::Alignment,
            (all - probs) as u64,
            Memory::Pinned,
        );
        observer.transfer(
            Direction::D2h,
            TransferKind::Alignment,
            probs as u64,
            Memory::Pinned,
        );
        Ok(matrices)
    }

    fn read_capture(
        &mut self,
        group: usize,
        positions: usize,
        out: &mut HeadAttention,
    ) -> Result<(), LaneError> {
        let stream = self.model.runtime().stream();
        let row = group * self.buffers.shape.width;
        let aligner = self
            .aligner
            .as_mut()
            .ok_or_else(|| LaneError::Fit("the lane captures no alignment heads".into()))?;
        aligner.read_capture(stream, row, positions, out)?;
        self.model.observer().transfer(
            Direction::D2h,
            TransferKind::Alignment,
            out.d2h_bytes() as u64,
            Memory::Pinned,
        );
        Ok(())
    }

    fn estimate_ms(&self, launch: Launch) -> f64 {
        match launch {
            Launch::Encode {
                windows, segments, ..
            } => {
                let dims = self.model.dims();
                let flops: u64 = gemms(&dims, windows).iter().map(|g| g.flops()).sum::<u64>()
                    + attention_flops(&dims, windows);
                flops as f64 / (ENCODE_TFLOPS * 1e9) / segments.max(1) as f64
            }
            Launch::Step { span, steps } => self.step_ms(span) * steps as f64,
            Launch::Align { tokens, .. } => {
                // One decode per chunk of the decoder scratch's rows over every pass row.
                let rows = self.buffers.shape.rows();
                self.step_ms(self.buffers.shape.groups) * tokens.div_ceil(rows.max(1)) as f64
            }
        }
    }
}
