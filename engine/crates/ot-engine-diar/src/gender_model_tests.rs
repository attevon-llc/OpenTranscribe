//! `Wav2vec2Gender` on `ot-encoder`'s seeded tiny wav2vec2 classifier
//! (`ot-encoder/tests/fixtures/tiny-wav2vec2/w2v-cls`, labels `female`, `male`) and its
//! `transformers` oracle, on the host reference. The GPU path and the pinned model are judged by
//! `ot-encoder/tests/device_wav2vec2.rs` and the `gender_b3` example.

use std::path::{Path, PathBuf};

use ot_encoder::Output;
use ot_encoder::audio::AudioBatch;
use ot_encoder::export::{ExportOptions, export_encoder};
use ot_encoder::head::Head;
use ot_encoder::manifest::{Manifest, WeightDtype};
use ot_encoder::reference::wav2vec2::HostWav2vec2;
use ot_encoder::weights::{TensorSource, WeightsError};

use super::*;

type TestResult<T = ()> = Result<T, Box<dyn std::error::Error>>;

/// The CPU device on a pool of two threads.
fn cpu() -> TestResult<GenderDevice> {
    Ok(GenderDevice::Cpu {
        compute: Arc::new(Compute::new(2)?),
    })
}

fn crate_dir() -> PathBuf {
    PathBuf::from(env!("CARGO_MANIFEST_DIR"))
}

fn tiny_dir() -> PathBuf {
    crate_dir().join("../ot-encoder/tests/fixtures/tiny-wav2vec2/w2v-cls")
}

fn provenance() -> GenderProvenance {
    GenderProvenance {
        repository: "tiny/w2v-cls".into(),
        revision: "0".repeat(40),
        license: "Apache-2.0".into(),
    }
}

/// The oracle's clips: slices of the repository's in-house `sample_short.wav`.
fn oracle_clips() -> TestResult<Vec<Vec<f32>>> {
    #[derive(serde::Deserialize)]
    struct Clip {
        start: u32,
        samples: usize,
    }
    #[derive(serde::Deserialize)]
    struct Inputs {
        wav: String,
        clips: Vec<Clip>,
    }
    let inputs: Inputs = serde_json::from_str(&std::fs::read_to_string(
        tiny_dir().join("oracle/inputs.json"),
    )?)?;
    let wav = crate_dir().join("../../..").join(&inputs.wav);
    inputs
        .clips
        .iter()
        .map(|c| {
            let mut reader = hound::WavReader::open(&wav)?;
            reader.seek(c.start)?;
            let clip = reader
                .samples::<i16>()
                .take(c.samples)
                .map(|s| s.map(|v| f32::from(v) / 32768.0))
                .collect::<Result<Vec<f32>, _>>()?;
            if clip.len() == c.samples {
                Ok(clip)
            } else {
                Err(format!("{}: short read at {}", wav.display(), c.start).into())
            }
        })
        .collect()
}

/// `transformers`' softmax of clip `i`, `[female, male]`.
fn oracle_scores(i: usize) -> TestResult<Vec<f32>> {
    let bytes = std::fs::read(tiny_dir().join("oracle/activations.safetensors"))?;
    let st = safetensors::SafeTensors::deserialize(&bytes)?;
    let view = st.tensor(&format!("c{i}.scores"))?;
    if view.dtype() != safetensors::Dtype::F32 {
        return Err(format!("c{i}.scores is {:?}", view.dtype()).into());
    }
    Ok(view
        .data()
        .chunks_exact(4)
        .map(|b| f32::from_le_bytes([b[0], b[1], b[2], b[3]]))
        .collect())
}

fn tiny_export() -> TestResult<ot_encoder::export::Exported> {
    let p = provenance();
    let options = ExportOptions {
        dtype: WeightDtype::F32,
        repository: Some(p.repository),
        revision: Some(p.revision),
        license: p.license,
    };
    Ok(export_encoder(&tiny_dir(), &options)?)
}

/// The tiny model with its two labels listed the other way round, as a checkpoint whose
/// `id2label` is `{0: male, 1: female}` would be: same weights, columns swapped.
struct Swapped {
    inner: HostWav2vec2,
    manifest: Manifest,
}

impl Swapped {
    fn new(src: &dyn TensorSource) -> TestResult<Self> {
        let mut manifest = src.manifest().clone();
        let Head::MeanClassify { labels, .. } = &mut manifest.head else {
            return Err("not a classifier".into());
        };
        labels.reverse();
        Ok(Self {
            inner: HostWav2vec2::new(src)?,
            manifest,
        })
    }
}

impl AudioBackend for Swapped {
    fn manifest(&self) -> &Manifest {
        &self.manifest
    }

    fn run(&self, batch: &AudioBatch) -> Result<Output, EncoderError> {
        let Output::Scores {
            mut logits,
            mut scores,
            ..
        } = self.inner.run(batch)?
        else {
            return Err(EncoderError::Shape("not a classifier".into()));
        };
        logits.chunks_exact_mut(2).for_each(<[f32]>::reverse);
        scores.chunks_exact_mut(2).for_each(<[f32]>::reverse);
        let Head::MeanClassify { labels, .. } = &self.manifest.head else {
            return Err(EncoderError::Shape("not a classifier".into()));
        };
        Ok(Output::Scores {
            labels: labels.clone(),
            logits,
            scores,
        })
    }
}

