//! The fake GLiNER model of `scripts/bench/pii_oracle/gliner_fake.py`, rule for rule (see its
//! docstring): the oracle ran the app's analyzer with that fake, so the analyzer here with this
//! one must give the same rows.

use std::sync::Mutex;

use ot_pii::{Error, SpanModel, SpanOptions, SpanPrediction};

/// Records every label it was asked for, as the Python fake does.
#[derive(Default)]
pub(crate) struct FakeGliner {
    pub labels: Mutex<Vec<String>>,
}

/// Maximal runs of code points satisfying `member`, as `(start, end)` code-point ranges.
fn runs(chars: &[char], member: impl Fn(char) -> bool) -> Vec<(usize, usize)> {
    let mut out = Vec::new();
    let mut start = None;
    for (i, &c) in chars.iter().chain(std::iter::once(&'\0')).enumerate() {
        match (member(c), start) {
            (true, None) => start = Some(i),
            (false, Some(s)) => {
                out.push((s, i));
                start = None;
            }
            _ => {}
        }
    }
    out
}

pub(crate) fn predict(text: &str, labels: &[String], threshold: f64) -> Vec<SpanPrediction> {
    let wants = |l: &str| labels.iter().any(|x| x == l);
    let chars: Vec<char> = text.chars().collect();
    let mut found: Vec<(usize, usize, &str, f64)> = Vec::new();
    let words: Vec<(usize, usize)> = runs(&chars, |c| c.is_ascii_alphabetic())
        .into_iter()
        .filter(|&(s, e)| e - s >= 2 && chars.get(s).is_some_and(char::is_ascii_uppercase))
        .collect();
    for &(s, e) in &words {
        let score = 0.3 + ((e - s) % 7) as f64 / 10.0;
        if wants("person") && score >= threshold {
            found.push((s, e, "person", score));
        }
        if wants("organization") && e - s >= 5 {
            found.push((s, e, "organization", 0.6));
        }
    }
    for pair in words.windows(2) {
        if let [(s1, e1), (s2, e2)] = *pair
            && wants("name")
            && chars.get(e1..s2) == Some(&[' '][..])
        {
            found.push((s1, e2, "name", 0.9));
        }
    }
    for (s, e) in runs(&chars, |c| c.is_ascii_digit()) {
        if wants("PHONE_NUMBER") && e - s >= 7 {
            found.push((s, e, "PHONE_NUMBER", 0.95));
        }
    }
    found.sort_by(|a, b| (a.0, a.1, a.2).cmp(&(b.0, b.1, b.2)));
    found
        .into_iter()
        .map(|(start, end, label, score)| SpanPrediction {
            label: label.to_owned(),
            start,
            end,
            score,
        })
        .collect()
}

impl SpanModel for FakeGliner {
    fn predict_entities(
        &self,
        text: &str,
        labels: &[String],
        options: &SpanOptions,
    ) -> Result<Vec<SpanPrediction>, Error> {
        if let Ok(mut seen) = self.labels.lock() {
            for l in labels {
                if !seen.contains(l) {
                    seen.push(l.clone());
                }
            }
        }
        Ok(predict(text, labels, options.threshold))
    }
}
