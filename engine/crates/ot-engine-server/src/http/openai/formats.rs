//! The `response_format`s of `POST /v1/audio/transcriptions`, rendered from a `JobResult`.
//!
//! Shapes follow the OpenAI API reference ("Create transcription") and the openai-python 3.55.1
//! response models generated from it (`Transcription`, `TranscriptionVerbose`,
//! `TranscriptionSegment`, `TranscriptionWord`, `TranscriptionDiarized`,
//! `TranscriptionDiarizedSegment`):
//!
//! - `json`: `{"text"}`;
//! - `verbose_json`: `{"task", "language", "duration", "text", "segments", "words"}`; a segment is
//!   `{"id", "seek", "start", "end", "text"}` plus `speaker` (`SPEAKER_XX`) when the request asked
//!   to diarize; `words` (no leading spaces, as the reference) is present when
//!   `timestamp_granularities[]` has `word`. Whisper's per-segment decode
//!   statistics (`tokens`, `temperature`, `avg_logprob`, `compression_ratio`, `no_speech_prob`)
//!   are not in a `JobResult` and are omitted rather than invented;
//! - `diarized_json`: `{"task", "duration", "text", "segments"}` with segments
//!   `{"type": "transcript.text.segment", "id", "start", "end", "text", "speaker"}`, speakers
//!   lettered `A`, `B`, … in order of first appearance as the reference does, plus the engine's
//!   own turns in the extension field `x_diarization`;
//! - `text`, `srt`, `vtt`: plain text and the two subtitle formats.
//!
//! `language` is the ISO 639-1 code the engine resolved. Times are seconds rounded to three
//! decimals; word times never go backwards.
//!
//! Docs: <https://platform.openai.com/docs/api-reference/audio/createTranscription>,
//! <https://www.w3.org/TR/webvtt1/>.

use std::collections::BTreeMap;
use std::fmt::Write as _;

use ot_engine_assemble::{
    Granularity, Segment as AsmSegment, Turn, Word as AsmWord, assign_speakers,
};
use ot_engine_proto::v1 as pb;
use serde_json::{Value, json};

/// A `response_format`.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Format {
    /// `json`.
    Json,
    /// `text`.
    Text,
    /// `srt`.
    Srt,
    /// `verbose_json`.
    VerboseJson,
    /// `vtt`.
    Vtt,
    /// `diarized_json`.
    DiarizedJson,
}

impl Format {
    /// The format a form value names.
    #[must_use]
    pub fn parse(value: &str) -> Option<Self> {
        Some(match value {
            "json" => Self::Json,
            "text" => Self::Text,
            "srt" => Self::Srt,
            "verbose_json" => Self::VerboseJson,
            "vtt" => Self::Vtt,
            "diarized_json" => Self::DiarizedJson,
            _ => return None,
        })
    }

    /// The response's content type.
    #[must_use]
    pub const fn content_type(self) -> &'static str {
        match self {
            Self::Json | Self::VerboseJson | Self::DiarizedJson => "application/json",
            Self::Text | Self::Srt => "text/plain; charset=utf-8",
            Self::Vtt => "text/vtt; charset=utf-8",
        }
    }
}

/// Seconds rounded to three decimals.
#[must_use]
pub fn ms(seconds: f64) -> f64 {
    (seconds * 1000.0).round() / 1000.0
}

/// A time in Whisper's 10 ms frames.
fn frames(seconds: f64) -> u64 {
    // A rounded, non-negative frame count of a recording far shorter than 2^52 frames.
    #[expect(
        clippy::cast_possible_truncation,
        clippy::cast_sign_loss,
        reason = "a rounded, non-negative frame count"
    )]
    let n = (seconds.max(0.0) * 100.0).round() as u64;
    n
}

/// One output segment.
#[derive(Debug, Clone, PartialEq)]
pub struct Seg {
    /// Its text, as the recogniser wrote it (Whisper's leading space included).
    pub text: String,
    /// Start, seconds.
    pub start: f64,
    /// End, seconds.
    pub end: f64,
    /// `SPEAKER_XX`, when diarized.
    pub speaker: Option<String>,
    /// Its words.
    pub words: Vec<(String, f64, f64)>,
}

