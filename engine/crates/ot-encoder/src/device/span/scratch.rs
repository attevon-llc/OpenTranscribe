//! The span head's device buffers, grown to the largest pass seen, and the host index tables
//! of one pass.

use std::collections::VecDeque;
use std::sync::Arc;

use cudakit::cudarc::driver::{CudaSlice, CudaStream, DeviceRepr, ValidAsZeroBits};
use ot_nn::kernels::lstm::BiLstmScratch;

use super::head::Dims;
use crate::device::device_error;
use crate::error::EncoderError;
use crate::span::SpanBatch;

/// Word slots per text are a multiple of this, so a cuBLASLt plan serves nearby lengths.
pub(super) const WORD_ROUND: usize = 8;

/// The host side of one pass's head: where each word and label sits in the pass's `X`.
#[derive(Debug, Clone, PartialEq, Eq)]
pub(super) struct PassLayout {
    /// Texts in the pass.
    pub(super) rows: usize,
    /// Word slots per text: the most words of any, rounded up to [`WORD_ROUND`].
    pub(super) words: usize,
    /// Label slots per text: the most labels of any (at least 1).
    pub(super) classes: usize,
    /// `[rows · words]` token index in `X` of each word's first sub-token, -1 for none.
    pub(super) word_index: Vec<i32>,
    /// `[rows · classes]` token index of each `<<ENT>>`, -1 past a text's labels.
    pub(super) label_index: Vec<i32>,
    /// `[rows]` words per text.
    pub(super) word_lens: Vec<u32>,
    /// `[rows]` labels per text.
    pub(super) row_classes: Vec<usize>,
}

impl PassLayout {
    /// The layout of `batch`'s rows `first..first + rows`, in a pass of `bucket` tokens a row.
    ///
    /// # Errors
    ///
    /// [`EncoderError::Shape`] for an index that does not fit an `i32`.
    pub(super) fn new(
        batch: &SpanBatch,
        (first, rows, bucket): (usize, usize, usize),
        class_token: u32,
    ) -> Result<Self, EncoderError> {
        let shape = |what: &str| EncoderError::Shape(format!("{what} does not fit an i32"));
        let to_i32 = |v: usize| i32::try_from(v).map_err(|_| shape("a token index"));
        let texts = batch.words().get(first..first + rows).unwrap_or(&[]);
        let labels: Vec<Vec<usize>> = (first..first + rows)
            .map(|r| batch.label_tokens(r, class_token))
            .collect();
        let most_words = texts.iter().map(Vec::len).max().unwrap_or(0).max(1);
        let words = most_words.next_multiple_of(WORD_ROUND);
        let classes = labels.iter().map(Vec::len).max().unwrap_or(0).max(1);
        let mut word_index = vec![-1i32; rows * words];
        let mut label_index = vec![-1i32; rows * classes];
        for (r, (text, label)) in texts.iter().zip(&labels).enumerate() {
            for (w, t) in text.iter().enumerate() {
                if let Some(t) = t {
                    word_index[r * words + w] = to_i32(r * bucket + t)?;
                }
            }
            for (c, t) in label.iter().enumerate() {
                label_index[r * classes + c] = to_i32(r * bucket + t)?;
            }
        }
        Ok(Self {
            rows,
            words,
            classes,
            word_index,
            label_index,
            word_lens: texts
                .iter()
                .map(|t| u32::try_from(t.len()).map_err(|_| shape("a word count")))
                .collect::<Result<_, _>>()?,
            row_classes: labels.iter().map(Vec::len).collect(),
        })
    }
}

/// A grow-only device buffer.
#[derive(Debug)]
pub(super) struct Grow<T: DeviceRepr> {
    slice: Option<CudaSlice<T>>,
}

impl<T: DeviceRepr + ValidAsZeroBits> Grow<T> {
    const fn new() -> Self {
        Self { slice: None }
    }

    /// Reallocates the buffer when it holds fewer than `n` values (its old values are lost).
    pub(super) fn ensure(
        &mut self,
        stream: &Arc<CudaStream>,
        n: usize,
    ) -> Result<(), EncoderError> {
        if self.slice.as_ref().is_none_or(|s| s.len() < n) {
            self.slice = None;
            self.slice = Some(stream.alloc_zeros(n.max(1)).map_err(device_error)?);
        }
        Ok(())
    }

    /// The buffer.
    pub(super) fn get(&self) -> Result<&CudaSlice<T>, EncoderError> {
        self.slice.as_ref().ok_or_else(unallocated)
    }

    /// The buffer, writable.
    pub(super) fn get_mut(&mut self) -> Result<&mut CudaSlice<T>, EncoderError> {
        self.slice.as_mut().ok_or_else(unallocated)
    }

    /// Device bytes held.
    fn bytes(&self) -> usize {
        self.slice.as_ref().map_or(0, |s| s.len() * size_of::<T>())
    }
}

fn unallocated() -> EncoderError {
    EncoderError::Device("a span scratch buffer used before it was sized".into())
}

