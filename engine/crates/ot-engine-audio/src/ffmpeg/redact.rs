//! `MediaService.Redact`: a copy of a recording with the redacted intervals of one audio track
//! silenced (or toned over), as one recipe in the sandboxed child (#1196 phase 2).
//!
//! * The gain is one `aeval` expression of the sample clock (`n/s`, seconds since the first
//!   sample, the clock the transcript's word times use), so edges are sample-accurate and the
//!   10 ms ramps sit just OUTSIDE each interval: inside it the gain is exactly zero. The
//!   intervals form a balanced `if(lt(..), left, right)` tree, which ffmpeg evaluates lazily, so
//!   a sample costs `O(log n)` in the number of intervals rather than `O(n)`.
//! * A video keeps its first video stream byte for byte (`-c:v copy`): frames are never decoded.
//!   Every other stream (other audio tracks, subtitles, data), the chapters and the container's
//!   metadata are dropped, because the engine did not transcribe them and cannot mask them.
//! * The expression travels as one argument (Linux caps one at 128 KiB). When the intervals do
//!   not fit, the closest ones are merged until they do: the copy then silences MORE, never less.

use std::ffi::OsString;
use std::sync::Arc;

use super::args::{OutputKind, Recipe};
use super::media::encode_to_file;
use super::runner::{Limits, Runner};
use crate::errors::DecodeError;
use crate::source::MediaSource;

/// Largest gain expression, bytes (one argument may be 128 KiB on Linux).
pub const MAX_EXPRESSION_BYTES: usize = 96_000;
/// The tone's peak: -20 dBFS.
const TONE_PEAK: &str = "0.1";
/// The tone's pitch, Hz.
const TONE_HZ: u32 = 1000;

/// How a redacted interval sounds.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum RedactStyle {
    /// Silence.
    Mute,
    /// A 1 kHz tone at -20 dBFS.
    Tone,
}

/// What `MediaService.Redact` writes.
#[derive(Debug, Clone, PartialEq)]
pub struct RedactSpec {
    /// Audio track (`-map 0:a:N`).
    pub audio_stream: u32,
    /// Mute or tone.
    pub style: RedactStyle,
    /// Ramp length at each interval edge, outside the interval, milliseconds.
    pub fade_ms: u32,
    /// Intervals to redact, in seconds; see [`normalize_intervals`].
    pub intervals: Vec<(f64, f64)>,
    /// AAC bitrate, kb/s.
    pub bitrate_kbps: u32,
    /// `-ac 2` (the source has more than two channels).
    pub downmix_to_stereo: bool,
    /// `-ar 48000` (the source is above 48 kHz).
    pub resample_to_48k: bool,
    /// Keep the first video stream (stream copy) in an MP4; otherwise an M4A of the audio alone.
    pub copy_video: bool,
    /// Largest output, bytes (`RLIMIT_FSIZE` of the child).
    pub max_bytes: u64,
}

/// Sorts the intervals, clamps them to `t >= 0`, drops the empty and non-finite ones and merges
/// those closer than two ramps, so the ramps of neighbours never overlap.
#[must_use]
pub fn normalize_intervals(raw: &[(f64, f64)], fade_s: f64) -> Vec<(f64, f64)> {
    let mut sorted: Vec<(f64, f64)> = raw
        .iter()
        .filter(|(s, e)| s.is_finite() && e.is_finite())
        .map(|&(s, e)| (s.max(0.0), e))
        .filter(|(s, e)| e > s)
        .collect();
    sorted.sort_by(|a, b| a.0.total_cmp(&b.0));
    let mut merged: Vec<(f64, f64)> = Vec::with_capacity(sorted.len());
    for (start, end) in sorted {
        match merged.last_mut() {
            Some(last) if start - last.1 < 2.0 * fade_s => last.1 = last.1.max(end),
            _ => merged.push((start, end)),
        }
    }
    merged
}

/// The gain of one interval: 1 away from it, 0 inside it, a linear ramp of `fade_s` before and
/// after.
fn leaf(start: f64, end: f64, fade_s: f64) -> String {
    format!("(clip(({start:.6}-n/s)/{fade_s:.6},0,1)+clip((n/s-{end:.6})/{fade_s:.6},0,1))")
}

