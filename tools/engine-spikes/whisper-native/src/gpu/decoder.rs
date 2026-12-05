//! Batched greedy decoding with a KV cache and one CUDA graph per batch size
//!
//! mimizuku's `Engine::step` / `transcribe` (`src/model.rs`, `src/transcribe.rs` at 0a0aced):
//! every decoder kernel reads the position from a device counter, so the step captured once
//! replays for every position. Rows are windows; a row that chooses eos feeds it once more
//! (for its alignment row) and then idles. Alongside the tokens the step writes, per row, the
//! no-speech probability at the sot position, each text token's probability, and the raw
//! cross-attention scores of the alignment heads, which [`crate::timing`] turns into word
//! timing on the host.

use std::collections::HashMap;

use cudakit::Graph;

use super::Device;
use super::kernels::{Arg, int};
use super::mem::{Arena, Buf, cuda, read, write};
use super::weights::Weights;
use crate::config::{ENCODER_POSITIONS, HEAD_DIM, ModelDims};
use crate::error::{Error, Result};
use crate::manifest::Manifest;

/// Encoder positions per cross-attention chunk (`XCH` in whisper.cu)
const CHUNK: usize = 64;
/// Chunks of the 1500 positions (`NCH`)
const CHUNKS: usize = ENCODER_POSITIONS.div_ceil(CHUNK);
/// How often the host checks whether every row finished
const STEPS_PER_CHECK: usize = 8;

/// One finished row
#[derive(Debug, Clone)]
pub struct Row {
    /// The whole sequence: prompt, text, eos (eos absent when the row hit the length limit)
    pub tokens: Vec<u32>,
    /// `tokens[p]`'s probability among text tokens, for text tokens (0 elsewhere)
    pub probs: Vec<f32>,
    /// `P(<|nospeech|>)` at the sot position
    pub no_speech_prob: f32,
    /// Raw scores `[positions][alignment heads][1500]` for every input position fed
    pub scores: Vec<f32>,
    /// Positions in `scores`
    pub positions: usize,
}

/// Decoder state for up to `rows` windows
pub struct Decoder {
    /// Cross k/v of every row, written by the encoder
    pub xkv: Buf<u16>,
    tok: Buf<i32>,
    done: Buf<i32>,
    ctr: Buf<i32>,
    x: Buf<u16>,
    hb: Buf<u16>,
    att: Buf<u16>,
    qkv: Buf<u16>,
    o: Buf<u16>,
    fc1: Buf<u16>,
    kc: Buf<u16>,
    vc: Buf<u16>,
    s: Buf<f32>,
    stat: Buf<f32>,
    part: Buf<f32>,
    align: Buf<u16>,
    aslot: Buf<i32>,
    sup: Buf<u8>,
    sup_lang: Buf<u8>,
    logits: Buf<u16>,
    nsp: Buf<f32>,
    tprob: Buf<f32>,
    graphs: HashMap<usize, Graph>,
    rows: usize,
    ldl: usize,
    dims: ModelDims,
    heads_n: usize,
    eos: i32,
    no_speech: i32,
    begin_suppress: [i32; 2],
}

impl Decoder {
    /// Device bytes for `rows` rows
    pub fn bytes(d: &ModelDims, heads: usize, rows: usize) -> usize {
        let (dm, ff, nl, mt, nh) = (
            d.d_model,
            d.ffn,
            d.decoder_layers,
            d.max_target_positions,
            d.heads,
        );
        let halves = nl * 2 * dm * ENCODER_POSITIONS
            + dm * 9
            + ff
            + 2 * nl * mt * dm
            + mt * heads * ENCODER_POSITIONS
            + d.vocab.next_multiple_of(8);
        let f32s = nh * (ENCODER_POSITIONS + CHUNKS * (2 + HEAD_DIM)) + 1 + mt;
        rows * (2 * halves + 4 * f32s + 4 * (mt + 1))
            + 2 * d.vocab
            + 4 * nl * nh
            + 64 * super::mem::ALIGN
    }

