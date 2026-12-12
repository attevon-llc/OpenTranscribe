//! wav2vec2 sequence classification and CTC on the device: the `nn` kernels, the reused Whisper
//! areas and cuBLASLt products (the CTC head is in the word aligner).
//!
//! One clip at a time, in the order of the host reference ([`crate::reference::wav2vec2`]) with
//! FP16 storage between operations and FP32 accumulation inside every product and norm:
//!
//! 1. the clip normalised on the host (`f64` statistics) and uploaded as FP16;
//! 2. per feature convolution `nconv_im2col1d`, a product (no bias), `nconv_groupnorm_time` after
//!    the first, `wgelu_erf`;
//! 3. `wenc_layernorm` over the last convolution's channels and the projection product;
//! 4. `nconv_grouped` (the positional convolution, weight norm folded at export), `wgelu_erf`,
//!    `wenc_add_layernorm` with the encoder norm;
//! 5. per post-LN layer: the fused QKV product, `wattn_enc_flash_f16` (heads of 64, scale 1/8,
//!    every key valid), the output product, `wenc_add_layernorm`, the MLP products with
//!    `wgelu_erf`, `wenc_add_layernorm`;
//! 6. the projector product, `npool_mean` over the frames into FP32, then the classifier (2 × 256
//!    multiply-adds) and the softmax on the host from that one downloaded row, where a launch and
//!    a degenerate two-column product would cost more than the arithmetic. A CTC head instead
//!    runs `lm_head` as one product over every frame (`[frames, vocab]`, FP16) and downloads it.
//!
//! **First convolution.** Its im2col operand has `k · c_in` = 10 columns, rows of 20 bytes, below
//! cuBLASLt's 16-byte alignment for FP16 operands (cudakit guide section 5). The weight is
//! padded with zero taps to a multiple of 8 at upload and the clip with as many zero samples at
//! its end: the frame count is unchanged (`floor((n + p - (k + p)) / s) + 1`) and the extra taps
//! add exact zeros, so the output is the unpadded convolution's.
//!
//! The pass runs eagerly on the runtime's stream; scratch is sized once for the manifest's
//! longest clip ([`crate::audio::MAX_CLIP_SECONDS`], about 0.2 GB at 20 s) and serialised by a
//! mutex, as the backend trait requires (`Send + Sync`, one stream).

use std::collections::HashMap;
use std::sync::Mutex;

use cudakit::cudarc::driver::{CudaSlice, CudaView, CudaViewMut};
use cudakit::{Library, Matmul, MatmulCache, Operands, Output as MatmulOutput};
use half::f16;
use ot_nn::kernels::NnRuntime;
use ot_nn::kernels::conv::{ChannelAffine, ConvKernels};
use ot_nn::kernels::pool::PoolKernels;
use ot_nn::reference::conv::{ChannelNorm, Conv1d, GroupedConv};
use ot_whisper::kernels::attn::EncoderAttention;
use ot_whisper::kernels::enc::{EncoderGlue, Gelu, Norm};
use ot_whisper::reference::attn::EncAttention;

use crate::audio::{AudioBatch, AudioDims, normalize};
use crate::backend::{AudioBackend, Output};
use crate::device::addmm_f16;
use crate::error::EncoderError;
use crate::head::{Activation, Head};
use crate::heads::classify;
use crate::layout::{self, part, w2v};
use crate::manifest::Manifest;
use crate::reference::ops::linear as host_linear;
use crate::reference::wav2vec2::GROUP_NORM_EPS;
use crate::weights::TensorSource;

/// Warps per block of the fused attention, as the Whisper encoder (46,080 bytes of shared
/// memory).
const ATTN_WARPS: usize = 4;

/// Columns of an FP16 product operand that keep its rows on a 16-byte boundary.
const ALIGN_HALVES: usize = 8;

/// The first convolution's kernel width after padding with zero taps.
#[must_use]
pub fn padded_kernel(k: usize) -> usize {
    k.div_ceil(ALIGN_HALVES) * ALIGN_HALVES
}

