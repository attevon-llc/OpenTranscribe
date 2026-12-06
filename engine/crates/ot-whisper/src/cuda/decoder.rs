//! One decode step of the lane on the device: the decoder over the span's rows, then the search
//! (WN plan sections 2.4 rows 11-24, 5.0, 5.6 and 5.7).
//!
//! The decoder is [`crate::reference::dec_step::LaneState::step`] on the device, in its order
//! (mimizuku `Model::step`, `src/model.rs:650-737` at `0a0aced`): `wdec_embed`, then per layer
//! the fused QKV, `wdec_kv_write`, `wdec_self_attn`, the output projection,
//! `wenc_add_layernorm` into the cross-attention norm, the query projection, the three
//! `wdec_cross_*` kernels, the cross output projection, `wenc_add_layernorm` into the MLP norm,
//! fc1, GELU, fc2 and `wenc_add_layernorm` into the next norm (the last is the decoder's final
//! norm); the logits are the final norm times the tied embedding, in FP32 (the search rounds
//! them to its arithmetic, `wsearch_rules`). [`SearchKernels::step`] then chooses.
//!
//! `wdec_advance` is not launched: the search kernels move `pos` themselves, one position per
//! step of a row that fed a token (`ot-whisper-kernels/src/wsearch.rs`), as the host reference
//! lane does ([`crate::lane::host::search`]).
//!
//! Every value that changes between steps is read from [`LaneBuffers`] (WN-3) and every buffer
//! here is allocated once, so [`DeviceDecoder::enqueue`] is what a step graph captures.

use cudakit::cudarc::driver::{CudaSlice, CudaView};
use cudakit::element_count;

use super::DeviceError;
use super::align::DeviceAligner;
use super::encoder::CrossSlots;
use super::gemm::Layer;
use super::model::{DeviceModel, norm};
use super::rows::Site;
use super::state::LaneBuffers;
use crate::kernels::dec::{
    Cache, CacheMut, Capture, Cross, CrossScratch, DecoderStep, Embedding, Rows, StepCall,
    StepShape,
};
use crate::kernels::search::{
    MAX_CANDIDATES, SearchBuffers, SearchGeometry, SearchKernels, SearchLane, SearchRules,
};
use crate::lane::admit::LaneRules;
use crate::lane::state::{ctl, gstate};
use crate::layout;
use crate::reference::search::Arithmetic;

/// The decoder's activations for up to `R` rows.
#[derive(Debug)]
struct Scratch {
    x: CudaSlice<u16>,
    dx: CudaSlice<u16>,
    qkv: CudaSlice<u16>,
    att: CudaSlice<u16>,
    hidden: CudaSlice<u16>,
    logits: CudaSlice<f32>,
    cross: CrossScratch,
}

/// The lane-wide search rules on the device.
#[derive(Debug)]
struct Rules {
    suppress: CudaSlice<u32>,
    suppress_len: usize,
    suppress_begin: CudaSlice<u32>,
    suppress_begin_len: usize,
    lane: LaneRules,
}

/// What one step reads and writes besides the decoder's own scratch: the lane state, the
/// windows' cross K/V and, on a lane that aligns, the replay's capture buffers.
#[derive(Debug)]
pub struct StepBuffers<'a> {
    /// The lane state.
    pub lane: &'a mut LaneBuffers,
    /// The windows' cross K/V slots.
    pub xkv: &'a CrossSlots,
    /// The alignment replay's buffers, on a lane that aligns.
    pub aligner: Option<&'a mut DeviceAligner>,
}

/// The decoder and search kernels of a lane, their scratch and the lane's rules.
#[derive(Debug)]
pub struct DeviceDecoder {
    dec: DecoderStep,
    search: SearchKernels,
    scratch: Scratch,
    rules: Rules,
}

/// `values` on the device; an empty list is a one-element allocation read with length 0.
fn ids(model: &DeviceModel<'_>, values: &[u32]) -> Result<CudaSlice<u32>, DeviceError> {
    let host = if values.is_empty() { &[0][..] } else { values };
    Ok(model.runtime().stream().clone_htod(host)?)
}

