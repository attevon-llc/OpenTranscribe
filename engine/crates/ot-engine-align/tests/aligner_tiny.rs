//! The aligner end to end on the host reference: the seeded tiny `Wav2Vec2ForCTC` of
//! `ot-encoder`'s fixtures (vocabulary `<pad> | a e h l o '`) over the repository's in-house
//! `backend/tests/fixtures/media/sample_short.wav` (10 s, 16 kHz). The model is random, so the
//! times it gives say nothing about speech; what is checked is the contract: every word of an
//! alignable chunk is re-timed inside its chunk, in order, with `start < end`; a chunk that cannot
//! be aligned keeps its words' times; long segments are cut.

use std::path::PathBuf;

use ot_engine_align::{
    AlignDevice, AlignProvenance, AlignReport, AlignSegment, AlignWord, load_aligner,
};

type TestResult = Result<(), Box<dyn std::error::Error>>;

fn root() -> PathBuf {
    PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("../../..")
}

fn pcm() -> Result<Vec<f32>, Box<dyn std::error::Error>> {
    let mut reader =
        hound::WavReader::open(root().join("backend/tests/fixtures/media/sample_short.wav"))?;
    Ok(reader
        .samples::<i16>()
        .map(|s| s.map(|v| f32::from(v) / 32768.0))
        .collect::<Result<_, _>>()?)
}

fn aligner(max_chunk_s: f64) -> Result<ot_engine_align::Aligner, Box<dyn std::error::Error>> {
    let dir = root().join("engine/crates/ot-encoder/tests/fixtures/tiny-wav2vec2/w2v-ctc");
    let provenance = AlignProvenance {
        repository: "ot-encoder-fixtures/w2v-ctc".into(),
        revision: "wav2vec2_refs.py".into(),
        license: "Apache-2.0".into(),
    };
    Ok(load_aligner(
        &dir,
        &provenance,
        AlignDevice::Host,
        max_chunk_s,
    )?)
}

fn word(text: &str, start_s: f64, end_s: f64) -> AlignWord {
    AlignWord {
        text: text.into(),
        start_s,
        end_s,
    }
}

fn check_words(seg: &AlignSegment) {
    let mut prev_end = seg.start_s;
    for w in &seg.words {
        assert!(w.start_s < w.end_s, "{w:?}");
        assert!(
            w.start_s >= prev_end - 1e-9,
            "{w:?} starts before {prev_end}"
        );
        assert!(
            w.end_s <= seg.end_s + 1e-9,
            "{w:?} ends after {}",
            seg.end_s
        );
        prev_end = w.end_s;
    }
}

#[test]
fn words_are_retimed_inside_their_chunks() -> TestResult {
    let pcm = pcm()?;
    let mut segments = vec![
        AlignSegment {
            start_s: 0.5,
            end_s: 3.0,
            words: vec![
                word(" Hello,", 0.5, 1.0),
                word(" hola", 1.0, 2.0),
                word(" 42", 2.0, 3.0),
            ],
        },
        AlignSegment {
            start_s: 3.5,
            end_s: 9.5,
            words: (0..6)
                .map(|i| word(" hole", 3.5 + f64::from(i), 4.4 + f64::from(i)))
                .collect(),
        },
    ];
    let before = segments.clone();
    let report = aligner(2.5)?.align(&pcm, &mut segments)?;
    // the second segment (6 s) is cut into chunks of at most 2.5 s
    assert_eq!(
        report,
        AlignReport {
            chunks: 1 + 3,
            aligned: 4,
            fallbacks: 0
        }
    );
    assert_ne!(segments, before, "nothing was re-timed");
    for seg in &segments {
        check_words(seg);
    }
    Ok(())
}

#[test]
fn a_chunk_that_cannot_hold_its_words_keeps_them() -> TestResult {
    let pcm = pcm()?;
    // The tiny model strides 20 samples a frame: 80 samples are 3 frames, and "hello" alone
    // needs 6 (five targets and a repeat).
    let mut short = vec![AlignSegment {
        start_s: 1.0,
        end_s: 1.005,
        words: vec![word(" hello", 1.0, 1.005)],
    }];
    let before = short.clone();
    let report = aligner(10.0)?.align(&pcm, &mut short)?;
    assert_eq!((report.chunks, report.fallbacks), (1, 1));
    assert_eq!(short, before);
    // shorter than one frame (30 samples for the tiny model)
    let mut tiny = vec![AlignSegment {
        start_s: 2.0,
        end_s: 2.001,
        words: vec![word(" a", 2.0, 2.001)],
    }];
    assert_eq!(aligner(10.0)?.align(&pcm, &mut tiny)?.fallbacks, 1);
    Ok(())
}

#[test]
fn a_chunk_limit_outside_the_encoder_is_refused() {
    assert!(aligner(0.0).is_err());
    assert!(aligner(21.0).is_err());
}