    /// Allocates the state and uploads the suppression masks and alignment-head slots
    ///
    /// # Errors
    ///
    /// When the arena is too small or an upload fails
    pub fn new(dev: &Device, arena: &mut Arena, m: &Manifest, rows: usize) -> Result<Self> {
        let d = m.dims;
        let (dm, ff, nl, mt, nh) = (
            d.d_model,
            d.ffn,
            d.decoder_layers,
            d.max_target_positions,
            d.heads,
        );
        let na = m.alignment_heads.len();
        let s = dev.k.stream();
        let mut sup = vec![0u8; d.vocab];
        for &t in &m.suppress_tokens {
            sup[t as usize] = 1;
        }
        let mut sup_lang = vec![1u8; d.vocab];
        for (_, t) in &m.tokens.languages {
            sup_lang[*t as usize] = 0;
        }
        let mut slots = vec![-1i32; nl * nh];
        for (k, &[l, h]) in m.alignment_heads.iter().enumerate() {
            slots[l * nh + h] = i32::try_from(k).map_err(cuda)?;
        }
        let ldl = d.vocab.next_multiple_of(8);
        let tok_id = |t: u32| i32::try_from(t).map_err(cuda);
        let bs = |i: usize| {
            m.begin_suppress_tokens
                .get(i)
                .map_or(Ok(-1), |&t| tok_id(t))
        };
        Ok(Self {
            xkv: arena.take(rows * nl * 2 * dm * ENCODER_POSITIONS)?,
            tok: arena.take(rows * mt)?,
            done: arena.take(rows)?,
            ctr: arena.take(4)?,
            x: arena.take(rows * dm)?,
            hb: arena.take(rows * dm)?,
            att: arena.take(rows * dm)?,
            qkv: arena.take(rows * 3 * dm)?,
            o: arena.take(rows * dm)?,
            fc1: arena.take(rows * ff)?,
            kc: arena.take(nl * rows * mt * dm)?,
            vc: arena.take(nl * rows * mt * dm)?,
            s: arena.take(rows * nh * ENCODER_POSITIONS)?,
            stat: arena.take(rows * nh * CHUNKS * 2)?,
            part: arena.take(rows * nh * CHUNKS * HEAD_DIM)?,
            align: arena.take(rows * mt * na * ENCODER_POSITIONS)?,
            aslot: arena.upload(s, &slots)?,
            sup: arena.upload(s, &sup)?,
            sup_lang: arena.upload(s, &sup_lang)?,
            logits: arena.take(rows * ldl)?,
            nsp: arena.take(rows)?,
            tprob: arena.take(rows * mt)?,
            graphs: HashMap::new(),
            rows,
            ldl,
            dims: d,
            heads_n: na,
            eos: tok_id(m.tokens.eot)?,
            no_speech: tok_id(m.tokens.no_speech)?,
            begin_suppress: [bs(0)?, bs(1)?],
        })
    }

    /// Prompts into rows `0..prompts.len()`, every row running, position 0
    ///
    /// # Errors
    ///
    /// For too many rows, a prompt longer than the positions, or a failed copy
    pub fn reset(&self, dev: &Device, prompts: &[Vec<u32>]) -> Result<()> {
        let mt = self.dims.max_target_positions;
        if prompts.len() > self.rows || prompts.iter().any(|p| p.is_empty() || p.len() >= mt) {
            return Err(Error::invalid("bad decoder prompts"));
        }
        let mut t = vec![0i32; self.rows * mt];
        for (r, p) in prompts.iter().enumerate() {
            for (k, &v) in p.iter().enumerate() {
                t[r * mt + k] = i32::try_from(v).map_err(cuda)?;
            }
        }
        let s = dev.k.stream();
        write(s, self.tok, &t)?;
        // rows past the batch idle as finished
        let done: Vec<i32> = (0..self.rows)
            .map(|r| if r < prompts.len() { 0 } else { 2 })
            .collect();
        write(s, self.done, &done)?;
        write(s, self.ctr, &[0i32; 4])
    }