/// A balanced `if(lt(..))` tree over sorted, separated intervals.
fn tree(intervals: &[(f64, f64)], fade_s: f64) -> String {
    match intervals {
        [] => "1".into(),
        [(start, end)] => leaf(*start, *end, fade_s),
        _ => {
            let mid = intervals.len() / 2;
            let boundary = (intervals[mid - 1].1 + intervals[mid].0) / 2.0;
            format!(
                "if(lt(n/s,{boundary:.6}),{},{})",
                tree(&intervals[..mid], fade_s),
                tree(&intervals[mid..], fade_s)
            )
        }
    }
}

/// The `aeval` filter for `intervals` (already [`normalize_intervals`]d), merging the closest
/// pair until the expression fits [`MAX_EXPRESSION_BYTES`].
#[must_use]
pub fn gain_filter(intervals: &[(f64, f64)], style: RedactStyle, fade_s: f64) -> String {
    let mut fitted = intervals.to_vec();
    let gain = loop {
        let gain = tree(&fitted, fade_s);
        if gain.len() <= MAX_EXPRESSION_BYTES || fitted.len() < 2 {
            break gain;
        }
        let closest = (1..fitted.len())
            .min_by(|&a, &b| {
                (fitted[a].0 - fitted[a - 1].1).total_cmp(&(fitted[b].0 - fitted[b - 1].1))
            })
            .unwrap_or(1);
        fitted[closest - 1].1 = fitted[closest].1;
        fitted.remove(closest);
    };
    match style {
        RedactStyle::Mute => format!("aeval=exprs='val(ch)*{gain}':c=same"),
        RedactStyle::Tone => format!(
            "aeval=exprs='st(0,{gain});val(ch)*ld(0)+(1-ld(0))*{TONE_PEAK}*sin(2*PI*{TONE_HZ}*n/s)':c=same"
        ),
    }
}

fn strings(items: &[&str]) -> Vec<OsString> {
    items.iter().map(OsString::from).collect()
}

impl Recipe {
    /// The redacting copy of one audio track (see the module docs).
    #[must_use]
    pub fn redact(spec: &RedactSpec) -> Self {
        let fade_s = f64::from(spec.fade_ms) / 1000.0;
        let intervals = normalize_intervals(&spec.intervals, fade_s);
        let mut output_options = Vec::new();
        if spec.copy_video {
            output_options.extend(strings(&["-map", "0:v:0"]));
        }
        output_options.extend(strings(&["-map"]));
        output_options.push(format!("0:a:{}", spec.audio_stream).into());
        output_options.extend(strings(&[
            "-sn",
            "-dn",
            "-map_metadata",
            "-1",
            "-map_chapters",
            "-1",
        ]));
        output_options.extend(strings(if spec.copy_video {
            &["-c:v", "copy"]
        } else {
            &["-vn"]
        }));
        output_options.extend(strings(&["-af"]));
        output_options.push(gain_filter(&intervals, spec.style, fade_s).into());
        output_options.extend(strings(&["-c:a", "aac", "-aac_coder", "fast", "-b:a"]));
        output_options.push(format!("{}k", spec.bitrate_kbps).into());
        if spec.downmix_to_stereo {
            output_options.extend(strings(&["-ac", "2"]));
        }
        if spec.resample_to_48k {
            output_options.extend(strings(&["-ar", "48000"]));
        }
        output_options.extend(strings(&[
            "-movflags",
            "+faststart",
            "-f",
            if spec.copy_video { "mp4" } else { "ipod" },
        ]));
        Self {
            input_options: Vec::new(),
            output_options,
            output: OutputKind::File {
                max_bytes: spec.max_bytes,
            },
            gpu: false,
        }
    }
}

/// Writes the redacted copy to a file under the runner's output directory; the caller uploads
/// it, and dropping the path removes it.
///
/// # Errors
/// [`DecodeError`] classified from the child's log; `ZeroDuration` when nothing was written.
pub async fn redact(
    runner: &Runner,
    source: Arc<dyn MediaSource>,
    spec: &RedactSpec,
    limits: Limits,
) -> Result<tempfile::TempPath, DecodeError> {
    encode_to_file(
        runner,
        source,
        Recipe::redact(spec),
        spec.audio_stream,
        limits,
    )
    .await
}

#[cfg(test)]
mod tests {
    use super::*;

    const FADE: f64 = 0.01;

