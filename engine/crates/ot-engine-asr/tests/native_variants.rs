//! Word timestamps from every architecture of the Whisper family, end to end on the FP32 host
//! reference lane: the synthetic Whisper of the fixtures as it is (multilingual, 80 mel bins, two
//! decoder layers with its own alignment heads), as an English-only build (`.en`: no languages,
//! the prompt is `<|startoftranscript|>` alone), with a 128-bin log-mel (large-v3 and its
//! distillations) and as a distilled decoder (one layer, no alignment heads listed, so the export
//! times words on the decoder's second half), and in CrisperWhisper's layout (128 bins, heads of
//! its own, no `tokenizer.json` and every space its own token, so a pause is timed and dropped).
//! Each must return words with times inside their window, the shape the app aligns speakers with.

#![cfg(feature = "native")]

use std::path::Path;
use std::sync::Arc;

use ot_engine_asr::WordNormaliser;
use ot_engine_asr::testing::job_ctx;
use ot_engine_asr::whisper::WordSpacing;
use ot_engine_asr::whisper::native::segments::{DecodedWindow, FileTimeline};
use ot_engine_asr::whisper::native::{
    Budget, LaneSizes, NativeConfig, NativeDevice, NativeResidence, NativeWhisper, TOKENIZER_FILE,
    WhisperText,
};
use ot_engine_asr::{
    AsrBackend, AsrOptions, Descriptors, LanguageIdentifier, PcmSource, Submission, window_channel,
};
use ot_whisper::align::AlignMatrix;
use ot_whisper::export::{ExportOptions, export_whisper};
use ot_whisper::manifest::{Manifest, WeightDtype};
use ot_whisper::st::MappedSafetensors;
use safetensors::{Dtype, View};
use serde_json::Value;
use tokio_util::sync::CancellationToken;

#[expect(dead_code, reason = "helpers of the other native tests")]
mod native_support;

use native_support::{Res, audio, batcher, collect, windows};

fn synth() -> std::path::PathBuf {
    Path::new(env!("CARGO_MANIFEST_DIR")).join("../ot-whisper/tests/fixtures/synth/model")
}

/// One stored tensor of a rewritten checkpoint.
struct Owned {
    shape: Vec<usize>,
    bytes: Vec<u8>,
}

impl View for &Owned {
    fn dtype(&self) -> Dtype {
        Dtype::F32
    }

    fn shape(&self) -> &[usize] {
        &self.shape
    }

    fn data(&self) -> std::borrow::Cow<'_, [u8]> {
        std::borrow::Cow::Borrowed(&self.bytes)
    }

    fn data_len(&self) -> usize {
        self.bytes.len()
    }
}

/// A copy of the fixture checkpoint: `config` and `generation` edit its two JSON files, `tensor`
/// rewrites (or, returning `None`, drops) each weight.
fn variant(
    config: impl FnOnce(&mut Value),
    generation: impl FnOnce(&mut Value),
    tensor: impl Fn(&str, Vec<usize>, Vec<f32>) -> Option<(Vec<usize>, Vec<f32>)>,
) -> Res<tempfile::TempDir> {
    let dir = tempfile::tempdir()?;
    std::fs::copy(
        synth().join(TOKENIZER_FILE),
        dir.path().join(TOKENIZER_FILE),
    )?;
    for (name, edit) in [
        (
            "config.json",
            Box::new(config) as Box<dyn FnOnce(&mut Value)>,
        ),
        ("generation_config.json", Box::new(generation)),
    ] {
        let mut json: Value = serde_json::from_slice(&std::fs::read(synth().join(name))?)?;
        edit(&mut json);
        std::fs::write(dir.path().join(name), serde_json::to_vec_pretty(&json)?)?;
    }
    let source = MappedSafetensors::open(&synth().join("model.safetensors"))?;
    let mut owned = Vec::new();
    for name in source.tensors()?.names() {
        let (shape, values) = source.f32(name)?;
        if let Some((shape, values)) = tensor(name, shape, values) {
            let bytes = values.iter().flat_map(|v| v.to_le_bytes()).collect();
            owned.push((name.to_owned(), Owned { shape, bytes }));
        }
    }
    let views: Vec<(String, &Owned)> = owned.iter().map(|(n, t)| (n.clone(), t)).collect();
    safetensors::serialize_to_file(views, None, &dir.path().join("model.safetensors"))?;
    Ok(dir)
}

