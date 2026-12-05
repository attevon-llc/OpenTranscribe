//! Windows to words: the batched pipeline faster-whisper runs, on the native engine
//!
//! For each batch of up to `batch` windows (faster-whisper's `batch_size`): device log-mel and
//! the encoder in groups of `group`, each layer's cross k/v, optional language detection, greedy
//! decoding with the `without_timestamps` prompt, then on the host the CTranslate2 alignment
//! ([`crate::timing`]) and faster-whisper's word rules ([`crate::words`]), and finally the map
//! back to file time ([`crate::windows`]).

use std::path::Path;
use std::time::Instant;

use serde::Serialize;

use super::Device;
use super::decoder::{Decoder, Row};
use super::encoder::Encoder;
use super::frontend::Frontend;
use super::kernels::Kernels;
use super::mem::Arena;
use super::weights::Weights;
use crate::error::{Error, Result};
use crate::manifest::Manifest;
use crate::timing::{self, HeadScores, Rounding};
use crate::tokenizer::WhisperTokenizer;
use crate::windows::{SpeechTimestampsMap, Window, WindowFile};
use crate::words::{self, Subsegment, WindowSegments, Word, WordTiming};

/// How to run
#[derive(Debug, Clone)]
pub struct Options {
    /// Windows decoded together
    pub batch: usize,
    /// Windows per encoder pass
    pub group: usize,
    /// A language code, or `None` to detect it per window
    pub language: Option<String>,
    /// Time cuBLASLt candidates per GEMM shape
    pub tune: bool,
    /// Use cuBLASLt for every GEMM (no GEMV kernels)
    pub cublas_only: bool,
}

/// One decoded window
#[derive(Debug, Clone, Serialize)]
pub struct WindowOut {
    /// Window start on the speech-only timeline, seconds
    pub offset: f64,
    /// Seconds of audio
    pub duration: f64,
    /// Language code used
    pub language: String,
    /// Generated text tokens (no prompt, no eos)
    pub tokens: Vec<u32>,
    /// Decoded text
    pub text: String,
    /// `P(<|nospeech|>)` at the sot position
    pub no_speech_prob: f32,
    /// Whether decoding stopped at eos (else at the length limit, without word timing)
    pub finished: bool,
    /// Words on the file's timeline
    pub words: Vec<Word>,
}

/// Seconds spent per stage
#[derive(Debug, Clone, Default, Serialize)]
pub struct StageTimes {
    /// Uploads and log-mel
    pub features_s: f64,
    /// Encoder and cross k/v
    pub encode_s: f64,
    /// Language detection and greedy decoding
    pub decode_s: f64,
    /// Downloads, DTW and word rules
    pub align_s: f64,
    /// Decoding steps summed over batches
    pub steps: usize,
}

/// A whole file
#[derive(Debug, Clone, Serialize)]
pub struct Transcript {
    /// Windows in order
    pub windows: Vec<WindowOut>,
    /// Per-stage times
    pub times: StageTimes,
    /// Wall seconds of [`Engine::transcribe`]
    pub wall_s: f64,
    /// Seconds of audio in the file
    pub audio_s: f64,
}

/// A loaded model with its buffers
pub struct Engine {
    dev: Device,
    /// The model's manifest
    pub manifest: Manifest,
    weights: Weights,
    tok: WhisperTokenizer,
    fe: Frontend,
    enc: Encoder,
    dec: Decoder,
    _scratch: Arena,
    /// Bytes of the scratch arena (everything but the weights)
    pub scratch_bytes: usize,
    opts: Options,
}

impl Engine {
    /// Loads kernels, weights and buffers
    ///
    /// # Errors
    ///
    /// When any of them fails to load or does not fit
    pub fn load(model: &Path, kernels: &Path, opts: Options) -> Result<Self> {
        if opts.batch == 0 || opts.group == 0 || opts.group > opts.batch {
            return Err(Error::invalid("need 1 <= group <= batch"));
        }
        let manifest = Manifest::load(model)?;
        let mut dev = Device::new(Kernels::open(kernels)?, opts.tune);
        dev.cublas_only = opts.cublas_only;
        let stream = dev.k.stream().clone();
        let weights = Weights::load(model, &manifest, &stream)?;
        let tok = WhisperTokenizer::from_file(
            &Manifest::path(model, &manifest.tokenizer),
            &manifest
                .tokens
                .languages
                .iter()
                .map(|(c, t)| (format!("<|{c}|>"), *t))
                .collect(),
        )?;
        let d = manifest.dims;
        let na = manifest.alignment_heads.len();
        let scratch_bytes = Frontend::bytes(opts.group, d.n_mels)
            + Encoder::bytes(&d, opts.group)
            + Decoder::bytes(&d, na, opts.batch);
        let mut scratch = Arena::new(&stream, scratch_bytes)?;
        let fe = Frontend::new(&dev, &mut scratch, opts.group, d.n_mels)?;
        let enc = Encoder::new(&mut scratch, &d, opts.group)?;
        let dec = Decoder::new(&dev, &mut scratch, &manifest, opts.batch)?;
        dev.sync()?;
        Ok(Self {
            dev,
            manifest,
            weights,
            tok,
            fe,
            enc,
            dec,
            _scratch: scratch,
            scratch_bytes,
            opts,
        })
    }