    /// One step for rows `0..b`: feed the token at the counter, choose the next one (prompt
    /// positions below `prompt_len` stay), advance. `lid` restricts the choice to language
    /// tokens (language detection on the sot step)
    ///
    /// # Errors
    ///
    /// When a launch fails
    pub fn step(
        &self,
        dev: &Device,
        w: &Weights,
        b: usize,
        lid: bool,
        prompt_len: usize,
    ) -> Result<()> {
        let d = &self.dims;
        let (dm, ff, nh, nl, mt) = (
            d.d_model,
            d.ffn,
            d.heads,
            d.decoder_layers,
            d.max_target_positions,
        );
        let bu = u32::try_from(b).map_err(cuda)?;
        let k = &dev.k;
        k.launch(
            "embed",
            (bu, 1, 1),
            256,
            0,
            &[
                Arg::P(self.tok.ptr()),
                Arg::P(self.ctr.ptr()),
                Arg::P(w.emb.ptr()),
                Arg::P(w.dec_pos.ptr()),
                Arg::P(self.x.ptr()),
                int(mt)?,
                int(dm)?,
            ],
        )?;
        let first = w
            .dec
            .first()
            .ok_or_else(|| Error::invalid("model has no decoder layer"))?;
        dev.layernorm(self.x, &first.ln1, self.hb, b, dm)?;
        let cross_grid = (
            u32::try_from(b * nh).map_err(cuda)?,
            u32::try_from(CHUNKS).map_err(cuda)?,
            1,
        );
        for (i, l) in w.dec.iter().enumerate() {
            let kc = self.kc.sub(i * self.rows * mt * dm, self.rows * mt * dm)?;
            let vc = self.vc.sub(i * self.rows * mt * dm, self.rows * mt * dm)?;
            dev.linear(self.hb, dm, &l.qkv, self.qkv, 3 * dm, b)?;
            k.launch(
                "kv_write",
                (bu, 1, 1),
                256,
                0,
                &[
                    Arg::P(self.qkv.ptr()),
                    Arg::P(kc.ptr()),
                    Arg::P(vc.ptr()),
                    Arg::P(self.ctr.ptr()),
                    int(mt)?,
                    int(dm)?,
                ],
            )?;
            k.launch(
                "self_attn",
                (bu, u32::try_from(nh).map_err(cuda)?, 1),
                128,
                0,
                &[
                    Arg::P(self.qkv.ptr()),
                    Arg::P(kc.ptr()),
                    Arg::P(vc.ptr()),
                    Arg::P(self.att.ptr()),
                    Arg::P(self.ctr.ptr()),
                    Arg::P(self.done.ptr()),
                    int(mt)?,
                    int(dm)?,
                ],
            )?;
            dev.linear(self.att, dm, &l.o, self.o, dm, b)?;
            dev.add_layernorm(self.x, self.o, &l.lnx, self.hb, b, dm)?;
            dev.linear(self.hb, dm, &l.xq, self.o, dm, b)?;
            k.launch(
                "cross_scores",
                cross_grid,
                128,
                0,
                &[
                    Arg::P(self.o.ptr()),
                    Arg::P(self.xkv.ptr()),
                    Arg::P(self.s.ptr()),
                    Arg::P(self.stat.ptr()),
                    Arg::P(self.align.ptr()),
                    Arg::P(self.aslot.ptr()),
                    Arg::P(self.ctr.ptr()),
                    Arg::P(self.done.ptr()),
                    int(i)?,
                    int(nl)?,
                    int(dm)?,
                    int(self.heads_n)?,
                    int(mt)?,
                ],
            )?;
            k.launch(
                "cross_pv",
                cross_grid,
                128,
                0,
                &[
                    Arg::P(self.s.ptr()),
                    Arg::P(self.stat.ptr()),
                    Arg::P(self.xkv.ptr()),
                    Arg::P(self.part.ptr()),
                    Arg::P(self.done.ptr()),
                    int(i)?,
                    int(nl)?,
                    int(dm)?,
                ],
            )?;
            k.launch(
                "cross_combine",
                (u32::try_from(b * nh).map_err(cuda)?, 1, 1),
                u32::try_from(HEAD_DIM).map_err(cuda)?,
                0,
                &[
                    Arg::P(self.part.ptr()),
                    Arg::P(self.att.ptr()),
                    Arg::P(self.done.ptr()),
                    int(dm)?,
                ],
            )?;
            dev.linear(self.att, dm, &l.xo, self.o, dm, b)?;
            dev.add_layernorm(self.x, self.o, &l.ln3, self.hb, b, dm)?;
            dev.linear(self.hb, dm, &l.fc1, self.fc1, ff, b)?;
            dev.gelu(self.fc1, b * ff)?;
            dev.linear(self.fc1, ff, &l.fc2, self.o, dm, b)?;
            let next = w.dec.get(i + 1).map_or(&w.dec_ln, |n| &n.ln1);
            dev.add_layernorm(self.x, self.o, next, self.hb, b, dm)?;
        }
        dev.gemm(
            self.hb,
            dm,
            w.emb,
            None,
            self.logits,
            self.ldl,
            b,
            d.vocab,
            dm,
        )?;
        let bs = |i: usize| {
            if lid {
                Arg::I(-1)
            } else {
                Arg::I(self.begin_suppress[i])
            }
        };
        k.launch(
            "argmax_tok",
            (bu, 1, 1),
            1024,
            0,
            &[
                Arg::P(self.logits.ptr()),
                int(d.vocab)?,
                int(self.ldl)?,
                Arg::P(if lid {
                    self.sup_lang.ptr()
                } else {
                    self.sup.ptr()
                }),
                Arg::P(self.tok.ptr()),
                Arg::P(self.done.ptr()),
                Arg::P(self.ctr.ptr()),
                int(mt)?,
                int(prompt_len)?,
                Arg::I(self.eos),
                bs(0),
                bs(1),
                Arg::I(self.no_speech),
                Arg::P(self.nsp.ptr()),
                Arg::P(self.tprob.ptr()),
            ],
        )?;
        k.launch("advance", (1, 1, 1), 1, 0, &[Arg::P(self.ctr.ptr())])
    }