fn keep(_: &str, shape: Vec<usize>, values: Vec<f32>) -> Option<(Vec<usize>, Vec<f32>)> {
    Some((shape, values))
}

/// conv1 widened to 128 input channels: the fixture's 80, then a fixed pattern.
fn wide_conv1(name: &str, shape: Vec<usize>, values: Vec<f32>) -> Option<(Vec<usize>, Vec<f32>)> {
    if !name.ends_with("encoder.conv1.weight") {
        return Some((shape, values));
    }
    let (out, inp, k) = (shape[0], shape[1], shape[2]);
    let mut wide = vec![0.0_f32; out * 128 * k];
    for o in 0..out {
        for c in 0..128 {
            for t in 0..k {
                wide[(o * 128 + c) * k + t] = if c < inp {
                    values[(o * inp + c) * k + t]
                } else {
                    let i = u16::try_from((o * 131 + c * 7 + t) % 97).unwrap_or(0);
                    (f32::from(i) - 48.0) / 480.0
                };
            }
        }
    }
    Some((vec![out, 128, k], wide))
}

/// The second decoder layer dropped: a distilled decoder of one layer.
fn one_layer(name: &str, shape: Vec<usize>, values: Vec<f32>) -> Option<(Vec<usize>, Vec<f32>)> {
    (!name.contains("decoder.layers.1.")).then_some((shape, values))
}

/// Exports `src` for the runtime and starts it on the host lane as the model `engine_id`.
fn start(src: &Path, engine_id: &str) -> Res<(tempfile::TempDir, NativeWhisper, Manifest)> {
    let dir = tempfile::tempdir()?;
    let options = ExportOptions {
        dtype: WeightDtype::F32,
        repository: Some("opentranscribe/synthetic-whisper".into()),
        revision: Some("fixture".into()),
        license: "NOASSERTION".into(),
    };
    let manifest = export_whisper(src, dir.path(), &options)?;
    let config = NativeConfig {
        dir: dir.path().to_path_buf(),
        device: NativeDevice::Host,
        sizes: LaneSizes {
            groups: 3,
            width: 2,
            steps_per_check: 8,
            decode_capture: false,
        },
        batcher: batcher(256),
        budget: Budget::default(),
        residence: NativeResidence::Fixed,
    };
    let descriptor = Descriptors::embedded()?.by_engine_id(engine_id)?.clone();
    let whisper = NativeWhisper::start(descriptor, &config, Arc::new(|_| {}))?;
    Ok((dir, whisper, manifest))
}

/// Every window answers, with words timed in order inside the recording (the validator every
/// result passes checks the rest), and the job has words at all.
fn words_are_timed(whisper: &NativeWhisper, opts: &AsrOptions) -> Res<usize> {
    let (pcm, chunks) = audio()?;
    let end = chunks.last().map_or(0, |c| c.end);
    #[expect(clippy::cast_precision_loss, reason = "sample count of a short clip")]
    let audio_s = end as f64 / 16_000.0;
    let specs = windows(&chunks, 1);
    let n = specs.len();
    let (ctx, _permit) = job_ctx(CancellationToken::new())?;
    let (sink, stream) = window_channel(n);
    whisper.submit(
        &ctx,
        PcmSource::Host(&*pcm),
        opts,
        Submission {
            windows: specs,
            sink,
        },
    )?;
    let results = collect(stream).into_iter().collect::<Result<Vec<_>, _>>()?;
    assert_eq!(results.len(), n, "every window answered once");
    let mut count = 0;
    for result in &results {
        for word in result.segments.as_slice().iter().flat_map(|s| &s.words) {
            assert!(word.start_s <= word.end_s, "{word:?}");
            assert!(
                word.start_s >= 0.0 && word.end_s <= audio_s + 1.0,
                "{word:?} outside 0..{audio_s}"
            );
            count += 1;
        }
    }
    Ok(count)
}

fn english() -> AsrOptions {
    native_support::options()
}

#[test]
fn the_multilingual_80_bin_model_times_its_words() -> Res {
    let (_dir, whisper, manifest) = start(&synth(), "whisper-large-v3-turbo")?;
    assert_eq!(manifest.dims.num_mel_bins, 80);
    assert!(words_are_timed(&whisper, &english())? > 0);
    Ok(())
}

