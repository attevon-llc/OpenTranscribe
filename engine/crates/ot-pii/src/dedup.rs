//! `EntityRecognizer.remove_duplicates` (Presidio 2.2.366 `entity_recognizer.py`).

use crate::RecognizerResult;

/// Remove zero-score results, exact duplicates and results contained in another of the same
/// entity type with an equal or higher score; return them in Presidio's score-first order.
///
/// Python first takes `list(set(results))`: `RecognizerResult` equality and hash cover entity,
/// start, end and score but not the recognizer, so of several equal results the **first** in
/// input order survives and carries its recognizer name. The sorts are stable and their keys
/// separate every pair of unequal results, so the hash order of the set never shows.
pub(crate) fn remove_duplicates(results: Vec<RecognizerResult>) -> Vec<RecognizerResult> {
    let mut unique: Vec<RecognizerResult> = Vec::with_capacity(results.len());
    for r in results {
        if !unique.iter().any(|u| same(u, &r)) {
            unique.push(r);
        }
    }
    unique.sort_by(|a, b| {
        a.entity_type
            .cmp(&b.entity_type)
            .then(a.start.cmp(&b.start))
            .then(b.len().cmp(&a.len()))
            .then(b.score.total_cmp(&a.score))
    });
    let mut kept: Vec<RecognizerResult> = Vec::with_capacity(unique.len());
    let mut group: Option<String> = None;
    let mut active: Vec<usize> = Vec::new();
    for r in unique {
        if group.as_deref() != Some(r.entity_type.as_str()) {
            group = Some(r.entity_type.clone());
            active.clear();
        }
        if r.score == 0.0 {
            continue;
        }
        active.retain(|&i| kept.get(i).is_some_and(|f| f.end >= r.start));
        let contained = active.iter().any(|&i| {
            kept.get(i)
                .is_some_and(|f| r.start >= f.start && r.end <= f.end && r.score <= f.score)
        });
        if !contained {
            active.push(kept.len());
            kept.push(r);
        }
    }
    kept.sort_by(|a, b| {
        b.score
            .total_cmp(&a.score)
            .then(a.start.cmp(&b.start))
            .then(b.len().cmp(&a.len()))
    });
    kept
}

/// `RecognizerResult.__eq__`: entity, indices and score.
fn same(a: &RecognizerResult, b: &RecognizerResult) -> bool {
    a.entity_type == b.entity_type && a.start == b.start && a.end == b.end && a.score == b.score
}

#[cfg(test)]
mod tests {
    use super::*;

    fn r(entity: &str, start: usize, end: usize, score: f64, rec: &str) -> RecognizerResult {
        RecognizerResult {
            entity_type: entity.to_owned(),
            start,
            end,
            score,
            recognizer: rec.to_owned(),
        }
    }

    #[test]
    fn keeps_the_container_and_the_first_of_equal_results() {
        let out = remove_duplicates(vec![
            r("US_SSN", 0, 11, 0.85, "UsSsnRecognizer"),
            r("US_SSN", 0, 11, 1.0, "PatternRecognizer"),
            r("US_SSN", 4, 11, 0.05, "UsSsnRecognizer"),
            r("PHONE_NUMBER", 0, 11, 0.4, "PhoneRecognizer"),
            r("PHONE_NUMBER", 0, 11, 0.4, "Other"),
            r("CREDIT_CARD", 20, 30, 0.0, "CreditCardRecognizer"),
        ]);
        assert_eq!(
            out,
            vec![
                r("US_SSN", 0, 11, 1.0, "PatternRecognizer"),
                r("PHONE_NUMBER", 0, 11, 0.4, "PhoneRecognizer"),
            ]
        );
    }

    #[test]
    fn a_contained_result_with_a_higher_score_survives() {
        let out = remove_duplicates(vec![
            r("US_BANK_NUMBER", 0, 12, 0.05, "UsBankRecognizer"),
            r("US_BANK_NUMBER", 2, 10, 0.4, "UsBankRecognizer"),
        ]);
        assert_eq!(out.len(), 2);
        assert_eq!(out.first().map(|x| x.start), Some(2));
    }

    #[test]
    fn groups_restart_per_entity_type() {
        let out = remove_duplicates(vec![
            r("B", 0, 10, 0.5, "x"),
            r("A", 2, 4, 0.5, "x"),
            r("B", 2, 4, 0.5, "x"),
        ]);
        assert_eq!(out, vec![r("B", 0, 10, 0.5, "x"), r("A", 2, 4, 0.5, "x")]);
    }
}
