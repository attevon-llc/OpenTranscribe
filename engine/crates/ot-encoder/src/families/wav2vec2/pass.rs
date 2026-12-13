//! The device pass of one [`PassKey`]: `class` clips padded to one bucket, every stage over
//! `class · frames` rows.
//!
//! The operations are queued on the runtime's stream and nothing here reads or writes the host:
//! the inputs (the waves and the length buffers) are uploaded before and the head's output is
//! downloaded after, so the same body is run eagerly the first time and replayed from a CUDA
//! graph afterwards ([`super::graphs`]).
//!
//! Order, per stage, as the host reference ([`crate::reference::wav2vec2`]) with FP16 storage
//! between operations and FP32 accumulation inside every product and norm:
//!
//! 1. per feature convolution `nconv_im2col1d`, a product (no bias), `nconv_groupnorm_time` after
//!    the first (over each clip's own frames, zeros past them), `wgelu_erf`;
//! 2. `wenc_layernorm` over the last convolution's channels and the projection product;
//! 3. `nconv_grouped` (the positional convolution, weight norm folded at export; padding frames
//!    read as zeros), `wgelu_erf`, `wenc_add_layernorm` with the encoder norm;
//! 4. per post-LN layer: the fused QKV product, `nattn_flash_lens_h64` (heads of 64, scale 1/8,
//!    each clip's keys up to its own frame count), the output product, `wenc_add_layernorm`, the
//!    MLP products with `wgelu_erf`, `wenc_add_layernorm`;
//! 5. the head: the projector product and `npool_mean` over each clip's frames into FP32 (the
//!    classifier is on the host, [`super::DeviceHead`]), or `lm_head` as one product over every
//!    row.
//!
//! **First convolution.** Its im2col operand has `k · c_in` = 10 columns, rows of 20 bytes, below
//! cuBLASLt's 16-byte alignment for FP16 operands (cudakit guide section 5). The weight is
//! padded with zero taps to a multiple of 8 at upload and every wave with as many zero samples at
//! its end: the frame count is unchanged (`floor((n + p - (k + p)) / s) + 1`) and the extra taps
//! add exact zeros, so the output is the unpadded convolution's.
//!
//! **Why the padding changes no clip.** A convolution output frame reads only the frames its
//! window covers, so a clip's frames up to its own count see only its samples; the group norm and
//! the positional convolution, which see a whole item, take the clip's frame count as a length
//! (the one place a clip's end is a zero input, as it is alone); the attention masks keys past
//! it; the layer norms, GELUs and products are per row; the pooling stops at it. Every product
//! runs the one algorithm of its key at any row count (`ot_whisper::cuda::invariant`), so a row
//! is summed in the same order in any batch.

use cudakit::cudarc::driver::CudaView;
use ot_nn::kernels::conv::ChannelAffine;
use ot_nn::reference::attn::LenAttention;
use ot_nn::reference::conv::{ChannelNorm, Conv1d, GroupedConv};

use super::plan::{PassKey, wave_len};
use super::{DeviceHead, DeviceWav2vec2, Scratch, device, padded_kernel};
use crate::error::EncoderError;
use crate::layout::{self, part, w2v};
use crate::reference::wav2vec2::GROUP_NORM_EPS;

/// The attention's head width; the manifest's `hidden_size / num_heads` must be this.
pub(super) const HEAD_DIM: usize = 64;

impl DeviceWav2vec2 {
    /// Everything a pass of `key` queues, up to the head's output.
    pub(super) fn pass(&self, s: &mut Scratch, key: PassKey) -> Result<(), EncoderError> {
        let frames = self.audio.frames(key.bucket);
        self.front(s, key)?;
        self.positions(s, key.class, frames)?;
        for i in 0..self.manifest.dims.num_layers {
            self.layer(s, key.class, frames, i)?;
        }
        match &self.head {
            DeviceHead::Classify { proj, .. } => self.pooled(s, key.class, frames, *proj),
            DeviceHead::Ctc { vocab } => self.frame_logits(s, key.class, frames, *vocab),
        }
    }