/// `(weight, bias)` of decoder layer `layer`'s linear `name`.
fn dec_layer<'m>(
    model: &'m DeviceModel<'_>,
    layer: usize,
    name: &str,
) -> Result<(CudaView<'m, u16>, CudaView<'m, u16>), DeviceError> {
    let w = model.weights();
    Ok((
        w.dec(layer, &format!("{name}.w"))?,
        w.dec(layer, &format!("{name}.b"))?,
    ))
}

fn biased<'a>(pair: &'a (CudaView<'a, u16>, CudaView<'a, u16>)) -> Layer<'a> {
    Layer {
        w: &pair.0,
        b: Some(&pair.1),
    }
}

impl DeviceDecoder {
    /// Loads the `wdec` and `wsearch` areas, allocates the scratch of a lane of `buffers.shape`
    /// and uploads `rules`.
    ///
    /// # Errors
    ///
    /// cudakit's error when an area is not built for this device or an allocation fails.
    pub fn new(
        model: &DeviceModel<'_>,
        buffers: &LaneBuffers,
        rules: &LaneRules,
    ) -> Result<Self, DeviceError> {
        let runtime = model.runtime();
        let stream = runtime.stream();
        let dims = model.dims();
        let (r, d) = (buffers.shape.rows(), dims.d_model);
        let alloc_u16 = |context, shape: &[usize]| -> Result<CudaSlice<u16>, DeviceError> {
            Ok(stream.alloc_zeros(element_count(context, shape)?)?)
        };
        let scratch = Scratch {
            x: alloc_u16("dec x", &[r, d])?,
            dx: alloc_u16("dec dx", &[r, d])?,
            qkv: alloc_u16("dec qkv", &[r, 3 * d])?,
            att: alloc_u16("dec att", &[r, d])?,
            hidden: alloc_u16("dec mlp", &[r, dims.decoder_ffn_dim])?,
            logits: stream.alloc_zeros(element_count("dec logits", &[r, dims.vocab_size])?)?,
            cross: CrossScratch::new(
                stream,
                r,
                dims.decoder_attention_heads,
                dims.max_source_positions,
            )?,
        };
        Ok(Self {
            dec: DecoderStep::load(runtime)?,
            search: SearchKernels::load(runtime)?,
            scratch,
            rules: Rules {
                suppress: ids(model, &rules.suppress)?,
                suppress_len: rules.suppress.len(),
                suppress_begin: ids(model, &rules.suppress_begin)?,
                suppress_begin_len: rules.suppress_begin.len(),
                lane: rules.clone(),
            },
        })
    }

    /// Queues one step over the first `span` groups: the decoder, then the search. With an
    /// `aligner`, replay rows capture their alignment heads and `wsearch_token_prob` follows the
    /// search, so one graph steps decoding and replaying groups alike.
    ///
    /// # Errors
    ///
    /// [`DeviceError::Shape`] for a span outside the lane; cudakit's error when a launch fails.
    pub fn enqueue(
        &mut self,
        model: &DeviceModel<'_>,
        step: &mut StepBuffers<'_>,
        span: usize,
    ) -> Result<(), DeviceError> {
        if span == 0 || span > step.lane.shape.groups {
            return Err(DeviceError::Shape(format!(
                "span {span} of a lane of {} groups",
                step.lane.shape.groups
            )));
        }
        self.decode(model, step, span)?;
        let tprob = step.aligner.as_deref_mut().map(|a| &mut a.tprob);
        self.choose(model, step.lane, span, tprob)
    }