#[test]
fn an_english_only_build_times_its_words_without_a_language_or_task_token() -> Res {
    let src = variant(
        |_| {},
        |g| {
            if let Some(o) = g.as_object_mut() {
                o.remove("lang_to_id");
                o.remove("task_to_id");
            }
        },
        keep,
    )?;
    let (_dir, whisper, manifest) = start(src.path(), "whisper-small.en")?;
    assert!(manifest.languages.is_empty());
    let t = manifest.tokens;
    assert_eq!(
        whisper
            .text()
            .start_sequence("en", ot_engine_asr::Task::Transcribe)?,
        vec![t.sot],
        "an English-only prompt is <|startoftranscript|> alone"
    );
    let (pcm, chunks) = audio()?;
    let found = whisper.detect(
        &job_ctx(CancellationToken::new())?.0,
        PcmSource::Host(&*pcm),
        &windows(&chunks, 1),
    )?;
    assert_eq!(
        found[0][0].code, "en",
        "an English-only model answers English"
    );
    let undetected = AsrOptions {
        language: None,
        ..english()
    };
    assert!(words_are_timed(&whisper, &undetected)? > 0);
    Ok(())
}

#[test]
fn a_128_bin_model_times_its_words() -> Res {
    let src = variant(|c| c["num_mel_bins"] = Value::from(128), |_| {}, wide_conv1)?;
    let (_dir, whisper, manifest) = start(src.path(), "whisper-large-v3-turbo")?;
    assert_eq!(manifest.mel.n_mels, 128);
    assert!(words_are_timed(&whisper, &english())? > 0);
    Ok(())
}

#[test]
fn a_distilled_decoder_without_listed_heads_times_its_words_on_its_second_half() -> Res {
    let src = variant(
        |c| c["decoder_layers"] = Value::from(1),
        |g| {
            g.as_object_mut().map(|o| o.remove("alignment_heads"));
        },
        one_layer,
    )?;
    let (_dir, whisper, manifest) = start(src.path(), "whisper-distil-large-v3")?;
    assert_eq!(manifest.dims.decoder_layers, 1);
    assert_eq!(manifest.alignment_heads, vec![[0, 0], [0, 1]]);
    assert!(words_are_timed(&whisper, &english())? > 0);
    Ok(())
}

#[test]
fn a_window_shorter_than_its_tokens_still_times_every_word() -> Res {
    // The clip's last chunk is 0.3 s (15 encoder frames); the synthetic one-layer decoder writes
    // far more tokens than that. Every word must still come back with a valid time.
    let src = variant(
        |c| c["decoder_layers"] = Value::from(1),
        |g| {
            g.as_object_mut().map(|o| o.remove("alignment_heads"));
        },
        one_layer,
    )?;
    let (_dir, whisper, _manifest) = start(src.path(), "whisper-distil-large-v3")?;
    let (pcm, chunks) = audio()?;
    let last = chunks.last().ok_or("no chunk")?.clone();
    assert!(last.end - last.start < 16_000, "{last:?}");
    let specs = vec![ot_engine_asr::WindowSpec {
        index: 0,
        spans: vec![last],
    }];
    let (ctx, _permit) = job_ctx(CancellationToken::new())?;
    let (sink, stream) = window_channel(1);
    whisper.submit(
        &ctx,
        PcmSource::Host(&*pcm),
        &english(),
        Submission {
            windows: specs,
            sink,
        },
    )?;
    let results = collect(stream).into_iter().collect::<Result<Vec<_>, _>>()?;
    let segments = results.first().ok_or("no result")?.segments.as_slice();
    assert!(segments.iter().any(|s| !s.text.trim().is_empty()));
    for s in segments {
        assert!(s.text.trim().is_empty() || !s.words.is_empty(), "{s:?}");
        for w in &s.words {
            assert!(w.start_s.is_finite() && w.end_s.is_finite() && w.start_s <= w.end_s);
        }
    }
    Ok(())
}

/// CrisperWhisper's layout (nyralabs/CrisperWhisper): a 128-bin log-mel, alignment heads of its own
/// in `generation_config.json`, and no `tokenizer.json`, only the slow tokenizer's files with every
/// space its own token (`ot-whisper`'s `tests/fixtures/synth/crisper`).
fn crisper_layout() -> Res<tempfile::TempDir> {
    let src = variant(
        |c| c["num_mel_bins"] = Value::from(128),
        |g| g["alignment_heads"] = serde_json::json!([[1, 1], [0, 0]]),
        wide_conv1,
    )?;
    std::fs::remove_file(src.path().join(TOKENIZER_FILE))?;
    for name in ["vocab.json", "merges.txt", "tokenizer_config.json"] {
        std::fs::copy(synth().join("../crisper").join(name), src.path().join(name))?;
    }
    Ok(src)
}