/// The head's buffers, grown to the largest pass seen.
#[derive(Debug)]
pub(super) struct SpanScratch {
    pub(super) word_index: Grow<i32>,
    pub(super) label_index: Grow<i32>,
    pub(super) word_lens: Grow<u32>,
    pub(super) words: Grow<u16>,
    pub(super) labels: Grow<u16>,
    pub(super) lstm_out: Grow<u16>,
    pub(super) wide: Grow<u16>,
    pub(super) reps: Grow<u16>,
    pub(super) halves: [Grow<f32>; 2],
    pub(super) label_reps: Grow<f32>,
    pub(super) span_hidden: Grow<u16>,
    pub(super) span_reps: Grow<f32>,
    pub(super) scores: Grow<f32>,
    pub(super) lstm: VecDeque<BiLstmScratch>,
}

impl SpanScratch {
    pub(super) const fn new() -> Self {
        Self {
            word_index: Grow::new(),
            label_index: Grow::new(),
            word_lens: Grow::new(),
            words: Grow::new(),
            labels: Grow::new(),
            lstm_out: Grow::new(),
            wide: Grow::new(),
            reps: Grow::new(),
            halves: [Grow::new(), Grow::new()],
            label_reps: Grow::new(),
            span_hidden: Grow::new(),
            span_reps: Grow::new(),
            scores: Grow::new(),
            lstm: VecDeque::new(),
        }
    }
}

impl SpanScratch {
    /// Device bytes held, the BiLSTM scratches' gates included.
    pub(super) fn bytes(&self) -> usize {
        let [h0, h1] = &self.halves;
        [
            self.word_index.bytes(),
            self.label_index.bytes(),
            self.word_lens.bytes(),
            self.words.bytes(),
            self.labels.bytes(),
            self.lstm_out.bytes(),
            self.wide.bytes(),
            self.reps.bytes(),
            h0.bytes(),
            h1.bytes(),
            self.label_reps.bytes(),
            self.span_hidden.bytes(),
            self.span_reps.bytes(),
            self.scores.bytes(),
        ]
        .iter()
        .sum::<usize>()
            + self
                .lstm
                .iter()
                .map(|l| {
                    let s = l.shape();
                    s.batch * s.steps * 8 * s.hidden * size_of::<f32>()
                })
                .sum::<usize>()
    }
}

/// Device bytes of one BiLSTM call's gates at `n` texts of `w` word slots (hidden `d / 2`).
pub(super) fn lstm_bytes(n: usize, w: usize, d: usize) -> usize {
    n * w * 8 * (d / 2) * size_of::<f32>()
}

/// Device bytes [`SpanScratch::size`] allocates for `dims`, with one BiLSTM call's gates: the
/// buffers mirror `size`, element for element.
pub(super) fn bound(dims: Dims) -> usize {
    let Dims {
        n,
        w,
        c,
        k,
        d,
        wide,
    } = dims;
    let (i32s, halves, floats) = (
        n * w + n * c + n,
        n * w * d + n * c * d + n * w * d + n * w.max(c) * wide + n * w * d,
        2 * n * w * wide + n * c * d,
    );
    let group = dims.group();
    i32s * 4
        + (halves + group * w * k * wide) * 2
        + (floats + group * w * k * d + n * w * k * c) * 4
        + lstm_bytes(n, w, d)
}

impl SpanScratch {
    /// Grows every buffer to `dims` and uploads the pass's index tables.
    ///
    /// # Errors
    ///
    /// [`EncoderError::Device`] when an allocation or copy fails.
    pub(super) fn size(
        &mut self,
        stream: &Arc<CudaStream>,
        layout: &PassLayout,
        dims: Dims,
    ) -> Result<(), EncoderError> {
        let Dims {
            n,
            w,
            c,
            k,
            d,
            wide,
        } = dims;
        self.word_index.ensure(stream, n * w)?;
        self.label_index.ensure(stream, n * c)?;
        self.word_lens.ensure(stream, n)?;
        self.words.ensure(stream, n * w * d)?;
        self.labels.ensure(stream, n * c * d)?;
        self.lstm_out.ensure(stream, n * w * d)?;
        self.wide.ensure(stream, n * w.max(c) * wide)?;
        self.reps.ensure(stream, n * w * d)?;
        for half in &mut self.halves {
            half.ensure(stream, n * w * wide)?;
        }
        self.label_reps.ensure(stream, n * c * d)?;
        let group = dims.group();
        self.span_hidden.ensure(stream, group * w * k * wide)?;
        self.span_reps.ensure(stream, group * w * k * d)?;
        self.scores.ensure(stream, n * w * k * c)?;
        let upload = |e: cudakit::cudarc::driver::DriverError| device_error(e);
        stream
            .memcpy_htod(
                &layout.word_index,
                &mut self.word_index.get_mut()?.slice_mut(..n * w),
            )
            .map_err(upload)?;
        stream
            .memcpy_htod(
                &layout.label_index,
                &mut self.label_index.get_mut()?.slice_mut(..n * c),
            )
            .map_err(upload)?;
        stream
            .memcpy_htod(
                &layout.word_lens,
                &mut self.word_lens.get_mut()?.slice_mut(..n),
            )
            .map_err(upload)
    }
}