    /// Stages 1-2: the waves in `s.wave` into `s.p` as `[class · frames][d]`.
    fn front(&self, s: &mut Scratch, key: PassKey) -> Result<(), EncoderError> {
        let stream = self.runtime.gpu().stream();
        let k = &self.kernels;
        let class = key.class;
        let first = self
            .audio
            .conv
            .first()
            .ok_or_else(|| EncoderError::Shape("no convolution".into()))?;
        let k0 = padded_kernel(first.kernel);
        let samples = wave_len(&self.audio, key.bucket);
        let (mut frames, mut c_in) = (samples, 1);
        let mut in_a = false; // where the current activation lives: `b` (false) or `a`
        for (i, layer) in self.audio.conv.iter().enumerate() {
            let shape = Conv1d {
                batch: class,
                c_in,
                frames_in: frames,
                k: if i == 0 { k0 } else { layer.kernel },
                stride: layer.stride,
                pad: 0,
            };
            let out_frames = shape.frames_out();
            let cols_len = class * out_frames * shape.k * c_in;
            let out_len = class * out_frames * layer.channels;
            let w = self.get(&w2v::conv_w(i))?;
            let mut cols = s.wide.slice_mut(..cols_len);
            if i == 0 {
                let src = s.wave.slice(..class * samples);
                k.conv
                    .im2col1d(stream, &src, &mut cols, shape)
                    .map_err(device)?;
                let mut raw = s.a.slice_mut(..out_len);
                self.linear(class * out_frames, &cols.as_view(), (&w, None), &mut raw)?;
                let affine = self.pair(w2v::CONV_NORM_W, w2v::CONV_NORM_B)?;
                let norm = ChannelNorm {
                    batch: class,
                    channels: layer.channels,
                    frames: out_frames,
                    eps: GROUP_NORM_EPS,
                };
                let ch = ChannelAffine {
                    w: &affine.0,
                    b: &affine.1,
                };
                let mut out = s.b.slice_mut(..out_len);
                k.conv
                    .groupnorm_time(
                        stream,
                        (&raw.as_view(), ch, &s.conv_lens.slice(..class)),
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
                let src = cur.slice(..class * frames * c_in);
                k.conv
                    .im2col1d(stream, &src, &mut cols, shape)
                    .map_err(device)?;
                let mut out = next.slice_mut(..out_len);
                self.linear(class * out_frames, &cols.as_view(), (&w, None), &mut out)?;
                k.gelu.launch(stream, &mut out).map_err(device)?;
                in_a = !in_a;
            }
            (frames, c_in) = (out_frames, layer.channels);
        }
        let d = self.manifest.dims.hidden_size;
        let rows = class * frames;
        let (cur, next) = if in_a {
            (&s.a, &mut s.b)
        } else {
            (&s.b, &mut s.a)
        };
        let src = cur.slice(..rows * c_in);
        let mut normed = next.slice_mut(..rows * c_in);
        let ln = self.pair(w2v::PROJ_LN_W, w2v::PROJ_LN_B)?;
        k.glue
            .layernorm(stream, &src, self.norm(&ln), &mut normed)
            .map_err(device)?;
        let proj = self.pair(w2v::PROJ_W, w2v::PROJ_B)?;
        let mut x = s.p.slice_mut(..rows * d);
        self.linear(rows, &normed.as_view(), (&proj.0, Some(&proj.1)), &mut x)
    }

    /// Stage 3: positions added and the encoder norm, leaving the layers' input in `s.q`.
    fn positions(&self, s: &mut Scratch, class: usize, frames: usize) -> Result<(), EncoderError> {
        let stream = self.runtime.gpu().stream();
        let d = self.manifest.dims.hidden_size;
        let (w, b) = self.pair(w2v::POS_CONV_W, w2v::POS_CONV_B)?;
        let shape = GroupedConv {
            batch: class,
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
        let mut x = s.p.slice_mut(..class * frames * d);
        let mut pos = s.q.slice_mut(..class * frames * d);
        self.kernels
            .conv
            .grouped(
                stream,
                (&x.as_view(), &w, &b, &s.lens.slice(..class)),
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

    /// Stage 4, one post-LN layer: its input in `s.q` on entry and its output there on exit.
    fn layer(
        &self,
        s: &mut Scratch,
        class: usize,
        frames: usize,
        i: usize,
    ) -> Result<(), EncoderError> {
        let stream = self.runtime.gpu().stream();
        let dims = &self.manifest.dims;
        let (d, rows) = (dims.hidden_size, class * frames);
        let p_ = |name: &str| layout::layer(i, name);
        let mut h = s.q.slice_mut(..rows * d);
        let mut t = s.p.slice_mut(..rows * d);
        let mut qkv = s.wide.slice_mut(..rows * 3 * d);
        let w = self.pair(&p_(part::QKV_W), &p_(part::QKV_B))?;
        self.linear(rows, &h.as_view(), (&w.0, Some(&w.1)), &mut qkv)?;
        let mut att = s.a.slice_mut(..rows * d);
        let shape = LenAttention {
            batch: class,
            seq: frames,
            d,
            head_dim: HEAD_DIM,
            scale: LenAttention::default_scale(HEAD_DIM),
        };
        self.kernels
            .attn
            .launch(
                stream,
                (&qkv.as_view(), &s.lens.slice(..class)),
                &mut att,
                shape,
            )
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

    /// Stage 5 of a classifier: the projector and each clip's mean over its frames into
    /// `s.pooled` as `[class][proj]`.
    fn pooled(
        &self,
        s: &mut Scratch,
        class: usize,
        frames: usize,
        proj: usize,
    ) -> Result<(), EncoderError> {
        let stream = self.runtime.gpu().stream();
        let d = self.manifest.dims.hidden_size;
        let rows = class * frames;
        let h: CudaView<'_, u16> = s.q.slice(..rows * d);
        let mut projected = s.a.slice_mut(..rows * proj);
        let w = self.pair(layout::HEAD_POOL_W, layout::HEAD_POOL_B)?;
        self.linear(rows, &h, (&w.0, Some(&w.1)), &mut projected)?;
        let mut pooled = s.pooled.slice_mut(..class * proj);
        self.kernels
            .pool
            .mean(
                stream,
                (&projected.as_view(), &s.lens.slice(..class)),
                &mut pooled,
                (frames, proj),
            )
            .map_err(device)
    }

    /// Stage 5 of a CTC model: `lm_head` over every row into `s.a`, `[class · frames][vocab]`.
    fn frame_logits(
        &self,
        s: &mut Scratch,
        class: usize,
        frames: usize,
        vocab: usize,
    ) -> Result<(), EncoderError> {
        let d = self.manifest.dims.hidden_size;
        let rows = class * frames;
        let h = s.q.slice(..rows * d);
        let mut logits = s.a.slice_mut(..rows * vocab);
        let w = self.pair(layout::HEAD_CLS_W, layout::HEAD_CLS_B)?;
        self.linear(rows, &h, (&w.0, Some(&w.1)), &mut logits)
    }
}
