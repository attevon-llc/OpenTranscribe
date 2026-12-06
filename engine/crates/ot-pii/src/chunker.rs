//! Presidio 2.2.366's text chunking for span models (`chunkers/character_based_text_chunker.py`,
//! `chunkers/base_chunker.py`): split at word boundaries with an overlap, run the model per
//! chunk, and merge the predictions, dropping the duplicates the overlap produced.
//!
//! Offsets are code points, as in Python.

use ot_spacy::unicode::is_space;

use crate::RecognizerResult;

/// One chunk (`TextChunk`): its code-point range in the text.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(crate) struct Chunk {
    pub start: usize,
    pub end: usize,
}

/// `CharacterBasedTextChunker(chunk_size, chunk_overlap)` with the default boundaries
/// (`" "` and `"\n"`): chunks of `size` code points, each extended to the next boundary, the
/// next one starting `overlap` back and moved forward to a boundary.
pub(crate) fn chunk(chars: &[char], size: usize, overlap: usize) -> Vec<Chunk> {
    let boundary = |at: usize| chars.get(at).is_some_and(|c| matches!(c, ' ' | '\n'));
    let len = chars.len();
    let mut out = Vec::new();
    let mut start = 0;
    while start < len {
        let mut end = if start + size < len {
            start + size
        } else {
            len
        };
        while end < len && !boundary(end) {
            end += 1;
        }
        out.push(Chunk { start, end });
        if end >= len {
            break;
        }
        start = end.saturating_sub(overlap);
        while start < end && !boundary(start) {
            start += 1;
        }
    }
    out
}

/// `not s.strip()`: empty or all whitespace.
fn blank(chars: &[char]) -> bool {
    chars.iter().all(|&c| is_space(c))
}

/// `_process_chunks_marking_edges`: whether a prediction at `start..end` of chunk `idx` (of
/// `count`) touches an inner chunk edge, at its start and at its end.
pub(crate) fn edges(
    chunk: &[char],
    idx: usize,
    count: usize,
    start: usize,
    end: usize,
) -> (bool, bool) {
    let before = chunk.get(..start.min(chunk.len())).unwrap_or_default();
    let after = chunk.get(end.min(chunk.len())..).unwrap_or_default();
    (idx > 0 && blank(before), idx + 1 < count && blank(after))
}

/// `deduplicate_overlapping_entities(predictions, 0.5, at_chunk_edge)`: highest score first,
/// a same-type prediction overlapping a kept one by more than half of the shorter is a
/// duplicate, unless it completes a kept prediction cut by a chunk edge; then by start.
pub(crate) fn deduplicate(
    predictions: Vec<RecognizerResult>,
    at_edge: &[(bool, bool)],
) -> Vec<RecognizerResult> {
    let mut order: Vec<usize> = (0..predictions.len()).collect();
    order.sort_by(|&a, &b| {
        let score = |i: usize| predictions.get(i).map_or(0.0, |p| p.score);
        score(b).total_cmp(&score(a))
    });
    let mut unique: Vec<(RecognizerResult, (bool, bool))> = Vec::new();
    for idx in order {
        let (Some(pred), Some(&edge)) = (predictions.get(idx), at_edge.get(idx)) else {
            continue;
        };
        let duplicates: Vec<usize> = unique
            .iter()
            .enumerate()
            .filter(|(_, (kept, _))| is_duplicate(pred, kept))
            .map(|(i, _)| i)
            .collect();
        match duplicates.as_slice() {
            [] => unique.push((pred.clone(), edge)),
            [only] => {
                if let Some(slot) = unique.get_mut(*only)
                    && completes_cut(pred, edge, &slot.0, slot.1)
                {
                    *slot = (pred.clone(), edge);
                }
            }
            _ => {}
        }
    }
    let mut out: Vec<RecognizerResult> = unique.into_iter().map(|(p, _)| p).collect();
    out.sort_by_key(|p| p.start);
    out
}

fn is_duplicate(pred: &RecognizerResult, kept: &RecognizerResult) -> bool {
    if pred.entity_type != kept.entity_type {
        return false;
    }
    let start = pred.start.max(kept.start);
    let end = pred.end.min(kept.end);
    if start >= end || pred.is_empty() || kept.is_empty() {
        return false;
    }
    let shorter = pred.len().min(kept.len());
    (end - start) as f64 / shorter as f64 > 0.5
}

fn completes_cut(
    pred: &RecognizerResult,
    pred_edge: (bool, bool),
    kept: &RecognizerResult,
    kept_edge: (bool, bool),
) -> bool {
    if pred.start > kept.start || pred.end < kept.end {
        return false;
    }
    let extends_start = kept_edge.0 && !pred_edge.0 && pred.start < kept.start;
    let extends_end = kept_edge.1 && !pred_edge.1 && pred.end > kept.end;
    extends_start || extends_end
}

#[cfg(test)]
mod tests {
    use super::*;

    fn r(entity: &str, start: usize, end: usize, score: f64) -> RecognizerResult {
        RecognizerResult {
            entity_type: entity.to_owned(),
            start,
            end,
            score,
            recognizer: "GLiNERRecognizer".to_owned(),
        }
    }

    #[test]
    fn chunks_extend_to_word_boundaries_and_overlap() {
        // Presidio: CharacterBasedTextChunker(10, 4).chunk("aaaa bbbb cccc dddd eeee")
        // -> [(0, 14), (14, 24)]: the overlap start, 10, moves forward to the space at 14.
        let chars: Vec<char> = "aaaa bbbb cccc dddd eeee".chars().collect();
        assert_eq!(
            chunk(&chars, 10, 4),
            vec![Chunk { start: 0, end: 14 }, Chunk { start: 14, end: 24 }]
        );
        let none: Vec<char> = Vec::new();
        assert!(chunk(&none, 10, 4).is_empty());
        let one: Vec<char> = "short".chars().collect();
        assert_eq!(chunk(&one, 250, 50), vec![Chunk { start: 0, end: 5 }]);
    }

    #[test]
    fn a_text_without_boundaries_is_one_chunk() {
        let chars: Vec<char> = "x".repeat(30).chars().collect();
        assert_eq!(chunk(&chars, 10, 4), vec![Chunk { start: 0, end: 30 }]);
    }

    #[test]
    fn keeps_the_best_duplicate_and_prefers_the_uncut_one() {
        let out = deduplicate(
            vec![
                r("PERSON", 0, 10, 0.5),
                r("PERSON", 2, 10, 0.9),
                r("PERSON", 20, 25, 0.4),
            ],
            &[(false, false); 3],
        );
        assert_eq!(out, vec![r("PERSON", 2, 10, 0.9), r("PERSON", 20, 25, 0.4)]);
        // The kept 0.9 prediction is cut at its start by a chunk edge; the 0.5 one contains
        // it and extends past that edge, so it replaces it.
        let out = deduplicate(
            vec![r("PERSON", 0, 10, 0.5), r("PERSON", 2, 10, 0.9)],
            &[(false, false), (true, false)],
        );
        assert_eq!(out, vec![r("PERSON", 0, 10, 0.5)]);
    }

    #[test]
    fn edges_need_only_whitespace_between_span_and_chunk_end() {
        let c: Vec<char> = "  Ann met Bo ".chars().collect();
        assert_eq!(edges(&c, 1, 3, 2, 5), (true, false));
        assert_eq!(edges(&c, 0, 3, 2, 5), (false, false));
        assert_eq!(edges(&c, 1, 3, 10, 12), (false, true));
        assert_eq!(edges(&c, 2, 3, 10, 12), (false, false));
    }
}