    /// Features, encoder and cross k/v for `windows` into decoder rows `0..`
    fn encode_batch(&self, audio: &[Vec<f32>], t: &mut StageTimes) -> Result<()> {
        for (g, group) in audio.chunks(self.opts.group).enumerate() {
            let t0 = Instant::now();
            let refs: Vec<&[f32]> = group.iter().map(Vec::as_slice).collect();
            self.fe.run(&self.dev, &refs)?;
            self.dev.sync()?;
            t.features_s += t0.elapsed().as_secs_f64();
            let t0 = Instant::now();
            self.enc
                .encode(&self.dev, &self.weights, self.fe.out, group.len())?;
            self.enc.cross_kv(
                &self.dev,
                &self.weights,
                self.dec.xkv,
                g * self.opts.group,
                group.len(),
            )?;
            self.dev.sync()?;
            t.encode_s += t0.elapsed().as_secs_f64();
        }
        Ok(())
    }

    /// Decodes one batch of windows; returns rows and each row's language code
    fn decode_batch(&mut self, b: usize, t: &mut StageTimes) -> Result<(Vec<Row>, Vec<String>)> {
        let t0 = Instant::now();
        let s = self.tok.special().clone();
        let lang = self.opts.language.clone();
        let base = self.tok.prompt(lang.as_deref().unwrap_or("en"), false)?;
        self.dec.reset(&self.dev, &vec![base.clone(); b])?;
        let (codes, start) = match &lang {
            Some(code) => (vec![code.clone(); b], 0),
            None if s.languages.is_empty() => (vec!["en".to_string(); b], 0),
            None => {
                let found = self.dec.detect(&self.dev, &self.weights, b)?;
                let codes = found
                    .iter()
                    .map(|&tk| s.language_code(tk).unwrap_or("en").to_string())
                    .collect();
                (codes, 1)
            }
        };
        t.steps += self
            .dec
            .run(&self.dev, &self.weights, b, base.len(), start)?;
        t.decode_s += t0.elapsed().as_secs_f64();
        Ok((self.dec.rows(&self.dev, b, base.len())?, codes))
    }

    /// One window's word timings from its decoded row (empty without eos or text)
    fn window_words(
        &self,
        row: &Row,
        prompt_len: usize,
        w: &Window,
        code: &str,
    ) -> Result<Vec<WordTiming>> {
        let eot = self.tok.special().eot;
        let text: Vec<u32> = row.tokens[prompt_len.min(row.tokens.len())..]
            .iter()
            .copied()
            .filter(|&t| t < eot)
            .collect();
        let finished = row.tokens.last() == Some(&eot);
        if !finished || text.is_empty() {
            return Ok(vec![]);
        }
        let hs = HeadScores {
            scores: &row.scores,
            rows: row.positions,
            heads: self.manifest.alignment_heads.len(),
        };
        let sot_len = prompt_len - 1;
        let Some(matrix) =
            timing::alignment_matrix(&hs, sot_len, text.len(), w.num_frames(), Rounding::Fp16)
        else {
            return Ok(vec![]);
        };
        let cols = matrix.len() / (text.len() + 1);
        let alignment = timing::negative_dtw(&matrix, text.len() + 1, cols);
        let mut with_eot = text.clone();
        with_eot.push(eot);
        let (ws, wt) = self.tok.split_to_word_tokens(&with_eot, code)?;
        let probs = &row.probs[prompt_len..prompt_len + text.len()];
        Ok(words::word_timings(&ws, &wt, &alignment, probs))
    }

    /// Transcribes every window of a `py/fw_windows.py dump`
    ///
    /// # Errors
    ///
    /// When a window does not fit the audio or the device fails
    pub fn transcribe(
        &mut self,
        file: &WindowFile,
        audio: &[f32],
        limit: Option<usize>,
    ) -> Result<Transcript> {
        let start = Instant::now();
        let mut t = StageTimes::default();
        let eot = self.tok.special().eot;
        let map = SpeechTimestampsMap::new(&file.speech_chunks);
        let prompt_len = self.tok.prompt("en", false)?.len();
        let windows = &file.windows[..limit.unwrap_or(usize::MAX).min(file.windows.len())];
        let mut out = vec![];
        let mut last_speech = 0.0;
        for batch in windows.chunks(self.opts.batch) {
            let audio_b = batch
                .iter()
                .map(|w| w.audio(audio))
                .collect::<Result<Vec<_>>>()?;
            self.encode_batch(&audio_b, &mut t)?;
            let (rows, codes) = self.decode_batch(batch.len(), &mut t)?;
            let t0 = Instant::now();
            let mut segs = vec![];
            let mut aligns = vec![];
            for ((row, w), code) in rows.iter().zip(batch).zip(&codes) {
                aligns.push(self.window_words(row, prompt_len, w, code)?);
                let text: Vec<u32> = row.tokens[prompt_len.min(row.tokens.len())..]
                    .iter()
                    .copied()
                    .filter(|&tk| tk < eot)
                    .collect();
                segs.push(WindowSegments {
                    seek: w.seek(),
                    subsegments: vec![Subsegment {
                        start: w.offset,
                        end: w.offset + w.duration,
                        tokens: text,
                        words: vec![],
                    }],
                });
            }
            last_speech = words::add_word_timestamps(&mut segs, aligns, eot, last_speech);
            for (((seg, row), w), code) in segs.into_iter().zip(&rows).zip(batch).zip(&codes) {
                let sub = seg
                    .subsegments
                    .into_iter()
                    .next()
                    .ok_or_else(|| Error::invalid("no segment"))?;
                let mut ws = sub.words;
                map.restore_words(&mut ws);
                out.push(WindowOut {
                    offset: w.offset,
                    duration: w.duration,
                    language: code.clone(),
                    text: self.tok.decode(&sub.tokens)?,
                    tokens: sub.tokens,
                    no_speech_prob: row.no_speech_prob,
                    finished: row.tokens.last() == Some(&eot),
                    words: ws,
                });
            }
            t.align_s += t0.elapsed().as_secs_f64();
        }
        Ok(Transcript {
            windows: out,
            times: t,
            wall_s: start.elapsed().as_secs_f64(),
            audio_s: file.samples as f64 / 16_000.0,
        })
    }

