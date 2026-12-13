//! The aligner end to end on the host reference: the seeded tiny `Wav2Vec2ForCTC` of
//! `ot-encoder`'s fixtures (vocabulary `<pad> | a e h l o '`) over the repository's in-house
//! `backend/tests/fixtures/media/sample_short.wav` (10 s, 16 kHz). The model is random, so the
//! times it gives say nothing about speech; what is checked is the contract: every word of an
//! alignable chunk is re-timed inside its chunk, in order, with `start < end`; a chunk that cannot
//! be aligned keeps its words' times; long segments are cut.

use std::path::PathBuf;
use std::sync::{Arc, Mutex, PoisonError};

use ot_encoder::audio::AudioBatch;
use ot_encoder::export::{ExportOptions, export_encoder};
use ot_encoder::manifest::{Manifest, WeightDtype};
use ot_encoder::reference::wav2vec2::HostWav2vec2;
use ot_encoder::{AudioBackend, EncoderError, Output};
use ot_engine_align::{
    AlignDevice, AlignError, AlignProvenance, AlignReport, AlignSegment, AlignWord, Aligner,
    device_bytes, load_aligner,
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

fn tiny_dir() -> PathBuf {
    root().join("engine/crates/ot-encoder/tests/fixtures/tiny-wav2vec2/w2v-ctc")
}

fn provenance() -> AlignProvenance {
    AlignProvenance {
        repository: "ot-encoder-fixtures/w2v-ctc".into(),
        revision: "wav2vec2_refs.py".into(),
        license: "Apache-2.0".into(),
    }
}

fn aligner(max_chunk_s: f64) -> Result<Aligner, Box<dyn std::error::Error>> {
    Ok(load_aligner(
        &tiny_dir(),
        &provenance(),
        AlignDevice::Host,
        max_chunk_s,
    )?)
}

/// ALIGN-VRAM: the engine's VRAM registry leases the model before it loads it, so its size comes
/// from the set's JSON files; a load the device refuses for memory is told apart from a fault.
#[test]
fn the_lease_is_known_before_the_load_and_an_oom_is_told_apart() -> TestResult {
    let bytes = device_bytes(&tiny_dir(), &provenance())?;
    assert!(
        bytes > ot_encoder::families::wav2vec2::LIBRARY_BYTES,
        "the lease holds the shapes and the libraries' memory: {bytes}"
    );
    assert!(matches!(
        device_bytes(&root().join("no-such-set"), &provenance()),
        Err(AlignError::Model(_))
    ));
    assert!(
        AlignError::Device("DriverError(CUDA_ERROR_OUT_OF_MEMORY, \"out of memory\")".into())
            .is_out_of_memory()
    );
    assert!(!AlignError::Device("launch failed".into()).is_out_of_memory());
    assert!(!AlignError::Model("out of memory".into()).is_out_of_memory());
    Ok(())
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

/// Counts the clips of every call the aligner makes, around the host model.
struct Counting {
    inner: HostWav2vec2,
    calls: Arc<Mutex<Vec<usize>>>,
}

impl AudioBackend for Counting {
    fn manifest(&self) -> &Manifest {
        self.inner.manifest()
    }

    fn run(&self, batch: &AudioBatch) -> Result<Output, EncoderError> {
        self.calls
            .lock()
            .unwrap_or_else(PoisonError::into_inner)
            .push(batch.rows());
        self.inner.run(batch)
    }
}

#[test]
fn the_chunks_go_to_the_model_together_and_are_retimed_as_alone() -> TestResult {
    let pcm = pcm()?;
    let segments = || {
        vec![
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
        ]
    };
    let exported = export_encoder(
        &tiny_dir(),
        &ExportOptions {
            dtype: WeightDtype::F32,
            repository: Some(provenance().repository),
            revision: Some(provenance().revision),
            license: provenance().license,
        },
    )?;
    let calls = Arc::new(Mutex::new(Vec::new()));
    let counting = Counting {
        inner: HostWav2vec2::new(&exported)?,
        calls: Arc::clone(&calls),
    };
    let mut together = segments();
    let report = Aligner::new(Box::new(counting), 2.5)?.align(&pcm, &mut together)?;
    // four chunks in one call
    assert_eq!(*calls.lock().unwrap(), vec![4]);
    assert_eq!((report.chunks, report.aligned), (4, 4));
    // each chunk of the same segments, aligned by itself, gets the same times
    let mut alone = segments();
    for seg in &mut alone {
        let mut one = vec![seg.clone()];
        aligner(2.5)?.align(&pcm, &mut one)?;
        *seg = one.remove(0);
    }
    let mut whole = segments();
    aligner(2.5)?.align(&pcm, &mut whole)?;
    assert_eq!(together, alone);
    assert_eq!(together, whole);
    Ok(())
}