#[test]
fn a_model_in_crisperwhispers_layout_times_its_words_without_pauses() -> Res {
    let src = crisper_layout()?;
    let (_dir, whisper, manifest) = start(src.path(), "whisper-crisperwhisper")?;
    assert_eq!(manifest.mel.n_mels, 128);
    assert_eq!(manifest.alignment_heads, vec![[1, 1], [0, 0]]);
    assert_eq!(whisper.text().spacing(), WordSpacing::Separate);
    assert!(words_are_timed(&whisper, &english())? > 0);
    Ok(())
}

/// Frames each row of the planted alignment holds (row `k` is the step that writes text token
/// `k`, the last one the end token's): 20 per text token, 40 for a space (a pause of 0.8 s) and 5
/// for the end.
fn planted(tokens: &[u32], space: u32) -> AlignMatrix {
    let mut bands: Vec<usize> = tokens
        .iter()
        .map(|&t| if t == space { 40 } else { 20 })
        .collect();
    bands.push(5);
    let frames: usize = bands.iter().sum();
    let mut values = vec![0.0; bands.len() * frames];
    let mut at = 0;
    for (row, width) in bands.iter().enumerate() {
        for frame in at..at + width {
            values[row * frames + frame] = 1.0;
        }
        at += width;
    }
    AlignMatrix {
        rows: bands.len(),
        frames,
        values,
        text_token_probs: vec![0.9; tokens.len()],
    }
}

/// The tokenizer of a model in CrisperWhisper's layout, exported.
fn crisper_text() -> Res<WhisperText> {
    let src = crisper_layout()?;
    let out = tempfile::tempdir()?;
    let options = ExportOptions {
        dtype: WeightDtype::F32,
        repository: Some("opentranscribe/synthetic-whisper".into()),
        revision: Some("fixture".into()),
        license: "NOASSERTION".into(),
    };
    let manifest = export_whisper(src.path(), out.path(), &options)?;
    Ok(WhisperText::new(
        &out.path().join(TOKENIZER_FILE),
        manifest,
    )?)
}

#[test]
fn the_word_after_a_pause_starts_where_the_speech_does() -> Res {
    let text = crisper_text()?;
    let tokens = text.encode("so it")?;
    let space = text.encode(" ")?;
    assert_eq!(space.len(), 1, "a space is one token");
    let pause = tokens
        .iter()
        .position(|t| *t == space[0])
        .ok_or("no space")?;
    let alignment = planted(&tokens, space[0]);
    #[expect(clippy::cast_precision_loss, reason = "a few hundred frames")]
    let duration_s = alignment.frames as f64 / 50.0;
    let mut timeline = FileTimeline::new(&[[0, 16_000 * 4]], 4.0);
    let segments = timeline.window(
        &text,
        "en",
        &DecodedWindow {
            tokens: &tokens,
            alignment: &alignment,
            offset_s: 0.0,
            duration_s,
            avg_logprob: -0.1,
            no_speech_prob: 0.0,
        },
    )?;
    let words: Vec<_> = segments.iter().flat_map(|s| &s.words).collect();
    let texts: Vec<&str> = words.iter().map(|w| w.text.as_str()).collect();
    assert_eq!(texts, ["so", " it"], "the pause is not a word");
    // The tokens before the space 0.4 s each, then the 0.8 s pause.
    #[expect(clippy::cast_precision_loss, reason = "a few tokens")]
    let speech = 0.4 * pause as f64;
    assert!((words[0].end_s - speech).abs() < 0.05, "{words:?}");
    assert!(
        (words[1].start_s - (speech + 0.8)).abs() < 0.05,
        "{words:?}"
    );
    Ok(())
}

/// The words of `"so [UM] it"` over a planted alignment, for a timeline built by `with`.
fn crisper_window(
    with: impl FnOnce(FileTimeline) -> FileTimeline,
    probability: f32,
    silence_after_s: f64,
) -> Res<Vec<ot_engine_asr::Segment>> {
    let text = crisper_text()?;
    let tokens = text.encode("so [UM] it")?;
    let space = text.encode(" ")?;
    let mut alignment = planted(&tokens, space[0]);
    alignment.text_token_probs = vec![probability; tokens.len()];
    #[expect(clippy::cast_precision_loss, reason = "a few hundred frames")]
    let duration_s = alignment.frames as f64 / 50.0 + silence_after_s;
    let timeline = with(FileTimeline::new(&[[0, 16_000 * 30]], 30.0));
    let mut timeline = timeline;
    Ok(timeline.window(
        &text,
        "en",
        &DecodedWindow {
            tokens: &tokens,
            alignment: &alignment,
            offset_s: 0.0,
            duration_s,
            avg_logprob: -0.1,
            no_speech_prob: 0.0,
        },
    )?)
}

