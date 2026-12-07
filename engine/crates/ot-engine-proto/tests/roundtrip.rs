//! Contract v1 encodes and decodes losslessly, its feature list is well formed, and decoding
//! untrusted bytes never panics.

use std::collections::{HashMap, HashSet};

use ot_engine_proto::v1::{
    AsrFamily, AsrOptions, Centroid, DiarizationOptions, DiarizeRecord, JobEvent, JobResult,
    Priority, Provenance, S3Object, Segment, Source, StageTimings, SubmitRequest, TimeSpan,
    Transfer, WaveformResolution, Word, job_event, source,
};
use ot_engine_proto::{CONTRACT_VERSION, FEATURES};
use proptest::prelude::*;
use prost::Message;

fn populated_request() -> SubmitRequest {
    SubmitRequest {
        job_id: "5b0e6f9e-2d7c-4b8a-9a43-1f0c2d3e4f50".into(),
        file_ref: "0f8fad5b-d9cb-469f-a165-70867728950e".into(),
        source: Some(Source {
            location: Some(source::Location::S3(S3Object {
                bucket: "media".into(),
                key: "user/abc/file.mp4".into(),
                version_id: Some("v3".into()),
            })),
        }),
        audio_stream_index: Some(1),
        declared_duration_s: Some(3758.25),
        asr: Some(AsrOptions {
            family: AsrFamily::External.into(),
            ..AsrOptions::default()
        }),
        diarization: Some(DiarizationOptions {
            enabled: true,
            return_centroids: true,
            max_speakers: Some(4),
            ..DiarizationOptions::default()
        }),
        priority: Priority::Interactive.into(),
        fairness_key: vec![7; 16],
        deadline_s: 7200,
        required_features: vec!["jobs.diarize".into()],
        return_waveform: true,
        ..SubmitRequest::default()
    }
}

fn populated_result() -> JobResult {
    JobResult {
        language: "en".into(),
        segments: vec![Segment {
            text: " Hello there.".into(),
            start_s: 0.03096875,
            end_s: 1.5,
            words: vec![Word {
                word: " Hello".into(),
                start_s: 0.03096875,
                end_s: 0.4,
                probability: 0.987_654_321_012_345_6,
            }],
        }],
        diarize_records: vec![DiarizeRecord {
            start_s: 0.0,
            end_s: 3.017_843_750_000_000_4,
            speaker: "SPEAKER_00".into(),
        }],
        centroids: vec![Centroid {
            label: "SPEAKER_02".into(),
            vector: (0..256).map(|i| i as f32 / 256.0).collect(),
            chunk_count: 12,
            speech_seconds: 41.5,
        }],
        centroids_normalised: true,
        provenance: Some(Provenance {
            diarization_provider: "ot-engine/speakrs".into(),
            ..Provenance::default()
        }),
        stage_timings: Some(StageTimings {
            seconds: HashMap::from([("diarization".into(), 12.5)]),
            transfer: Some(Transfer {
                h2d_bytes: 1 << 33,
                ..Transfer::default()
            }),
            decode: None,
        }),
        waveform: HashMap::from([(
            "small".into(),
            WaveformResolution {
                data: vec![0, 128, 255],
                samples: 3,
                duration: 600.0,
                sample_rate: 16_000,
            },
        )]),
        audio_duration_s: 600.0,
        ..JobResult::default()
    }
}

#[test]
fn job_request_round_trips() -> Result<(), prost::DecodeError> {
    let request = populated_request();
    let decoded = SubmitRequest::decode(request.encode_to_vec().as_slice())?;
    assert_eq!(decoded, request);
    Ok(())
}

#[test]
fn job_result_round_trips_inside_an_event() -> Result<(), prost::DecodeError> {
    let event = JobEvent {
        kind: Some(job_event::Kind::Result(Box::new(populated_result()))),
    };
    let decoded = JobEvent::decode(event.encode_to_vec().as_slice())?;
    assert_eq!(decoded, event);
    Ok(())
}

#[test]
fn overlap_regions_keep_their_order() -> Result<(), prost::DecodeError> {
    let regions: Vec<TimeSpan> = (0..5)
        .map(|i| TimeSpan {
            start_s: f64::from(i),
            end_s: f64::from(i) + 0.5,
        })
        .collect();
    let result = JobResult {
        overlap: Some(ot_engine_proto::v1::Overlap {
            count: 5,
            duration_s: 2.5,
            regions: regions.clone(),
        }),
        ..JobResult::default()
    };
    let decoded = JobResult::decode(result.encode_to_vec().as_slice())?;
    assert_eq!(decoded.overlap.map(|o| o.regions), Some(regions));
    Ok(())
}

#[test]
fn features_are_unique() {
    let unique: HashSet<_> = FEATURES.iter().collect();
    assert_eq!(unique.len(), FEATURES.len(), "duplicate in {FEATURES:?}");
}

fn is_feature_name(name: &str) -> bool {
    // ^[a-z]+(\.[a-z0-9_]+)+$ without a regex dependency (digits: `playback.v1`).
    let mut parts = name.split('.');
    let head_ok = parts
        .next()
        .is_some_and(|p| !p.is_empty() && p.bytes().all(|b| b.is_ascii_lowercase()));
    let rest: Vec<_> = parts.collect();
    head_ok
        && !rest.is_empty()
        && rest.iter().all(|p| {
            !p.is_empty()
                && p.bytes()
                    .all(|b| b.is_ascii_lowercase() || b.is_ascii_digit() || b == b'_')
        })
}

#[test]
fn feature_name_pattern_accepts_and_refuses() {
    assert!(is_feature_name("jobs.diarize"));
    assert!(is_feature_name("result.chunked"));
    assert!(is_feature_name("jobs.external_transcript"));
    assert!(is_feature_name("playback.v1"));
    for bad in [
        "embed",
        "Jobs.diarize",
        "jobs.",
        ".jobs",
        "jobs..x",
        "jobs.dia-rize",
        "1jobs.x",
    ] {
        assert!(!is_feature_name(bad), "{bad} accepted");
    }
}

#[test]
fn every_feature_matches_the_name_pattern() {
    for name in FEATURES {
        assert!(is_feature_name(name), "{name} is not a feature name");
    }
}

#[test]
fn the_playback_feature_is_advertised() {
    assert!(FEATURES.contains(&"playback.v1"));
}

#[test]
fn contract_major_is_one() {
    assert_eq!(CONTRACT_VERSION.0, 1);
}

proptest! {
    #[test]
    fn decoding_arbitrary_bytes_never_panics(bytes in proptest::collection::vec(any::<u8>(), 0..4096)) {
        let _ = SubmitRequest::decode(bytes.as_slice());
        let _ = JobEvent::decode(bytes.as_slice());
        let _ = JobResult::decode(bytes.as_slice());
    }
}
