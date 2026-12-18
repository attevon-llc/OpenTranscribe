//! Reading the engine's `/metrics` (Prometheus text exposition) for what the cell runner needs:
//! counters and the p95 of a histogram over the run.
//!
//! `prometheus-client` (what the engine writes with) only encodes, and no decoder is in the tree,
//! so this reads the three line shapes of the text format: `name value`, `name{labels} value`
//! and the `# ` comments it skips. Format:
//! <https://prometheus.io/docs/instrumenting/exposition_formats/#text-based-format>. The
//! quantile is the one of PromQL's `histogram_quantile`, linear inside the bucket the rank falls
//! in: <https://prometheus.io/docs/prometheus/latest/querying/functions/#histogram_quantile>.

use std::collections::BTreeMap;

/// One sample line.
#[derive(Debug, Clone, PartialEq)]
pub(crate) struct Sample {
    /// Metric name, `_bucket`, `_sum`, `_count` and `_total` suffixes included.
    pub name: String,
    /// Labels.
    pub labels: BTreeMap<String, String>,
    /// Value.
    pub value: f64,
}

/// All samples of one scrape.
#[derive(Debug, Clone, Default, PartialEq)]
pub(crate) struct Scrape {
    samples: Vec<Sample>,
    text: String,
}

/// Cumulative buckets `(le, count)`, ascending by `le`.
#[derive(Debug, Clone, Default, PartialEq)]
pub(crate) struct Buckets(Vec<(f64, f64)>);

impl Scrape {
    /// Parses an exposition; a line that is not a sample is ignored.
    #[must_use]
    pub(crate) fn parse(text: &str) -> Self {
        Self {
            samples: text.lines().filter_map(sample).collect(),
            text: text.to_owned(),
        }
    }

    /// The exposition as scraped, kept with a run so a cell can be diagnosed afterwards.
    #[must_use]
    pub(crate) fn text(&self) -> &str {
        &self.text
    }

    /// Sum of the samples called `name` whose labels include every `(key, value)` of `filter`.
    #[must_use]
    pub(crate) fn sum(&self, name: &str, filter: &[(&str, &str)]) -> f64 {
        self.samples
            .iter()
            .filter(|s| s.name == name && matches(s, filter))
            .map(|s| s.value)
            .sum()
    }

    /// The cumulative buckets of histogram `base` (without `_bucket`), summed over every label
    /// but `le`, over the samples matching `filter`.
    #[must_use]
    pub(crate) fn buckets(&self, base: &str, filter: &[(&str, &str)]) -> Buckets {
        let name = format!("{base}_bucket");
        let mut by_le: BTreeMap<u64, (f64, f64)> = BTreeMap::new();
        for s in self
            .samples
            .iter()
            .filter(|s| s.name == name && matches(s, filter))
        {
            let Some(le) = s.labels.get("le").and_then(|v| parse_le(v)) else {
                continue;
            };
            by_le.entry(le.to_bits()).or_insert((le, 0.0)).1 += s.value;
        }
        let mut buckets: Vec<(f64, f64)> = by_le.into_values().collect();
        buckets.sort_by(|a, b| a.0.total_cmp(&b.0));
        Buckets(buckets)
    }
}

fn matches(s: &Sample, filter: &[(&str, &str)]) -> bool {
    filter
        .iter()
        .all(|(k, v)| s.labels.get(*k).is_some_and(|x| x == v))
}

fn parse_le(text: &str) -> Option<f64> {
    if text == "+Inf" {
        Some(f64::INFINITY)
    } else {
        text.parse().ok().filter(|v: &f64| !v.is_nan())
    }
}

fn sample(line: &str) -> Option<Sample> {
    let line = line.trim();
    if line.is_empty() || line.starts_with('#') {
        return None;
    }
    let (name, rest) = line.split_at(line.find(['{', ' ', '\t'])?);
    let (labels, value) = match rest.strip_prefix('{') {
        Some(body) => labels(body)?,
        None => (BTreeMap::new(), rest),
    };
    // The value is the first field after the labels (a timestamp may follow it).
    let value = value.split_whitespace().next()?;
    let value = match value {
        "+Inf" => f64::INFINITY,
        "-Inf" => f64::NEG_INFINITY,
        v => v.parse().ok()?,
    };
    Some(Sample {
        name: name.to_owned(),
        labels,
        value,
    })
}

/// `key="value",key2="value2"}` and what follows the brace.
fn labels(body: &str) -> Option<(BTreeMap<String, String>, &str)> {
    let mut out = BTreeMap::new();
    let mut rest = body;
    loop {
        rest = rest.trim_start_matches([' ', ',']);
        if let Some(after) = rest.strip_prefix('}') {
            return Some((out, after));
        }
        let (key, tail) = rest.split_once("=\"")?;
        let mut value = String::new();
        let mut chars = tail.char_indices();
        let end = loop {
            let (i, c) = chars.next()?;
            match c {
                '"' => break i,
                '\\' => match chars.next()?.1 {
                    'n' => value.push('\n'),
                    other => value.push(other),
                },
                other => value.push(other),
            }
        };
        out.insert(key.trim().to_owned(), value);
        rest = &tail[end + 1..];
    }
}