    /// Greedy tokens (prompt included) of windows whose features are given directly
    /// (`[n, n_mels, 3000]` f32, e.g. a reference's), decoded `b` at a time with a fixed
    /// language, `batch` (at most the engine's) at a time; the parity harness's entry point
    ///
    /// # Errors
    ///
    /// When the device fails
    pub fn decode_features(
        &mut self,
        features: &[f32],
        n: usize,
        language: &str,
        batch: usize,
    ) -> Result<Vec<Vec<u32>>> {
        let d = self.manifest.dims;
        let per = d.n_mels * crate::config::MEL_FRAMES;
        if features.len() != n * per || batch == 0 || batch > self.opts.batch {
            return Err(Error::invalid(
                "features do not hold n windows, or batch is out of range",
            ));
        }
        let prompt = self.tok.prompt(language, false)?;
        let mut out = vec![];
        for chunk in (0..n).collect::<Vec<_>>().chunks(batch) {
            for (g, group) in chunk.chunks(self.opts.group).enumerate() {
                let host: Vec<u16> = group
                    .iter()
                    .flat_map(|&i| {
                        features[i * per..(i + 1) * per]
                            .iter()
                            .map(|&v| half::f16::from_f32(v).to_bits())
                    })
                    .collect();
                super::mem::write(self.dev.k.stream(), self.fe.out.sub(0, host.len())?, &host)?;
                self.enc
                    .encode(&self.dev, &self.weights, self.fe.out, group.len())?;
                self.enc.cross_kv(
                    &self.dev,
                    &self.weights,
                    self.dec.xkv,
                    g * self.opts.group,
                    group.len(),
                )?;
            }
            self.dec
                .reset(&self.dev, &vec![prompt.clone(); chunk.len()])?;
            self.dec
                .run(&self.dev, &self.weights, chunk.len(), prompt.len(), 0)?;
            out.extend(
                self.dec
                    .rows(&self.dev, chunk.len(), prompt.len())?
                    .into_iter()
                    .map(|r| r.tokens),
            );
        }
        Ok(out)
    }

    /// The device features of windows of audio, `[n, n_mels, 3000]` as f32 (front-end parity)
    ///
    /// # Errors
    ///
    /// When the device fails
    pub fn features(&self, audio: &[Vec<f32>]) -> Result<Vec<f32>> {
        let mut out = vec![];
        for group in audio.chunks(self.opts.group) {
            let refs: Vec<&[f32]> = group.iter().map(Vec::as_slice).collect();
            self.fe.run(&self.dev, &refs)?;
            let per = self.manifest.dims.n_mels * crate::config::MEL_FRAMES;
            let h = super::mem::read(self.dev.k.stream(), self.fe.out.sub(0, group.len() * per)?)?;
            out.extend(h.into_iter().map(|b| half::f16::from_bits(b).to_f32()));
        }
        Ok(out)
    }

    /// The encoder output of one window's features (`[n_mels, 3000]` f32) as f32 `[1500, d]`
    ///
    /// # Errors
    ///
    /// When the device fails
    pub fn encoder_output(&self, features: &[f32]) -> Result<Vec<f32>> {
        let host: Vec<u16> = features
            .iter()
            .map(|&v| half::f16::from_f32(v).to_bits())
            .collect();
        super::mem::write(self.dev.k.stream(), self.fe.out.sub(0, host.len())?, &host)?;
        self.enc.encode(&self.dev, &self.weights, self.fe.out, 1)?;
        let n = crate::config::ENCODER_POSITIONS * self.manifest.dims.d_model;
        let h = super::mem::read(self.dev.k.stream(), self.enc.eh.sub(0, n)?)?;
        Ok(h.into_iter()
            .map(|b| half::f16::from_bits(b).to_f32())
            .collect())
    }
}