/// A `[out, k]` single-channel convolution weight with zero taps appended to `[out, k_pad]`.
#[must_use]
pub fn pad_taps(w: &[f32], k: usize, k_pad: usize) -> Vec<f32> {
    w.chunks_exact(k.max(1))
        .flat_map(|row| {
            row.iter()
                .copied()
                .chain(std::iter::repeat_n(0.0, k_pad - k))
        })
        .collect()
}

/// Element counts of the scratch for one clip of `samples`: `[wave, wide, mid, x]` (`a` and `b`
/// are `mid` each, `p` and `q` are `x` each).
#[must_use]
pub fn scratch_lens(manifest: &Manifest, audio: &AudioDims, samples: usize) -> [usize; 4] {
    let d = manifest.dims.hidden_size;
    let (mut frames, mut c_in) = (samples, 1);
    let (mut wide, mut conv_out) = (0usize, 0usize);
    for (i, c) in audio.conv.iter().enumerate() {
        let k = if i == 0 {
            padded_kernel(c.kernel)
        } else {
            c.kernel
        };
        frames = if frames < c.kernel {
            0
        } else {
            (frames - c.kernel) / c.stride + 1
        };
        wide = wide.max(frames * k * c_in);
        conv_out = conv_out.max(frames * c.channels);
        c_in = c.channels;
    }
    let ffn = manifest.dims.intermediate_size;
    let head_width = match &manifest.head {
        Head::MeanClassify { proj, .. } => *proj,
        Head::Ctc { vocab, .. } => vocab.len(),
        _ => 0,
    };
    let wide = wide.max(frames * 3 * d).max(frames * ffn);
    let mid = conv_out.max(frames * d).max(frames * head_width);
    let wave = samples + padded_kernel(audio.conv.first().map_or(0, |c| c.kernel));
    [wave, wide, mid, frames * d]
}

/// Device bytes [`DeviceWav2vec2::new`] allocates for `manifest`: every weight in FP16 (the first
/// convolution at [`padded_kernel`] taps) and the scratch of the manifest's longest clip. What
/// the driver and libraries add (the context, the kernel modules, cuBLASLt's workspace) is not
/// in it: it is the part the model's own shapes decide.
///
/// # Errors
///
/// [`EncoderError::Shape`] for a manifest that is not an audio model.
pub fn device_bytes(manifest: &Manifest) -> Result<u64, EncoderError> {
    let audio = manifest
        .audio
        .as_ref()
        .ok_or_else(|| EncoderError::Shape("not an audio model".into()))?;
    let first = w2v::conv_w(0);
    let weights: usize = layout::manifest_shapes(manifest)
        .iter()
        .map(|(name, shape)| match (name == &first, audio.conv.first()) {
            (true, Some(c)) => shape[0] * padded_kernel(c.kernel),
            _ => shape.iter().product(),
        })
        .sum();
    let [wave, wide, mid, x] = scratch_lens(manifest, audio, manifest.max_seq_length);
    let halves = [wave, wide, mid, mid, x, x]
        .map(|n| n.max(1))
        .iter()
        .sum::<usize>();
    let proj = match &manifest.head {
        Head::MeanClassify { proj, .. } => *proj,
        _ => 0,
    };
    let bytes = 2 * (weights + halves) + 4 + 4 * proj.max(1);
    Ok(bytes as u64)
}

/// The scratch of one pass.
#[derive(Debug)]
struct Scratch {
    wave: CudaSlice<u16>,
    wide: CudaSlice<u16>,
    a: CudaSlice<u16>,
    b: CudaSlice<u16>,
    p: CudaSlice<u16>,
    q: CudaSlice<u16>,
    lens: CudaSlice<u32>,
    pooled: CudaSlice<f32>,
}

