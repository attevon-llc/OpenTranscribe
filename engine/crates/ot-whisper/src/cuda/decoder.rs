//! The decoder on the device, over the rows of one decode step of the lane (5.0, 5.6 and 5.7)
//! or over one chunk of an alignment pass ([`super::align`]).
//!
//! The decoder is [`crate::reference::dec_step::LaneState::step`] on the device, in its order
//! (mimizuku `Model::step`, `src/model.rs:650-737` at `0a0aced`): `wdec_embed`, then per layer
//! the fused QKV, `wdec_kv_write`, `wdec_self_attn`, the output projection,
//! `wenc_add_layernorm` into the cross-attention norm, the query projection, the three
//! `wdec_cross_*` kernels, the cross output projection, `wenc_add_layernorm` into the MLP norm,
//! fc1, GELU, fc2 and `wenc_add_layernorm` into the next norm (the last is the decoder's final
//! norm); the logits are the final norm times the tied embedding, in FP32 (the search rounds
//! them to its arithmetic, `wsearch_rules`). A lane step then chooses
//! (`SearchKernels::step`); an alignment chunk takes each forced token's probability
//! (`wsearch_token_prob`).
//!
//! One body, `DeviceDecoder::decode`, runs both: a `Feed` names where each kernel family
//! reads its rows and writes its caches. A lane step gives every family the lane's state; an
//! alignment pass gives each the geometry that makes its rows one causal pass (see
//! [`super::align`]). Every kernel computes each row alone and every product's algorithm is
//! fixed for all row counts (BI-1, [`super::invariant`]), so a row's bits do not depend on which
//! of the two runs it.
//!
//! `wdec_advance` is not launched: the search kernels move `pos` themselves, one position per
//! step of a row that fed a token (`ot-whisper-kernels/src/wsearch.rs`), as the host reference
//! lane does ([`crate::lane::host::search`]).
//!
//! Every value that changes between steps is read from `LaneBuffers` and every buffer
//! here is allocated once, so `DeviceDecoder::enqueue` is what a step graph captures.

use cudakit::cudarc::driver::{CudaSlice, CudaView, CudaViewMut};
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
    ForcedGeometry, ForcedRows, MAX_CANDIDATES, SearchBuffers, SearchGeometry, SearchKernels,
    SearchLane, SearchRules,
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
    /// Rows every buffer here holds.
    rows: usize,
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
/// windows' cross K/V and, on a lane that captures, the decoding rows' capture buffers.
#[derive(Debug)]
pub(crate) struct StepBuffers<'a> {
    /// The lane state.
    pub lane: &'a mut LaneBuffers,
    /// The windows' cross K/V slots.
    pub xkv: &'a CrossSlots,
    /// The capture buffers, on a lane that captures alignment heads.
    pub aligner: Option<&'a mut DeviceAligner>,
}

/// The self-attention caches one decode writes and reads.
#[derive(Debug)]
pub(super) struct Caches<'a> {
    /// Keys, every row of every layer the attention may read.
    pub kc: CudaViewMut<'a, u16>,
    /// Values, the same.
    pub vc: CudaViewMut<'a, u16>,
    /// Rows of each layer's cache, as the attention reads it.
    pub rows: usize,
    /// Element where `wdec_kv_write`'s views of `kc` and `vc` start.
    pub kv_first: usize,
    /// Rows of each layer's cache, as `wdec_kv_write` writes it.
    pub kv_rows: usize,
    /// The history `wdec_kv_write` writes at layer 0.
    pub kv_hist: CudaViewMut<'a, i32>,
    /// The history the attention reads; `None` reads `kv_hist` (a lane step, whose rows hold
    /// their own newest position).
    pub attn_hist: Option<CudaView<'a, i32>>,
}

/// Where one decode of `rows` rows reads its row state and writes its caches: one call per
/// kernel family, because an alignment pass runs each with its own geometry.
#[derive(Debug)]
pub(super) struct Feed<'a> {
    /// Rows decoded: the activations' and the products' rows.
    pub rows: usize,
    /// `wdec_embed`'s rows; its `positions` rows of the learned positions are read.
    pub embed: StepCall<'a>,
    /// `wdec_kv_write`'s rows.
    pub kv: StepCall<'a>,
    /// `wdec_self_attn`'s rows.
    pub attn: StepCall<'a>,
    /// The cross-attention kernels' rows.
    pub cross: StepCall<'a>,
    /// The slot of each cross-attention group, `[cross rows / width]`.
    pub xslot: &'a CudaView<'a, i32>,
    /// The self-attention caches.
    pub caches: Caches<'a>,
    /// Where the alignment heads of rows with `CAPTURE` go.
    pub capture: Option<Capture<'a, 'a>>,
}