impl Buckets {
    /// This scrape minus `before`; `None` when any bucket went down, which means the engine
    /// restarted between the two scrapes and the difference means nothing.
    #[must_use]
    pub(crate) fn since(&self, before: &Self) -> Option<Self> {
        let earlier: BTreeMap<u64, f64> =
            before.0.iter().map(|(le, c)| (le.to_bits(), *c)).collect();
        let delta: Vec<(f64, f64)> = self
            .0
            .iter()
            .map(|(le, c)| (*le, c - earlier.get(&le.to_bits()).copied().unwrap_or(0.0)))
            .collect();
        if delta.iter().any(|(_, c)| *c < 0.0) {
            return None;
        }
        Some(Self(delta))
    }

    /// The scrape held no bucket of the series: the engine does not export it.
    #[cfg(test)]
    #[must_use]
    pub(crate) fn is_empty(&self) -> bool {
        self.0.is_empty()
    }

    /// Observations (the `+Inf` bucket, or the largest count).
    #[must_use]
    pub(crate) fn count(&self) -> u64 {
        self.0.last().map_or(0, |(_, c)| *c as u64)
    }

    /// `q` in `[0, 1]`: linear interpolation inside the bucket the rank falls in; a rank in the
    /// `+Inf` bucket gives the highest finite bound. `None` with no observations.
    #[must_use]
    pub(crate) fn quantile(&self, q: f64) -> Option<f64> {
        let total = self.0.last().map(|(_, c)| *c).filter(|c| *c > 0.0)?;
        let rank = q * total;
        let (mut prev_bound, mut prev_count) = (0.0, 0.0);
        for &(bound, count) in &self.0 {
            if count >= rank {
                if bound.is_infinite() {
                    return Some(prev_bound);
                }
                let width = count - prev_count;
                return Some(if width == 0.0 {
                    bound
                } else {
                    prev_bound + (bound - prev_bound) * (rank - prev_count) / width
                });
            }
            (prev_bound, prev_count) = (bound, count);
        }
        None
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    const TEXT: &str = r#"# HELP ot_engine_live_chunk_latency_seconds Chunk latency
# TYPE ot_engine_live_chunk_latency_seconds histogram
ot_engine_live_chunk_latency_seconds_bucket{engine="a",le="0.05"} 10
ot_engine_live_chunk_latency_seconds_bucket{engine="a",le="0.1"} 20
ot_engine_live_chunk_latency_seconds_bucket{engine="a",le="+Inf"} 20
ot_engine_live_chunk_latency_seconds_bucket{engine="b",le="0.05"} 0
ot_engine_live_chunk_latency_seconds_bucket{engine="b",le="0.1"} 20
ot_engine_live_chunk_latency_seconds_bucket{engine="b",le="+Inf"} 20
ot_engine_admission_rejections_total{reason="queue_full"} 3
ot_engine_admission_rejections_total{reason="audio \"budget\""} 4
ot_engine_decode_audio_seconds_total 1234.5
"#;

    #[test]
    fn counters_sum_over_labels_and_filters_narrow_them() {
        let s = Scrape::parse(TEXT);
        assert!((s.sum("ot_engine_admission_rejections_total", &[]) - 7.0).abs() < f64::EPSILON);
        assert!(
            (s.sum(
                "ot_engine_admission_rejections_total",
                &[("reason", "audio \"budget\"")]
            ) - 4.0)
                .abs()
                < f64::EPSILON
        );
        assert!((s.sum("ot_engine_decode_audio_seconds_total", &[]) - 1234.5).abs() < 1e-9);
        assert!(s.sum("nothing", &[]).abs() < f64::EPSILON);
    }

    #[test]
    fn buckets_sum_every_label_but_le_and_the_quantile_interpolates_inside_the_bucket() {
        let b = Scrape::parse(TEXT).buckets("ot_engine_live_chunk_latency_seconds", &[]);
        assert_eq!(b.count(), 40);
        // Rank 0.95 * 40 = 38 falls in (0.05, 0.1]: 0.05 + 0.05 * (38 - 10) / (40 - 10).
        let p95 = b.quantile(0.95).unwrap();
        assert!((p95 - (0.05 + 0.05 * 28.0 / 30.0)).abs() < 1e-9, "{p95}");
        let only_b =
            Scrape::parse(TEXT).buckets("ot_engine_live_chunk_latency_seconds", &[("engine", "b")]);
        assert_eq!(only_b.count(), 20);
        assert!((only_b.quantile(0.5).unwrap() - 0.075).abs() < 1e-9);
    }

    #[test]
    fn a_difference_of_two_scrapes_is_what_the_run_observed() {
        let before =
            Scrape::parse("h_bucket{le=\"1\"} 5\nh_bucket{le=\"+Inf\"} 5\n").buckets("h", &[]);
        let after =
            Scrape::parse("h_bucket{le=\"1\"} 5\nh_bucket{le=\"+Inf\"} 15\n").buckets("h", &[]);
        let delta = after.since(&before).unwrap();
        assert_eq!(delta.count(), 10);
        // Every run observation is above the last finite bound: the highest finite bound.
        assert!((delta.quantile(0.95).unwrap() - 1.0).abs() < f64::EPSILON);
        // A counter that went down: the engine restarted.
        assert!(before.since(&after).is_none());
    }

    #[test]
    fn an_empty_histogram_has_no_quantile() {
        assert!(Buckets::default().quantile(0.95).is_none());
        let zero =
            Scrape::parse("h_bucket{le=\"1\"} 0\nh_bucket{le=\"+Inf\"} 0\n").buckets("h", &[]);
        assert!(zero.quantile(0.95).is_none());
    }
}