    /// The decoder over the span's rows, into the logits scratch.
    #[expect(
        clippy::too_many_lines,
        reason = "one decoder layer's launches in the kernel order of the module docs, read top to bottom"
    )]
    fn decode(
        &mut self,
        model: &DeviceModel<'_>,
        step: &mut StepBuffers<'_>,
        span: usize,
    ) -> Result<(), DeviceError> {
        let (b, xkv) = (&mut *step.lane, step.xkv);
        let stream = model.runtime().stream();
        let (glue, gelu, w) = (model.glue(), model.gelu(), model.weights());
        let dims = model.dims();
        let shape = b.shape;
        let (rows, d) = (span * shape.width, dims.d_model);
        let step_shape = StepShape {
            rows,
            width: shape.width,
            lane_rows: shape.rows(),
            positions: shape.positions,
            d,
            layers: dims.decoder_layers,
        };
        let s = &mut self.scratch;
        let (tok, pos, flags) = (b.tok.as_view(), b.pos.as_view(), b.flags.as_view());
        let mut call = StepCall {
            rows: Rows {
                tok: &tok,
                pos: &pos,
                flags: &flags,
            },
            shape: step_shape,
            layer: 0,
        };
        let mut x = s.x.slice_mut(..rows * d);
        let mut dx = s.dx.slice_mut(..rows * d);
        let mut qkv = s.qkv.slice_mut(..rows * 3 * d);
        let mut att = s.att.slice_mut(..rows * d);
        let mut hidden = s.hidden.slice_mut(..rows * dims.decoder_ffn_dim);
        let (embed, dec_pos) = (w.get(layout::DEC_EMBED)?, w.get(layout::DEC_POS)?);
        let table = Embedding {
            tokens: &embed,
            positions: &dec_pos,
        };
        self.dec.embed(stream, &call, &table, &mut x)?;
        let ln = dec_layer(model, 0, "attn_ln")?;
        glue.layernorm(stream, &x.as_view(), norm(&ln), &mut dx)?;
        let (xkv_view, xslot) = (xkv.kv.as_view(), b.xslot.as_view());
        let cross = Cross {
            xkv: &xkv_view,
            layout: xkv.layout,
            xslot: &xslot,
        };
        let mut capture_views = step.aligner.as_deref_mut().map(|a| {
            let geometry = (a.replay_rows, a.heads, a.pitch);
            (a.aslot.as_view(), a.align.as_view_mut(), geometry)
        });
        let mut capture =
            capture_views
                .as_mut()
                .map(|(aslot, align, (replay_rows, heads, pitch))| Capture {
                    aslot,
                    replay_rows: *replay_rows,
                    heads: *heads,
                    pitch: *pitch,
                    align,
                });
        for layer in 0..dims.decoder_layers {
            call.layer = layer;
            let qkv_w = dec_layer(model, layer, "qkv")?;
            model.linear(
                (Site::Decoder, rows),
                &dx.as_view(),
                biased(&qkv_w),
                &mut qkv,
            )?;
            {
                let (mut kc, mut vc, mut hist) =
                    (b.kc.as_view_mut(), b.vc.as_view_mut(), b.hist.as_view_mut());
                let mut cache = CacheMut {
                    kc: &mut kc,
                    vc: &mut vc,
                    hist: &mut hist,
                };
                self.dec
                    .kv_write(stream, &call, &qkv.as_view(), &mut cache)?;
            }
            let (kc, vc, hist) = (b.kc.as_view(), b.vc.as_view(), b.hist.as_view());
            let cache = Cache {
                kc: &kc,
                vc: &vc,
                hist: &hist,
            };
            self.dec
                .self_attn(stream, &call, (&qkv.as_view(), &cache), &mut att)?;
            let out = dec_layer(model, layer, "out")?;
            model.linear((Site::Decoder, rows), &att.as_view(), biased(&out), &mut dx)?;
            let ln = dec_layer(model, layer, "xattn_ln")?;
            glue.add_layernorm(stream, &mut x, &mut dx, norm(&ln))?;

            let xq = dec_layer(model, layer, "xq")?;
            let mut q = qkv.slice_mut(..rows * d);
            model.linear((Site::Decoder, rows), &dx.as_view(), biased(&xq), &mut q)?;
            self.dec.cross_attn(
                stream,
                &call,
                (&q.as_view(), &cross),
                &mut s.cross,
                capture.as_mut(),
                &mut att,
            )?;
            let xout = dec_layer(model, layer, "xout")?;
            model.linear(
                (Site::Decoder, rows),
                &att.as_view(),
                biased(&xout),
                &mut dx,
            )?;
            let ln = dec_layer(model, layer, "mlp_ln")?;
            glue.add_layernorm(stream, &mut x, &mut dx, norm(&ln))?;

            let fc1 = dec_layer(model, layer, "fc1")?;
            model.linear(
                (Site::Decoder, rows),
                &dx.as_view(),
                biased(&fc1),
                &mut hidden,
            )?;
            gelu.launch(stream, &mut hidden)?;
            let fc2 = dec_layer(model, layer, "fc2")?;
            model.linear(
                (Site::Decoder, rows),
                &hidden.as_view(),
                biased(&fc2),
                &mut dx,
            )?;
            let ln = if layer + 1 < dims.decoder_layers {
                dec_layer(model, layer + 1, "attn_ln")?
            } else {
                model.norm_tensors(layout::DEC_LN_W, layout::DEC_LN_B)?
            };
            glue.add_layernorm(stream, &mut x, &mut dx, norm(&ln))?;
        }
        let mut logits = s.logits.slice_mut(..rows * dims.vocab_size);
        model.linear_f32(rows, &dx.as_view(), &embed, &mut logits)?;
        Ok(())
    }

    /// The search over the span's groups, from the logits scratch; then, with `tprob`, the
    /// forced rows' token probabilities.
    fn choose(
        &mut self,
        model: &DeviceModel<'_>,
        b: &mut LaneBuffers,
        span: usize,
        tprob: Option<&mut CudaSlice<f32>>,
    ) -> Result<(), DeviceError> {
        let stream = model.runtime().stream();
        let shape = b.shape;
        let (w, t, f) = (shape.width, shape.positions, shape.finished_slots());
        let vocab = model.dims().vocab_size;
        let rows = span * w;
        let geo = SearchGeometry {
            groups: span,
            width: w,
            positions: t,
            vocab,
            ctl_words: ctl::WORDS,
            gstate_words: gstate::WORDS,
            finished_slots: f,
        };
        let r = &self.rules;
        let suppress = r.suppress.slice(..r.suppress_len);
        let suppress_begin = r.suppress_begin.slice(..r.suppress_begin_len);
        let special = r.lane.special;
        let lane = SearchLane {
            geo,
            rules: SearchRules {
                suppress: &suppress,
                suppress_begin: &suppress_begin,
                eot: special.eot,
                no_speech: special.no_speech,
                no_timestamps: special.no_timestamps,
                no_repeat_ngram_size: u32::try_from(r.lane.no_repeat_ngram_size)
                    .unwrap_or(u32::MAX),
                f16_scores: r.lane.arithmetic == Arithmetic::F16,
            },
        };
        let mut bufs = SearchBuffers {
            tok: b.tok.slice_mut(..rows * t),
            hist: b.hist.slice_mut(..rows * t),
            pos: b.pos.slice_mut(..rows),
            plen: b.plen.slice_mut(..rows),
            flags: b.flags.slice_mut(..rows),
            score: b.score.slice_mut(..rows),
            len: b.len.slice_mut(..rows),
            nsp: b.nsp.slice_mut(..rows),
            ctl: b.ctl.slice(..span * ctl::WORDS),
            gstate: b.gstate.slice_mut(..span * gstate::WORDS),
            fin_score: b.fin_score.slice_mut(..span * f),
            fin_len: b.fin_len.slice_mut(..span * f),
            fin_hist: b.fin_hist.slice_mut(..span * f * t),
            cand_score: b.cand_score.slice_mut(..rows * MAX_CANDIDATES),
            cand_token: b.cand_token.slice_mut(..rows * MAX_CANDIDATES),
        };
        let mut logits = self.scratch.logits.slice_mut(..rows * vocab);
        self.search.step(stream, &mut logits, &mut bufs, &lane)?;
        if let Some(tprob) = tprob {
            let mut tprob = tprob.slice_mut(..rows * t);
            self.search
                .token_prob(stream, &logits.as_view(), &mut bufs, &lane, &mut tprob)?;
        }
        Ok(())
    }
}