/// The decoder and search kernels of a lane, their scratch and the lane's rules.
#[derive(Debug)]
pub(crate) struct DeviceDecoder {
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
    pub(crate) fn new(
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
            rows: r,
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
    /// `aligner`, rows flagged `CAPTURE` write their alignment heads.
    ///
    /// # Errors
    ///
    /// [`DeviceError::Shape`] for a span outside the lane; cudakit's error when a launch fails.
    pub(crate) fn enqueue(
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
        {
            let b = &mut *step.lane;
            let shape = b.shape;
            let dims = model.dims();
            let rows = span * shape.width;
            let call_shape = StepShape {
                rows,
                width: shape.width,
                lane_rows: shape.rows(),
                positions: shape.positions,
                d: dims.d_model,
                layers: dims.decoder_layers,
            };
            let (tok, pos, flags) = (b.tok.as_view(), b.pos.as_view(), b.flags.as_view());
            let call = StepCall {
                rows: Rows {
                    tok: &tok,
                    pos: &pos,
                    flags: &flags,
                },
                shape: call_shape,
                layer: 0,
            };
            let xslot = b.xslot.as_view();
            // A lane that only aligns has no capture rows and passes no capture: its alignment
            // runs in passes with their own buffers (`super::pass`).
            let mut capture_views = step.aligner.as_deref_mut().and_then(|a| {
                let geometry = (a.capture_rows, a.stride, a.heads, a.pitch);
                let align = a.align.as_mut()?.as_view_mut();
                Some((a.aslot.as_view(), align, geometry))
            });
            let capture =
                capture_views
                    .as_mut()
                    .map(|(aslot, align, (rows, stride, heads, pitch))| Capture {
                        aslot,
                        rows: *rows,
                        stride: *stride,
                        heads: *heads,
                        pitch: *pitch,
                        align,
                    });
            let mut feed = Feed {
                rows,
                embed: call,
                kv: call,
                attn: call,
                cross: call,
                xslot: &xslot,
                caches: Caches {
                    kc: b.kc.as_view_mut(),
                    vc: b.vc.as_view_mut(),
                    rows: shape.rows(),
                    kv_first: 0,
                    kv_rows: shape.rows(),
                    kv_hist: b.hist.as_view_mut(),
                    attn_hist: None,
                },
                capture,
            };
            self.decode(model, step.xkv, &mut feed)?;
        }
        self.choose(model, step.lane, span)
    }

    /// Each forced row's token probability from the logits of the last decode, over
    /// `geo.rows` rows: what an alignment chunk does where a lane step searches.
    ///
    /// # Errors
    ///
    /// [`DeviceError::Shape`] for more rows than the decoder's scratch; cudakit's error when the
    /// launch fails.
    pub(super) fn token_prob(
        &mut self,
        model: &DeviceModel<'_>,
        forced: &mut ForcedRows<'_>,
        geo: &ForcedGeometry,
    ) -> Result<(), DeviceError> {
        let rows = geo.rows;
        if rows > self.scratch.rows {
            return Err(DeviceError::Shape(format!(
                "token probabilities of {rows} rows on a scratch of {}",
                self.scratch.rows
            )));
        }
        let vocab = model.dims().vocab_size;
        let logits = self.scratch.logits.slice(..rows * vocab);
        self.search
            .token_prob(model.runtime().stream(), &logits, forced, geo)?;
        Ok(())
    }

    /// Rows of the decoder's scratch: the most one decode runs.
    pub(super) fn scratch_rows(&self) -> usize {
        self.scratch.rows
    }

    /// The rules the lane's windows share.
    pub(super) fn rules(&self) -> &LaneRules {
        &self.rules.lane
    }

    /// The decoder over `feed`'s rows, into the logits scratch: a lane step's rows
    /// ([`Self::enqueue`]) or an alignment chunk's ([`super::pass`]).
    #[expect(
        clippy::too_many_lines,
        reason = "one decoder layer's launches in the kernel order of the module docs, read top to bottom"
    )]
    pub(super) fn decode(
        &mut self,
        model: &DeviceModel<'_>,
        xkv: &CrossSlots,
        feed: &mut Feed<'_>,
    ) -> Result<(), DeviceError> {
        let stream = model.runtime().stream();
        let (glue, gelu, w) = (model.glue(), model.gelu(), model.weights());
        let dims = model.dims();
        let (rows, d) = (feed.rows, dims.d_model);
        if rows > self.scratch.rows {
            return Err(DeviceError::Shape(format!(
                "a decode of {rows} rows on a scratch of {}",
                self.scratch.rows
            )));
        }
        let s = &mut self.scratch;
        let mut x = s.x.slice_mut(..rows * d);
        let mut dx = s.dx.slice_mut(..rows * d);
        let mut qkv = s.qkv.slice_mut(..rows * 3 * d);
        let mut att = s.att.slice_mut(..rows * d);
        let mut hidden = s.hidden.slice_mut(..rows * dims.decoder_ffn_dim);
        let (embed, dec_pos) = (w.get(layout::DEC_EMBED)?, w.get(layout::DEC_POS)?);
        let positions = dec_pos.slice(..feed.embed.shape.positions * d);
        let table = Embedding {
            tokens: &embed,
            positions: &positions,
        };
        self.dec.embed(stream, &feed.embed, &table, &mut x)?;
        let ln = dec_layer(model, 0, "attn_ln")?;
        glue.layernorm(stream, &x.as_view(), norm(&ln), &mut dx)?;
        let xkv_view = xkv.kv.as_view();
        let cross = Cross {
            xkv: &xkv_view,
            layout: xkv.layout,
            xslot: feed.xslot,
        };
        for layer in 0..dims.decoder_layers {
            let qkv_w = dec_layer(model, layer, "qkv")?;
            model.linear(
                (Site::Decoder, rows),
                &dx.as_view(),
                biased(&qkv_w),
                &mut qkv,
            )?;
            let c = &mut feed.caches;
            {
                let first = c.kv_first;
                let (mut kc, mut vc) = (c.kc.slice_mut(first..), c.vc.slice_mut(first..));
                let mut hist = c.kv_hist.slice_mut(..);
                let mut cache = CacheMut {
                    kc: &mut kc,
                    vc: &mut vc,
                    hist: &mut hist,
                    rows: c.kv_rows,
                };
                let call = StepCall { layer, ..feed.kv };
                self.dec
                    .kv_write(stream, &call, &qkv.as_view(), &mut cache)?;
            }
            let (kc, vc) = (c.kc.as_view(), c.vc.as_view());
            let own_hist;
            let hist = match &c.attn_hist {
                Some(hist) => hist,
                None => {
                    own_hist = c.kv_hist.as_view();
                    &own_hist
                }
            };
            let cache = Cache {
                kc: &kc,
                vc: &vc,
                hist,
                rows: c.rows,
            };
            let call = StepCall { layer, ..feed.attn };
            self.dec
                .self_attn(stream, &call, (&qkv.as_view(), &cache), &mut att)?;
            let out = dec_layer(model, layer, "out")?;
            model.linear((Site::Decoder, rows), &att.as_view(), biased(&out), &mut dx)?;
            let ln = dec_layer(model, layer, "xattn_ln")?;
            glue.add_layernorm(stream, &mut x, &mut dx, norm(&ln))?;

            let xq = dec_layer(model, layer, "xq")?;
            let mut q = qkv.slice_mut(..rows * d);
            model.linear((Site::Decoder, rows), &dx.as_view(), biased(&xq), &mut q)?;
            let call = StepCall {
                layer,
                ..feed.cross
            };
            self.dec.cross_attn(
                stream,
                &call,
                (&q.as_view(), &cross),
                &mut s.cross,
                feed.capture.as_mut(),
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

    /// The search over the span's groups, from the logits scratch.
    fn choose(
        &mut self,
        model: &DeviceModel<'_>,
        b: &mut LaneBuffers,
        span: usize,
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
        Ok(())
    }
}
