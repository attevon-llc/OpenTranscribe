//! GLiNER's span decoder on the CPU: gliner 0.2.30 `decoding/decoder.py`, `SpanDecoder.decode`
//! for one text (`_decode_batch` takes `_decode_batch_item` at batch size 1, which is how
//! `predict_entities` calls it) and `BaseDecoder.greedy_search`, with `decoding/utils.py`'s
//! overlap tests.
//!
//! Input is the sigmoid of the logits, `[words][max_width][classes]` (`calibrated_sigmoid` with
//! GLiNER-PII's configuration is the plain sigmoid: temperature 1, bias 0).

use super::SpanOptions;

/// One kept span, in word indices.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct DecodedSpan {
    /// First word.
    pub start: usize,
    /// Last word (inclusive).
    pub end: usize,
    /// The class (label) index.
    pub class: usize,
    /// The probability, as the FP32 value the model produced.
    pub score: f32,
}

/// The span probabilities of one text.
#[derive(Debug, Clone, Copy)]
pub struct SpanProbs<'a> {
    /// `[words][max_width][classes]`, row-major.
    pub probs: &'a [f32],
    /// Words in the text (`len(tokens)`): spans past the last word are dropped.
    pub words: usize,
    /// Span widths per start (`max_width`).
    pub max_width: usize,
    /// Classes.
    pub classes: usize,
}

/// `_decode_batch_item` then `greedy_search`: every `(start, width, class)` whose probability
/// is above the threshold (in that row-major order, as `torch.where`), the spans past the text
/// dropped, then kept greedily from the highest score down (a stable sort, so ties keep that
/// order) unless they clash with a kept one, and returned sorted by start (stable).
///
/// The threshold is compared in FP32: PyTorch casts the Python float to the tensor's type.
pub fn decode(p: SpanProbs<'_>, options: &SpanOptions) -> Vec<DecodedSpan> {
    let threshold = options.threshold as f32;
    let mut candidates = Vec::new();
    let row = p.max_width * p.classes;
    for (start, widths) in p.probs.chunks_exact(row.max(1)).enumerate() {
        for (width, classes) in widths.chunks_exact(p.classes.max(1)).enumerate() {
            for (class, &score) in classes.iter().enumerate() {
                if score > threshold && start + width < p.words {
                    candidates.push(DecodedSpan {
                        start,
                        end: start + width,
                        class,
                        score,
                    });
                }
            }
        }
    }
    greedy(candidates, options)
}

/// `BaseDecoder.greedy_search`.
fn greedy(mut spans: Vec<DecodedSpan>, options: &SpanOptions) -> Vec<DecodedSpan> {
    spans.sort_by(|a, b| b.score.total_cmp(&a.score));
    let mut kept: Vec<DecodedSpan> = Vec::new();
    for span in spans {
        let clash = |other: &DecodedSpan| {
            if options.flat_ner {
                overlapping(span, *other, options.multi_label)
            } else {
                overlapping_nested(span, *other, options.multi_label)
            }
        };
        if !kept.iter().any(clash) {
            kept.push(span);
        }
    }
    kept.sort_by_key(|s| s.start);
    kept
}

/// `has_overlapping`: the same bounds clash unless `multi_label`; otherwise any shared word.
fn overlapping(a: DecodedSpan, b: DecodedSpan, multi_label: bool) -> bool {
    if (a.start, a.end) == (b.start, b.end) {
        return !multi_label;
    }
    !(a.start > b.end || b.start > a.end)
}

/// `has_overlapping_nested`: the same bounds clash unless `multi_label`; otherwise spans clash
/// when they share a word and neither contains the other.
fn overlapping_nested(a: DecodedSpan, b: DecodedSpan, multi_label: bool) -> bool {
    if (a.start, a.end) == (b.start, b.end) {
        return !multi_label;
    }
    let nested = (a.start <= b.start && a.end >= b.end) || (b.start <= a.start && b.end >= a.end);
    !((a.start > b.end || b.start > a.end) || nested)
}

#[cfg(test)]
mod tests {
    use super::*;

    const APP: SpanOptions = SpanOptions {
        flat_ner: false,
        threshold: 0.30,
        multi_label: true,
    };

    fn span(start: usize, end: usize, class: usize, score: f32) -> DecodedSpan {
        DecodedSpan {
            start,
            end,
            class,
            score,
        }
    }

    /// `[words][2][2]` probabilities with the given entries set.
    fn probs(words: usize, set: &[(usize, usize, usize, f32)]) -> Vec<f32> {
        let mut p = vec![0.0; words * 4];
        for &(s, w, c, v) in set {
            p[(s * 2 + w) * 2 + c] = v;
        }
        p
    }

    fn run(words: usize, set: &[(usize, usize, usize, f32)], o: &SpanOptions) -> Vec<DecodedSpan> {
        let p = probs(words, set);
        decode(
            SpanProbs {
                probs: &p,
                words,
                max_width: 2,
                classes: 2,
            },
            o,
        )
    }

    #[test]
    fn nested_multi_label_keeps_nesting_and_labels_but_not_crossing_spans() {
        let got = run(
            4,
            &[
                (0, 1, 0, 0.9),  // words 0-1
                (1, 0, 0, 0.8),  // word 1, inside 0-1: kept
                (1, 0, 1, 0.7),  // word 1 again, other label: kept (multi_label)
                (1, 1, 1, 0.6),  // words 1-2 cross 0-1: dropped
                (3, 1, 0, 0.99), // past the last word: dropped
                (2, 0, 0, 0.3),  // not above 0.3 in FP32
            ],
            &APP,
        );
        assert_eq!(
            got,
            [span(0, 1, 0, 0.9), span(1, 1, 0, 0.8), span(1, 1, 1, 0.7)]
        );
    }

    #[test]
    fn flat_single_label_keeps_only_disjoint_spans() {
        let flat = SpanOptions {
            flat_ner: true,
            multi_label: false,
            ..APP
        };
        let got = run(4, &[(0, 1, 0, 0.9), (1, 0, 1, 0.95), (2, 0, 0, 0.5)], &flat);
        assert_eq!(got, [span(1, 1, 1, 0.95), span(2, 2, 0, 0.5)]);
    }

    #[test]
    fn equal_scores_keep_torch_where_order() {
        // Two crossing spans at the same score: the first in (start, width, class) order wins.
        let got = run(3, &[(0, 1, 0, 0.5), (1, 1, 0, 0.5)], &APP);
        assert_eq!(got, [span(0, 1, 0, 0.5)]);
    }
}