    /// Language detection for rows `0..b` after [`Self::reset`] with prompts whose position
    /// 1 is a placeholder: one step on sot choosing among language tokens; returns them.
    /// Decoding then continues from position 1 with the detected language in place
    ///
    /// # Errors
    ///
    /// When a launch or copy fails
    pub fn detect(&self, dev: &Device, w: &Weights, b: usize) -> Result<Vec<u32>> {
        self.step(dev, w, b, true, 1)?;
        let mt = self.dims.max_target_positions;
        let t = read(dev.k.stream(), self.tok)?;
        (0..b)
            .map(|r| u32::try_from(t[r * mt + 1]).map_err(cuda))
            .collect()
    }

    /// Greedy decoding of rows `0..b` to eos or the length limit; the first step runs
    /// eagerly (it makes every GEMM plan of the batch size), the rest replay this batch
    /// size's graph. Returns the steps run
    ///
    /// # Errors
    ///
    /// When a launch, capture or copy fails
    pub fn run(
        &mut self,
        dev: &Device,
        w: &Weights,
        b: usize,
        prompt_len: usize,
        start: usize,
    ) -> Result<usize> {
        let mt = self.dims.max_target_positions;
        let mut steps = start;
        self.step(dev, w, b, false, prompt_len)?;
        steps += 1;
        if !self.graphs.contains_key(&b) {
            // SAFETY: every buffer the step touches is a `Buf` of an arena this decoder's
            // owner keeps for as long as the decoder (and so the graph) lives, never
            // reallocated; the graph is launched only through `self`, on the runtime's stream,
            // and no other thread uses the runtime during the capture (the pipeline is single
            // threaded)
            let g = unsafe {
                dev.k
                    .rt
                    .capture_nonempty(|| self.step(dev, w, b, false, prompt_len))
            }?;
            self.graphs.insert(b, g);
        }
        let g = self
            .graphs
            .get(&b)
            .ok_or_else(|| Error::invalid("graph missing"))?;
        while steps < mt - 1 {
            g.launch().map_err(cuda)?;
            steps += 1;
            if steps.is_multiple_of(STEPS_PER_CHECK) && steps >= prompt_len {
                let done = read(dev.k.stream(), self.done)?;
                if done[..b].iter().all(|&v| v == 2) {
                    break;
                }
            }
        }
        dev.sync()?;
        Ok(steps)
    }

    /// The finished rows `0..b`, with everything word timing needs
    ///
    /// # Errors
    ///
    /// When a copy fails
    pub fn rows(&self, dev: &Device, b: usize, prompt_len: usize) -> Result<Vec<Row>> {
        let s = dev.k.stream();
        let mt = self.dims.max_target_positions;
        let toks = read(s, self.tok)?;
        let probs = read(s, self.tprob)?;
        let nsp = read(s, self.nsp)?;
        let per_pos = self.heads_n * ENCODER_POSITIONS;
        let eos = u32::try_from(self.eos).map_err(cuda)?;
        let mut out = vec![];
        for r in 0..b {
            let row: Vec<u32> = toks[r * mt..(r + 1) * mt]
                .iter()
                .map(|&t| t.max(0) as u32)
                .collect();
            let end = row[prompt_len..]
                .iter()
                .position(|&t| t == eos)
                .map_or(mt, |k| prompt_len + k + 1);
            // the eos input row exists when eos was chosen before the last position
            let positions = end.min(mt);
            let scores_h = read(s, self.align.sub(r * mt * per_pos, positions * per_pos)?)?;
            out.push(Row {
                tokens: row[..end].to_vec(),
                probs: probs[r * mt..r * mt + end].to_vec(),
                no_speech_prob: nsp[r],
                scores: scores_h
                    .iter()
                    .map(|&h| half::f16::from_bits(h).to_f32())
                    .collect(),
                positions,
            });
        }
        Ok(out)
    }
}