/// The segments of `result`, with speakers assigned from its diarization when `diarize` is set
/// (`ot-engine-assemble`'s `assign_speakers`, the Python pipeline's rule, at segment
/// granularity), and word times rounded and made monotonic.
#[must_use]
pub fn segments(result: &pb::JobResult, diarize: bool) -> Vec<Seg> {
    let mut asm: Vec<AsmSegment> = result
        .segments
        .iter()
        .map(|s| {
            AsmSegment::new(
                s.text.clone(),
                s.start_s,
                s.end_s,
                s.words
                    .iter()
                    .map(|w| AsmWord::new(w.word.clone(), w.start_s, w.end_s, w.probability))
                    .collect(),
            )
        })
        .collect();
    if diarize {
        let turns: Vec<Turn> = result
            .diarize_records
            .iter()
            .map(|r| Turn {
                start: r.start_s,
                end: r.end_s,
                speaker: r.speaker.clone(),
            })
            .collect();
        assign_speakers(&mut asm, &turns, Granularity::Segment);
    }
    let mut last = 0.0_f64;
    asm.into_iter()
        .map(|s| Seg {
            words: s
                .words
                .iter()
                .map(|w| {
                    let start = ms(w.start).max(last);
                    let end = ms(w.end).max(start);
                    last = start;
                    // The reference's words carry no leading space; segments keep theirs.
                    (w.text.trim().to_owned(), start, end)
                })
                .collect(),
            text: s.text,
            start: ms(s.start),
            end: ms(s.end),
            speaker: if diarize { s.speaker } else { None },
        })
        .collect()
}

/// The transcript text: the segments' texts joined, trimmed.
#[must_use]
pub fn full_text(segs: &[Seg]) -> String {
    segs.iter()
        .map(|s| s.text.as_str())
        .collect::<String>()
        .trim()
        .to_owned()
}

/// `verbose_json`.
#[must_use]
pub fn verbose_json(result: &pb::JobResult, segs: &[Seg], words: bool) -> Value {
    let segments: Vec<Value> = segs
        .iter()
        .enumerate()
        .map(|(id, s)| {
            let mut v = json!({
                "id": id,
                // Whisper's seek: the segment's start in 10 ms frames.
                "seek": frames(s.start),
                "start": s.start,
                "end": s.end,
                "text": s.text,
            });
            if let (Some(speaker), Some(fields)) = (&s.speaker, v.as_object_mut()) {
                fields.insert("speaker".into(), Value::from(speaker.clone()));
            }
            v
        })
        .collect();
    let mut v = json!({
        "task": "transcribe",
        "language": result.language,
        "duration": ms(result.audio_duration_s),
        "text": full_text(segs),
        "segments": segments,
    });
    if words && let Some(fields) = v.as_object_mut() {
        let list: Vec<Value> = segs
            .iter()
            .flat_map(|s| &s.words)
            .map(|(w, start, end)| json!({"word": w, "start": start, "end": end}))
            .collect();
        fields.insert("words".into(), Value::from(list));
    }
    v
}

/// The reference's letter for the `n`th speaker (`A`…`Z`, then the engine label).
fn letter(n: usize, label: &str) -> String {
    u8::try_from(n)
        .ok()
        .filter(|n| *n < 26)
        .map_or_else(|| label.to_owned(), |n| char::from(b'A' + n).to_string())
}

/// `diarized_json`.
#[must_use]
pub fn diarized_json(result: &pb::JobResult, segs: &[Seg]) -> Value {
    let mut letters: BTreeMap<&str, String> = BTreeMap::new();
    let segments: Vec<Value> = segs
        .iter()
        .enumerate()
        .map(|(i, s)| {
            let label = s.speaker.as_deref().unwrap_or("SPEAKER_00");
            let n = letters.len();
            let speaker = letters
                .entry(label)
                .or_insert_with(|| letter(n, label))
                .clone();
            json!({
                "type": "transcript.text.segment",
                "id": format!("seg_{i}"),
                "start": s.start,
                "end": s.end,
                "text": s.text,
                "speaker": speaker,
            })
        })
        .collect();
    let turns: Vec<Value> = result
        .diarize_records
        .iter()
        .map(|r| json!({"start": ms(r.start_s), "end": ms(r.end_s), "speaker": r.speaker}))
        .collect();
    json!({
        "task": "transcribe",
        "duration": ms(result.audio_duration_s),
        "text": full_text(segs),
        "segments": segments,
        "x_diarization": {"segments": turns},
    })
}

fn clock(seconds: f64, decimal: char) -> String {
    // Whole milliseconds of a non-negative, finite time.
    #[expect(
        clippy::cast_possible_truncation,
        clippy::cast_sign_loss,
        reason = "a rounded, non-negative number of milliseconds"
    )]
    let total = (ms(seconds.max(0.0)) * 1000.0).round() as u64;
    let (h, rest) = (total / 3_600_000, total % 3_600_000);
    let (m, rest) = (rest / 60_000, rest % 60_000);
    format!(
        "{h:02}:{m:02}:{:02}{decimal}{:03}",
        rest / 1000,
        rest % 1000
    )
}