#[test]
fn crisperwhispers_bracket_fillers_are_lower_cased_only_when_the_model_says_so() -> Res {
    let as_written = crisper_window(|t| t, 0.9, 0.0)?;
    let texts = |segments: &[ot_engine_asr::Segment]| -> Vec<String> {
        segments
            .iter()
            .flat_map(|s| &s.words)
            .map(|w| w.text.clone())
            .collect()
    };
    assert_eq!(texts(&as_written), ["so", " [UM]", " it"], "{as_written:?}");
    let normalised = crisper_window(
        |t| t.with_word_normaliser(WordNormaliser::Crisperwhisper),
        0.9,
        0.0,
    )?;
    assert_eq!(texts(&normalised), ["so", " [um]", " it"], "{normalised:?}");
    assert!(
        normalised[0].text.contains("[um]"),
        "{:?}",
        normalised[0].text
    );
    Ok(())
}

#[test]
fn a_window_of_improbable_words_between_silences_is_dropped_only_when_the_rule_is_on() -> Res {
    // Two seconds of speech at 5 % probability, then eight seconds of nothing.
    let kept = crisper_window(|t| t, 0.05, 8.0)?;
    assert!(!kept.is_empty(), "off: the words are kept");
    let dropped = crisper_window(|t| t.with_hallucination_silence(Some(2.0)), 0.05, 8.0)?;
    assert!(dropped.is_empty(), "on: {dropped:?}");
    // The same words, probable: the rule leaves them.
    let speech = crisper_window(|t| t.with_hallucination_silence(Some(2.0)), 0.9, 8.0)?;
    assert!(!speech.is_empty());
    Ok(())
}

#[test]
fn a_window_whose_alignment_holds_no_finite_value_keeps_its_words_spread_over_it() -> Res {
    // The device's FP16 alignment of distil-large-v3.5 came back NaN in every cell on short AMI
    // windows; counted as 0, the DTW path put every word on the first frame, each word ended
    // where it started and the window's segment was dropped with all its text.
    let out = tempfile::tempdir()?;
    let options = ExportOptions {
        dtype: WeightDtype::F32,
        repository: Some("opentranscribe/synthetic-whisper".into()),
        revision: Some("fixture".into()),
        license: "NOASSERTION".into(),
    };
    let manifest = export_whisper(&synth(), out.path(), &options)?;
    let text = WhisperText::new(&out.path().join(TOKENIZER_FILE), manifest)?;
    let tokens = text.encode(" so it is the end of the day")?;
    let frames = 200;
    let alignment = AlignMatrix {
        rows: tokens.len() + 1,
        frames,
        values: vec![f32::NAN; (tokens.len() + 1) * frames],
        text_token_probs: vec![0.9; tokens.len()],
    };
    let (offset_s, duration_s) = (1.0, 4.0);
    let mut timeline = FileTimeline::new(&[[0, 16_000 * 6]], 6.0);
    let segments = timeline.window(
        &text,
        "en",
        &DecodedWindow {
            tokens: &tokens,
            alignment: &alignment,
            offset_s,
            duration_s,
            avg_logprob: -0.2,
            no_speech_prob: 0.0,
        },
    )?;
    assert_eq!(segments.len(), 1, "the window's text is kept: {segments:?}");
    let words = &segments[0].words;
    let texts: Vec<&str> = words.iter().map(|w| w.text.trim()).collect();
    assert_eq!(texts, ["so", "it", "is", "the", "end", "of", "the", "day"]);
    let mut previous = offset_s;
    for w in words {
        assert!(
            w.start_s >= previous - 1e-9 && w.start_s < w.end_s,
            "{words:?}"
        );
        assert!(w.end_s <= offset_s + duration_s + 1e-9, "{words:?}");
        previous = w.end_s;
    }
    assert!(
        (words[0].start_s - offset_s).abs() < 1e-6
            && (previous - (offset_s + duration_s)).abs() < 1e-6,
        "spread over the whole window: {words:?}"
    );
    Ok(())
}