    fn line(spec: &RedactSpec) -> Vec<String> {
        Recipe::redact(spec)
            .command_line(None, Some(std::path::Path::new("out")))
            .iter()
            .map(|s| s.to_string_lossy().into_owned())
            .collect()
    }

    fn spec(intervals: Vec<(f64, f64)>, copy_video: bool) -> RedactSpec {
        RedactSpec {
            audio_stream: 1,
            style: RedactStyle::Mute,
            fade_ms: 10,
            intervals,
            bitrate_kbps: 128,
            downmix_to_stereo: false,
            resample_to_48k: false,
            copy_video,
            max_bytes: 1 << 20,
        }
    }

    #[test]
    fn intervals_are_sorted_clamped_and_merged_inside_two_ramps() {
        let raw = [
            (5.0, 6.0),
            (-1.0, 0.5),
            (f64::NAN, 2.0),
            (3.0, 3.0),
            (6.01, 7.0),
            (9.0, 8.0),
        ];
        assert_eq!(
            normalize_intervals(&raw, FADE),
            vec![(0.0, 0.5), (5.0, 7.0)]
        );
    }

    #[test]
    fn a_single_interval_is_zero_inside_and_ramps_outside() {
        let f = gain_filter(&[(3.0, 4.0)], RedactStyle::Mute, FADE);
        assert_eq!(
            f,
            "aeval=exprs='val(ch)*(clip((3.000000-n/s)/0.010000,0,1)+clip((n/s-4.000000)/0.010000,0,1))':c=same"
        );
    }

    #[test]
    fn many_intervals_form_a_balanced_tree() {
        let intervals: Vec<(f64, f64)> = (0..64)
            .map(|i| (f64::from(i) * 10.0, f64::from(i) * 10.0 + 1.0))
            .collect();
        let f = gain_filter(&intervals, RedactStyle::Mute, FADE);
        let depth = f
            .as_bytes()
            .windows(8)
            .filter(|w| *w == b"if(lt(n/")
            .count();
        assert_eq!(depth, 63, "n - 1 branches");
        assert!(f.matches("clip(").count() == 128, "one leaf per interval");
    }

    #[test]
    fn tone_mixes_a_sine_in_where_the_gain_is_below_one() {
        let f = gain_filter(&[(3.0, 4.0)], RedactStyle::Tone, FADE);
        assert!(f.contains("st(0,"), "{f}");
        assert!(f.contains("(1-ld(0))*0.1*sin(2*PI*1000*n/s)"), "{f}");
    }

    #[test]
    fn an_expression_over_the_cap_merges_the_closest_intervals_never_drops_one() {
        let intervals: Vec<(f64, f64)> = (0..2000)
            .map(|i| (f64::from(i) * 10.0, f64::from(i) * 10.0 + 1.0))
            .collect();
        let f = gain_filter(&intervals, RedactStyle::Mute, FADE);
        assert!(f.len() <= MAX_EXPRESSION_BYTES + 200, "{}", f.len());
        // Every original interval is still inside a silenced one: the first and the last
        // boundaries are untouched.
        assert!(f.contains("(clip((0.000000-n/s)"), "{f}");
        assert!(f.contains("n/s-19991.000000"), "{f}");
    }

    #[test]
    fn a_video_copies_its_first_stream_and_drops_everything_else() {
        let l = line(&spec(vec![(3.0, 4.0)], true));
        assert!(l.windows(2).any(|w| w == ["-map", "0:v:0"]));
        assert!(l.windows(2).any(|w| w == ["-map", "0:a:1"]));
        assert!(l.windows(2).any(|w| w == ["-c:v", "copy"]));
        assert!(l.contains(&"-sn".to_owned()) && l.contains(&"-dn".to_owned()));
        assert!(l.windows(2).any(|w| w == ["-map_metadata", "-1"]));
        assert!(l.windows(2).any(|w| w == ["-map_chapters", "-1"]));
        assert!(l.windows(2).any(|w| w == ["-f", "mp4"]));
        assert_eq!(l.iter().filter(|a| *a == "-map").count(), 2);
    }

    #[test]
    fn an_audio_only_copy_has_no_video_and_is_an_m4a() {
        let l = line(&spec(vec![(3.0, 4.0)], false));
        assert!(l.contains(&"-vn".to_owned()));
        assert!(!l.contains(&"0:v:0".to_owned()));
        assert!(l.windows(2).any(|w| w == ["-f", "ipod"]));
    }
}