/// SubRip: numbered cues, `HH:MM:SS,mmm --> HH:MM:SS,mmm`.
#[must_use]
pub fn srt(segs: &[Seg]) -> String {
    let mut out = String::new();
    for (i, s) in segs.iter().enumerate() {
        let _ = write!(
            out,
            "{}\n{} --> {}\n{}\n\n",
            i + 1,
            clock(s.start, ','),
            clock(s.end, ','),
            s.text.trim()
        );
    }
    out
}

/// WebVTT: the `WEBVTT` header, then cues `HH:MM:SS.mmm --> HH:MM:SS.mmm`.
#[must_use]
pub fn vtt(segs: &[Seg]) -> String {
    let mut out = String::from("WEBVTT\n\n");
    for s in segs {
        let _ = write!(
            out,
            "{} --> {}\n{}\n\n",
            clock(s.start, '.'),
            clock(s.end, '.'),
            s.text.trim()
        );
    }
    out
}

#[cfg(test)]
mod tests {
    use super::*;

    fn result() -> pb::JobResult {
        let word = |w: &str, s: f64, e: f64| pb::Word {
            word: w.into(),
            start_s: s,
            end_s: e,
            probability: 0.9,
        };
        pb::JobResult {
            language: "en".into(),
            audio_duration_s: 3_725.5,
            segments: vec![pb::Segment {
                text: " hi".into(),
                start_s: 3_661.25,
                end_s: 3_662.0,
                words: vec![word(" hi", 3_661.25, 3_661.6), word(" x", 3_661.1, 3_661.0)],
            }],
            ..Default::default()
        }
    }

    /// The recognition and diarization behind the shared golden fixture.
    fn golden() -> pb::JobResult {
        let word = |w: &str, s: f64, e: f64| pb::Word {
            word: w.into(),
            start_s: s,
            end_s: e,
            probability: 0.9,
        };
        let turn = |s: f64, e: f64, who: &str| pb::DiarizeRecord {
            start_s: s,
            end_s: e,
            speaker: who.into(),
        };
        pb::JobResult {
            language: "en".into(),
            audio_duration_s: 2.0,
            segments: vec![
                pb::Segment {
                    text: " hi there".into(),
                    start_s: 0.0,
                    end_s: 1.0,
                    words: vec![word(" hi", 0.0, 0.4), word(" there", 0.5, 0.9)],
                },
                pb::Segment {
                    text: " you".into(),
                    start_s: 1.0,
                    end_s: 2.0,
                    words: vec![word(" you", 1.2, 1.8)],
                },
            ],
            diarize_records: vec![turn(0.0, 1.05, "SPEAKER_00"), turn(1.05, 2.0, "SPEAKER_01")],
            ..Default::default()
        }
    }

    #[test]
    fn verbose_json_equals_the_golden_fixture() {
        let path = std::path::Path::new(env!("CARGO_MANIFEST_DIR"))
            .join("../../../backend/tests/fixtures/asr/openai_verbose_json_words.json");
        let want = std::fs::read_to_string(path).unwrap();
        let r = golden();
        let got = serde_json::to_string_pretty(&verbose_json(&r, &segments(&r, true), true))
            .unwrap()
            + "\n";
        assert_eq!(got, want);
    }

    #[test]
    fn diarized_json_letters_the_speakers_and_keeps_the_turns() {
        let r = golden();
        let v = diarized_json(&r, &segments(&r, true));
        let speakers: Vec<&str> = v["segments"]
            .as_array()
            .unwrap()
            .iter()
            .map(|s| s["speaker"].as_str().unwrap())
            .collect();
        assert_eq!(speakers, ["A", "B"]);
        assert_eq!(v["segments"][0]["type"], "transcript.text.segment");
        assert_eq!(v["x_diarization"]["segments"][1]["speaker"], "SPEAKER_01");
        assert_eq!(v["text"], "hi there you");
    }

    #[test]
    fn subtitles_use_each_formats_clock() {
        let segs = segments(&result(), false);
        assert_eq!(srt(&segs), "1\n01:01:01,250 --> 01:01:02,000\nhi\n\n");
        assert_eq!(
            vtt(&segs),
            "WEBVTT\n\n01:01:01.250 --> 01:01:02.000\nhi\n\n"
        );
    }

    #[test]
    fn word_times_never_go_backwards() {
        let segs = segments(&result(), false);
        let w = &segs[0].words;
        assert!(w[1].1 >= w[0].1 && w[1].2 >= w[1].1, "{w:?}");
    }

    #[test]
    fn unknown_formats_do_not_parse() {
        assert_eq!(Format::parse("verbose_json"), Some(Format::VerboseJson));
        assert_eq!(Format::parse("xml"), None);
    }
}