/// A source whose manifest says `do_normalize = false`, the weights unchanged.
struct NoNormalize<'a> {
    inner: &'a dyn TensorSource,
    manifest: Manifest,
}

impl TensorSource for NoNormalize<'_> {
    fn manifest(&self) -> &Manifest {
        &self.manifest
    }

    fn tensor_f32(&self, name: &str) -> Result<Vec<f32>, WeightsError> {
        self.inner.tensor_f32(name)
    }
}

/// A backend that fails every pass with `error`.
struct Failing {
    manifest: Manifest,
    error: fn() -> EncoderError,
}

impl AudioBackend for Failing {
    fn manifest(&self) -> &Manifest {
        &self.manifest
    }

    fn run(&self, _batch: &AudioBatch) -> Result<Output, EncoderError> {
        Err((self.error)())
    }
}

fn close(got: Probabilities, want: &[f32], bound: f32) -> bool {
    got.iter().zip(want).all(|(g, w)| (g - w).abs() <= bound) && want.len() == 2
}

#[test]
fn the_loaded_set_answers_as_transformers_does() -> TestResult {
    let model = Wav2vec2Gender::load(&tiny_dir(), &provenance(), cpu()?)?;
    for (i, clip) in oracle_clips()?.iter().enumerate() {
        let got = model.classify(clip)?;
        let want = oracle_scores(i)?;
        assert!(close(got, &want, 1e-5), "clip {i}: {got:?} vs {want:?}");
    }
    Ok(())
}

#[test]
fn labels_are_read_by_name_not_by_column() -> TestResult {
    let exported = tiny_export()?;
    let plain = Wav2vec2Gender::new(Box::new(HostWav2vec2::new(&exported)?))?;
    let swapped = Wav2vec2Gender::new(Box::new(Swapped::new(&exported)?))?;
    for clip in oracle_clips()? {
        let (a, b) = (plain.classify(&clip)?, swapped.classify(&clip)?);
        assert!(
            a[0] != a[1],
            "a tie cannot show the order: pick another clip"
        );
        assert_eq!(a, b, "[female, male] whatever the head's column order");
    }
    Ok(())
}

#[test]
fn gain_and_offset_do_not_change_the_answer_because_the_clip_is_normalised() -> TestResult {
    let exported = tiny_export()?;
    let clip = oracle_clips()?.swap_remove(0);
    let moved: Vec<f32> = clip.iter().map(|v| 0.25 * v + 0.05).collect();

    let model = Wav2vec2Gender::new(Box::new(HostWav2vec2::new(&exported)?))?;
    let (a, b) = (model.classify(&clip)?, model.classify(&moved)?);
    assert!(close(a, &b, 1e-5), "{a:?} vs {b:?}");

    // The control: the same model without `do_normalize` does see the change, so the
    // assertion above is not vacuous.
    let mut manifest = exported.manifest().clone();
    manifest.audio.as_mut().ok_or("no audio dims")?.normalize = false;
    let raw = NoNormalize {
        inner: &exported,
        manifest,
    };
    let unnormalised = Wav2vec2Gender::new(Box::new(HostWav2vec2::new(&raw)?))?;
    let (c, d) = (
        unnormalised.classify(&clip)?,
        unnormalised.classify(&moved)?,
    );
    assert!(!close(c, &d, 1e-3), "{c:?} vs {d:?}");
    Ok(())
}

#[test]
fn a_clip_the_model_refuses_is_skipped_and_a_device_failure_aborts() -> TestResult {
    let manifest = tiny_export()?.manifest().clone();
    let model = Wav2vec2Gender::new(Box::new(Failing {
        manifest: manifest.clone(),
        error: || EncoderError::Shape("too short".into()),
    }))?;
    assert!(matches!(
        model.classify(&[0.0; 4]),
        Err(GenderError::Inference(_))
    ));
    let model = Wav2vec2Gender::new(Box::new(Failing {
        manifest,
        error: || EncoderError::Device("illegal address".into()),
    }))?;
    assert!(matches!(
        model.classify(&[0.0; 4]),
        Err(GenderError::DeviceFault(_))
    ));
    Ok(())
}

#[test]
fn a_head_without_both_labels_is_refused() -> TestResult {
    let mut manifest = tiny_export()?.manifest().clone();
    if let Head::MeanClassify { labels, .. } = &mut manifest.head {
        labels[1] = "unknown".into();
    }
    let refused = Wav2vec2Gender::new(Box::new(Failing {
        manifest,
        error: || EncoderError::Shape(String::new()),
    }));
    assert!(matches!(refused, Err(GenderError::Config(_))));
    Ok(())
}

#[test]
fn a_cap_longer_than_the_model_takes_is_refused() -> TestResult {
    let dir: &Path = &tiny_dir();
    assert!(matches!(
        load_speaker_gender(dir, &provenance(), cpu()?, 30.0),
        Err(GenderError::Config(_))
    ));
    assert!(load_speaker_gender(dir, &provenance(), cpu()?, 20.0).is_ok());
    Ok(())
}

#[test]
fn the_lease_is_known_from_the_json_files_and_holds_the_libraries_memory() -> TestResult {
    let bytes = leased_bytes(&tiny_dir(), &provenance())?;
    assert!(
        bytes > wav2vec2::LIBRARY_BYTES,
        "the shapes and the libraries' memory: {bytes}"
    );
    assert!(matches!(
        leased_bytes(&tiny_dir().join("no-such-set"), &provenance()),
        Err(GenderError::Config(_))
    ));
    Ok(())
}