/// The loaded kernels.
#[derive(Debug)]
struct Kernels {
    glue: EncoderGlue,
    gelu: Gelu,
    attn: EncoderAttention,
    conv: ConvKernels,
    pool: PoolKernels,
}

/// What runs after the encoder.
#[derive(Debug)]
enum DeviceHead {
    /// The projector and the mean on the device, the classifier on the host.
    Classify {
        labels: Vec<String>,
        activation: Activation,
        proj: usize,
        classifier: (Vec<f32>, Vec<f32>),
    },
    /// `lm_head` over every frame on the device.
    Ctc { vocab: usize },
}

/// A wav2vec2 classifier or CTC model on one GPU.
#[derive(Debug)]
pub struct DeviceWav2vec2 {
    manifest: Manifest,
    audio: AudioDims,
    head: DeviceHead,
    weights: HashMap<String, CudaSlice<u16>>,
    plans: MatmulCache,
    kernels: Kernels,
    scratch: Mutex<Scratch>,
    // declared last so the buffers above drop before the context
    runtime: NnRuntime,
}

fn device(e: impl std::fmt::Display) -> EncoderError {
    EncoderError::Device(e.to_string())
}

fn u32_of(n: usize) -> Result<u32, EncoderError> {
    u32::try_from(n).map_err(device)
}

impl DeviceWav2vec2 {
    /// Opens visible device `ordinal` (`CUDA_VISIBLE_DEVICES` decides which host card) and
    /// loads `src` on it, as [`Self::new`].
    ///
    /// # Errors
    ///
    /// [`EncoderError::Device`] when the device cannot be opened, then [`Self::new`]'s.
    pub fn open(ordinal: usize, src: &dyn TensorSource) -> Result<Self, EncoderError> {
        let runtime = NnRuntime::open(ordinal, cudakit::Options::default()).map_err(device)?;
        Self::new(runtime, src)
    }

    /// Uploads `src` as FP16 to `runtime`'s device, loads the kernels, prepares cuBLASLt and
    /// allocates the scratch of the manifest's longest clip.
    ///
    /// # Errors
    ///
    /// [`EncoderError::Weights`] for a model that is not a wav2vec2 classifier or CTC model, or a
    /// tensor that cannot be read; [`EncoderError::Device`] when an area is not built for this device (the
    /// fused attention needs sm_80) or the driver fails.
    pub fn new(runtime: NnRuntime, src: &dyn TensorSource) -> Result<Self, EncoderError> {
        let manifest = src.manifest().clone();
        let audio = manifest
            .audio
            .clone()
            .ok_or_else(|| EncoderError::Shape("not an audio model".into()))?;
        let head = match manifest.head.clone() {
            Head::MeanClassify {
                proj,
                labels,
                activation,
            } => DeviceHead::Classify {
                labels,
                activation,
                proj,
                classifier: (
                    src.tensor_f32(layout::HEAD_CLS_W)?,
                    src.tensor_f32(layout::HEAD_CLS_B)?,
                ),
            },
            Head::Ctc { vocab, .. } => DeviceHead::Ctc { vocab: vocab.len() },
            _ => return Err(EncoderError::Shape("not a wav2vec2 model".into())),
        };
        let proj = match &head {
            DeviceHead::Classify { proj, .. } => *proj,
            DeviceHead::Ctc { .. } => 0,
        };
        runtime.gpu().prepare(Library::CublasLt).map_err(device)?;
        let stream = runtime.gpu().stream().clone();
        let mut weights = HashMap::new();
        for (name, _) in layout::manifest_shapes(&manifest) {
            let mut values = src.tensor_f32(&name)?;
            if name == w2v::conv_w(0) {
                let k = audio.conv.first().map_or(1, |c| c.kernel);
                values = pad_taps(&values, k, padded_kernel(k));
            }
            let bits: Vec<u16> = values.iter().map(|v| f16::from_f32(*v).to_bits()).collect();
            weights.insert(name, stream.clone_htod(&bits).map_err(device)?);
        }
        let kernels = Kernels {
            glue: EncoderGlue::load(&runtime).map_err(device)?,
            gelu: Gelu::load(&runtime).map_err(device)?,
            attn: EncoderAttention::load(&runtime, ATTN_WARPS).map_err(device)?,
            conv: ConvKernels::load(&runtime).map_err(device)?,
            pool: PoolKernels::load(&runtime).map_err(device)?,
        };
        let [wave, wide, mid, x] = scratch_lens(&manifest, &audio, manifest.max_seq_length);
        let alloc = |n: usize| stream.alloc_zeros::<u16>(n.max(1)).map_err(device);
        let scratch = Scratch {
            wave: alloc(wave)?,
            wide: alloc(wide)?,
            a: alloc(mid)?,
            b: alloc(mid)?,
            p: alloc(x)?,
            q: alloc(x)?,
            lens: stream.alloc_zeros::<u32>(1).map_err(device)?,
            pooled: stream.alloc_zeros::<f32>(proj.max(1)).map_err(device)?,
        };
        stream.synchronize().map_err(device)?;
        Ok(Self {
            manifest,
            audio,
            head,
            weights,
            plans: MatmulCache::new(None),
            kernels,
            scratch: Mutex::new(scratch),
            runtime,
        })
    }

    fn get(&self, name: &str) -> Result<CudaView<'_, u16>, EncoderError> {
        self.weights
            .get(name)
            .map(CudaSlice::as_view)
            .ok_or_else(|| EncoderError::Shape(format!("no tensor `{name}`")))
    }

    /// `y = round(x · wᵀ + b)` over `rows` rows, FP16, the bias in the cuBLASLt epilogue (as
    /// `ot_whisper::cuda::gemm`).
    fn linear(
        &self,
        rows: usize,
        x: &CudaView<'_, u16>,
        (w, b): (&CudaView<'_, u16>, Option<&CudaView<'_, u16>>),
        y: &mut CudaViewMut<'_, u16>,
    ) -> Result<(), EncoderError> {
        let gpu = self.runtime.gpu();
        let (outputs, inputs) =
            ot_whisper::cuda::gemm::shape(rows, x.len(), w.len(), y.len()).map_err(device)?;
        let spec =
            Matmul::linear(rows, outputs, inputs, Operands::F16).with_output(MatmulOutput::F16);
        addmm_f16(
            gpu,
            |gpu, spec| self.plans.plan(gpu, spec),
            spec,
            (x, w, b),
            y,
        )
    }

    fn pair(
        &self,
        w: &str,
        b: &str,
    ) -> Result<(CudaView<'_, u16>, CudaView<'_, u16>), EncoderError> {
        Ok((self.get(w)?, self.get(b)?))
    }

    fn norm<'a>(&self, pair: &'a (CudaView<'a, u16>, CudaView<'a, u16>)) -> Norm<'a> {
        Norm {
            w: &pair.0,
            b: &pair.1,
            eps: self.manifest.dims.layer_norm_eps as f32,
        }
    }

    /// The one-item length buffer the masked kernels read, set to `frames`.
    fn set_len(&self, lens: &mut CudaSlice<u32>, frames: usize) -> Result<(), EncoderError> {
        self.runtime
            .gpu()
            .stream()
            .memcpy_htod(&[u32_of(frames)?], &mut lens.slice_mut(..1))
            .map_err(device)
    }

    /// Steps 1-3: the clip into `s.p` as `[frames][d]`; returns the frame count.
    fn front(&self, s: &mut Scratch, clip: &[f32]) -> Result<usize, EncoderError> {
        let stream = self.runtime.gpu().stream();
        let k = &self.kernels;
        let first = self
            .audio
            .conv
            .first()
            .ok_or_else(|| EncoderError::Shape("no convolution".into()))?;
        let k0 = padded_kernel(first.kernel);
        let mut wave: Vec<u16> = if self.audio.normalize {
            normalize(clip)
        } else {
            clip.to_vec()
        }
        .iter()
        .map(|v| f16::from_f32(*v).to_bits())
        .collect();
        wave.resize(clip.len() + k0 - first.kernel, 0);
        stream
            .memcpy_htod(&wave, &mut s.wave.slice_mut(..wave.len()))
            .map_err(device)?;
        let (mut frames, mut c_in) = (wave.len(), 1);
        let mut in_a = false; // where the current activation lives: `b` (false) or `a`
        for (i, layer) in self.audio.conv.iter().enumerate() {
            let shape = Conv1d {
                batch: 1,
                c_in,
                frames_in: frames,
                k: if i == 0 { k0 } else { layer.kernel },
                stride: layer.stride,
                pad: 0,
            };
            let out_frames = shape.frames_out();
            let cols_len = out_frames * shape.k * c_in;
            let out_len = out_frames * layer.channels;
            let w = self.get(&w2v::conv_w(i))?;
            let mut cols = s.wide.slice_mut(..cols_len);
            if i == 0 {
                let src = s.wave.slice(..wave.len());
                k.conv
                    .im2col1d(stream, &src, &mut cols, shape)
                    .map_err(device)?;
                let mut raw = s.a.slice_mut(..out_len);
                self.linear(out_frames, &cols.as_view(), (&w, None), &mut raw)?;
                let affine = self.pair(w2v::CONV_NORM_W, w2v::CONV_NORM_B)?;
                let norm = ChannelNorm {
                    batch: 1,
                    channels: layer.channels,
                    frames: out_frames,
                    eps: GROUP_NORM_EPS,
                };
                let ch = ChannelAffine {
                    w: &affine.0,
                    b: &affine.1,
                };
                let mut out = s.b.slice_mut(..out_len);
                self.set_len(&mut s.lens, out_frames)?;
                k.conv
                    .groupnorm_time(
                        stream,
                        (&raw.as_view(), ch, &s.lens.slice(..1)),
                        &mut out,
                        norm,
                    )
                    .map_err(device)?;
                k.gelu.launch(stream, &mut out).map_err(device)?;
                in_a = false;
            } else {
                let (cur, next) = if in_a {
                    (&s.a, &mut s.b)
                } else {
                    (&s.b, &mut s.a)
                };
                let src = cur.slice(..frames * c_in);
                k.conv
                    .im2col1d(stream, &src, &mut cols, shape)
                    .map_err(device)?;
                let mut out = next.slice_mut(..out_len);
                self.linear(out_frames, &cols.as_view(), (&w, None), &mut out)?;
                k.gelu.launch(stream, &mut out).map_err(device)?;
                in_a = !in_a;
            }
            (frames, c_in) = (out_frames, layer.channels);
        }
        let d = self.manifest.dims.hidden_size;
        let (cur, next) = if in_a {
            (&s.a, &mut s.b)
        } else {
            (&s.b, &mut s.a)
        };
        let src = cur.slice(..frames * c_in);
        let mut normed = next.slice_mut(..frames * c_in);
        let ln = self.pair(w2v::PROJ_LN_W, w2v::PROJ_LN_B)?;
        k.glue
            .layernorm(stream, &src, self.norm(&ln), &mut normed)
            .map_err(device)?;
        let proj = self.pair(w2v::PROJ_W, w2v::PROJ_B)?;
        let mut x = s.p.slice_mut(..frames * d);
        self.linear(frames, &normed.as_view(), (&proj.0, Some(&proj.1)), &mut x)?;
        Ok(frames)
    }

    /// Step 4: positions added and the encoder norm, leaving the layers' input in `s.q`.
    fn positions(&self, s: &mut Scratch, frames: usize) -> Result<(), EncoderError> {
        let stream = self.runtime.gpu().stream();
        let d = self.manifest.dims.hidden_size;
        let (w, b) = self.pair(w2v::POS_CONV_W, w2v::POS_CONV_B)?;
        let shape = GroupedConv {
            batch: 1,
            channels: d,
            groups: self.audio.pos_conv_groups,
            frames_in: frames,
            k: self.audio.pos_conv_kernel,
            pad: self.audio.pos_conv_kernel / 2,
        };
        if shape.frames_out() != frames {
            return Err(EncoderError::Shape(format!(
                "the positional convolution gives {} frames for {frames}",
                shape.frames_out()
            )));
        }
        let mut x = s.p.slice_mut(..frames * d);
        let mut pos = s.q.slice_mut(..frames * d);
        self.set_len(&mut s.lens, frames)?;
        self.kernels
            .conv
            .grouped(
                stream,
                (&x.as_view(), &w, &b, &s.lens.slice(..1)),
                &mut pos,
                shape,
            )
            .map_err(device)?;
        self.kernels.gelu.launch(stream, &mut pos).map_err(device)?;
        let ln = self.pair(w2v::ENC_LN_W, w2v::ENC_LN_B)?;
        self.kernels
            .glue
            .add_layernorm(stream, &mut x, &mut pos, self.norm(&ln))
            .map_err(device)
    }

    /// Step 5, one post-LN layer: its input in `s.q` on entry and its output there on exit.
    fn layer(&self, s: &mut Scratch, frames: usize, i: usize) -> Result<(), EncoderError> {
        let stream = self.runtime.gpu().stream();
        let dims = &self.manifest.dims;
        let (d, rows) = (dims.hidden_size, frames);
        let p_ = |name: &str| layout::layer(i, name);
        let mut h = s.q.slice_mut(..rows * d);
        let mut t = s.p.slice_mut(..rows * d);
        let mut qkv = s.wide.slice_mut(..rows * 3 * d);
        let w = self.pair(&p_(part::QKV_W), &p_(part::QKV_B))?;
        self.linear(rows, &h.as_view(), (&w.0, Some(&w.1)), &mut qkv)?;
        let mut att = s.a.slice_mut(..rows * d);
        let shape = EncAttention {
            batch: 1,
            frames,
            d,
        };
        self.kernels
            .attn
            .launch(stream, &qkv.as_view(), &mut att, shape)
            .map_err(device)?;
        let w = self.pair(&p_(part::OUT_W), &p_(part::OUT_B))?;
        self.linear(rows, &att.as_view(), (&w.0, Some(&w.1)), &mut t)?;
        let ln = self.pair(&p_(part::ATTN_LN_W), &p_(part::ATTN_LN_B))?;
        // h = h + attn; t = LN(h): the post-LN residual, its result in `t`
        self.kernels
            .glue
            .add_layernorm(stream, &mut h, &mut t, self.norm(&ln))
            .map_err(device)?;
        let mut hidden = s.wide.slice_mut(..rows * dims.intermediate_size);
        let w = self.pair(&p_(part::FC1_W), &p_(part::FC1_B))?;
        self.linear(rows, &t.as_view(), (&w.0, Some(&w.1)), &mut hidden)?;
        self.kernels
            .gelu
            .launch(stream, &mut hidden)
            .map_err(device)?;
        let w = self.pair(&p_(part::FC2_W), &p_(part::FC2_B))?;
        self.linear(rows, &hidden.as_view(), (&w.0, Some(&w.1)), &mut h)?;
        let ln = self.pair(&p_(part::MLP_LN_W), &p_(part::MLP_LN_B))?;
        // t = t + mlp; h = LN(t): the layer's output back in `q`
        self.kernels
            .glue
            .add_layernorm(stream, &mut t, &mut h, self.norm(&ln))
            .map_err(device)
    }

    /// Step 6 on the device: the projector and the mean over frames, downloaded.
    fn pooled(
        &self,
        s: &mut Scratch,
        frames: usize,
        proj: usize,
    ) -> Result<Vec<f32>, EncoderError> {
        let stream = self.runtime.gpu().stream();
        let d = self.manifest.dims.hidden_size;
        let h = s.q.slice(..frames * d);
        let mut projected = s.a.slice_mut(..frames * proj);
        let w = self.pair(layout::HEAD_POOL_W, layout::HEAD_POOL_B)?;
        self.linear(frames, &h, (&w.0, Some(&w.1)), &mut projected)?;
        self.set_len(&mut s.lens, frames)?;
        let mut pooled = s.pooled.slice_mut(..proj);
        self.kernels
            .pool
            .mean(
                stream,
                (&projected.as_view(), &s.lens.slice(..1)),
                &mut pooled,
                (frames, proj),
            )
            .map_err(device)?;
        stream.clone_dtoh(&pooled).map_err(device)
    }

    /// The CTC head on the device: `lm_head` over every frame, downloaded and widened,
    /// `[frames][vocab]`.
    fn frame_logits(
        &self,
        s: &mut Scratch,
        frames: usize,
        vocab: usize,
    ) -> Result<Vec<f32>, EncoderError> {
        let d = self.manifest.dims.hidden_size;
        let h = s.q.slice(..frames * d);
        let mut logits = s.a.slice_mut(..frames * vocab);
        let w = self.pair(layout::HEAD_CLS_W, layout::HEAD_CLS_B)?;
        self.linear(frames, &h, (&w.0, Some(&w.1)), &mut logits)?;
        let bits = self
            .runtime
            .gpu()
            .stream()
            .clone_dtoh(&logits)
            .map_err(device)?;
        Ok(bits
            .into_iter()
            .map(|b| f16::from_bits(b).to_f32())
            .collect())
    }

    /// Steps 1-5 of one clip under the scratch lock, then `head` over the hidden state left in
    /// `s.q` and its frame count.
    fn with_encoded<T>(
        &self,
        clip: &[f32],
        head: impl FnOnce(&mut Scratch, usize) -> Result<T, EncoderError>,
    ) -> Result<T, EncoderError> {
        let mut guard = self
            .scratch
            .lock()
            .map_err(|_| EncoderError::Device("scratch lock poisoned".into()))?;
        let s = &mut *guard;
        let frames = self.front(s, clip)?;
        if frames != self.audio.frames(clip.len()) {
            return Err(EncoderError::Shape(format!(
                "{frames} frames on the device, {} expected",
                self.audio.frames(clip.len())
            )));
        }
        self.positions(s, frames)?;
        for i in 0..self.manifest.dims.num_layers {
            self.layer(s, frames, i)?;
        }
        head(s, frames)
    }

    /// The pooled projector output `[proj]` of one clip: the device pass up to the head.
    ///
    /// # Errors
    ///
    /// [`EncoderError::Shape`] for a CTC model; [`EncoderError::Device`] when a launch or copy
    /// fails.
    pub fn pool_clip(&self, clip: &[f32]) -> Result<Vec<f32>, EncoderError> {
        let DeviceHead::Classify { proj, .. } = &self.head else {
            return Err(EncoderError::Shape("pooling a CTC model".into()));
        };
        self.with_encoded(clip, |s, frames| self.pooled(s, frames, *proj))
    }
}

impl AudioBackend for DeviceWav2vec2 {
    fn manifest(&self) -> &Manifest {
        &self.manifest
    }

    fn run(&self, batch: &AudioBatch) -> Result<Output, EncoderError> {
        batch.check(&self.manifest)?;
        match &self.head {
            DeviceHead::Classify {
                labels,
                activation,
                proj,
                classifier,
            } => {
                let mut logits = Vec::with_capacity(batch.rows() * labels.len());
                for row in 0..batch.rows() {
                    let pooled = self.pool_clip(batch.clip(row))?;
                    logits.extend(host_linear(
                        &pooled,
                        *proj,
                        &classifier.0,
                        Some(&classifier.1),
                    ));
                }
                let scores = classify::activate(&logits, labels.len(), *activation);
                Ok(Output::Scores {
                    labels: labels.clone(),
                    logits,
                    scores,
                })
            }
            DeviceHead::Ctc { vocab } => {
                let mut logits = Vec::new();
                for row in 0..batch.rows() {
                    logits.extend(self.with_encoded(batch.clip(row), |s, frames| {
                        self.frame_logits(s, frames, *vocab)
                    })?);
                }
                Ok(Output::Frames {
                    vocab: *vocab,
                    logits,
                })
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::audio::ConvLayer;
    use ot_nn::reference::conv::im2col1d;

    #[test]
    fn zero_taps_and_zero_samples_leave_the_first_convolution_unchanged() {
        // The device's padded first convolution against the plain one, on the host reference.
        let (k, stride, n, c_out) = (10, 5, 437, 3);
        let x: Vec<f32> = (0..n).map(|i| (i as f32 * 0.37).sin()).collect();
        let w: Vec<f32> = (0..c_out * k).map(|i| (i as f32 * 0.11).cos()).collect();
        let plain = Conv1d {
            batch: 1,
            c_in: 1,
            frames_in: n,
            k,
            stride,
            pad: 0,
        };
        let want = host_linear(&im2col1d(&x, plain), k, &w, None);
        let kp = padded_kernel(k);
        assert_eq!(kp, 16);
        let mut xp = x.clone();
        xp.resize(n + kp - k, 0.0);
        let padded = Conv1d {
            frames_in: xp.len(),
            k: kp,
            ..plain
        };
        assert_eq!(padded.frames_out(), plain.frames_out());
        let got = host_linear(&im2col1d(&xp, padded), kp, &pad_taps(&w, k, kp), None);
        assert_eq!(got, want);
    }

    fn base_manifest(audio: AudioDims) -> Manifest {
        use crate::config::{Dims, Family};
        use crate::manifest::{MANIFEST_FORMAT, Source, WeightDtype};
        Manifest {
            format: MANIFEST_FORMAT.into(),
            family: Family::Wav2vec2,
            dims: Dims {
                hidden_size: 768,
                num_layers: 12,
                num_heads: 12,
                intermediate_size: 3072,
                vocab_size: 0,
                max_position_embeddings: 0,
                type_vocab_size: 0,
                layer_norm_eps: 1e-5,
                pad_token_id: 0,
            },
            head: Head::MeanClassify {
                proj: 256,
                labels: vec!["female".into(), "male".into()],
                activation: Activation::Softmax,
            },
            max_seq_length: 320_000,
            audio: Some(audio),
            relative: None,
            source: Source {
                repository: "r".into(),
                revision: "v".into(),
                license: "Apache-2.0".into(),
            },
            dtype: WeightDtype::F16,
            tensors: std::collections::BTreeMap::new(),
        }
    }

    #[test]
    fn twenty_seconds_of_scratch_is_about_a_fifth_of_a_gigabyte() {
        let layer = |channels, kernel, stride| ConvLayer {
            channels,
            kernel,
            stride,
        };
        let audio = AudioDims {
            conv: vec![
                layer(512, 10, 5),
                layer(512, 3, 2),
                layer(512, 3, 2),
                layer(512, 3, 2),
                layer(512, 3, 2),
                layer(512, 2, 2),
                layer(512, 2, 2),
            ],
            pos_conv_kernel: 128,
            pos_conv_groups: 16,
            sampling_rate: 16_000,
            normalize: true,
        };
        let manifest = base_manifest(audio.clone());
        let [wave, wide, mid, x] = scratch_lens(&manifest, &audio, 320_000);
        assert_eq!(x, 999 * 768);
        // conv1's operand (31,999 frames of 3 x 512) is the widest; conv0's output the largest
        assert_eq!(wide, 31_999 * 1536);
        assert_eq!(mid, 63_999 * 512);
        let bytes = 2 * (wave + wide + 2 * mid + 2 * x);
        assert!((150e6..250e6).contains(&(bytes as f64)), "{bytes}");
    }
}
