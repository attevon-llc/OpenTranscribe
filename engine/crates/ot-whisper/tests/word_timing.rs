//! Word timing per model: an export of a checkpoint whose `generation_config.json` was written for
//! the CrisperWhisper authors' transformers fork carries its authors' settings in the manifest
//! (`legacy: false`, `median_filter_width: 3`, `token_ids_to_ignore_for_dtw`, as
//! nyralabs/CrisperWhisper @ 5a513ffa lists them), every other export carries none, and on one
//! synthetic alignment the two settings put the word boundaries on different frames.

use std::path::{Path, PathBuf};

use ot_whisper::align::AlignMatrix;
use ot_whisper::export::{ExportOptions, export_whisper};
use ot_whisper::manifest::{MANIFEST_FILE, Manifest, WeightDtype, WordTiming};
use ot_whisper::reference::align::{AlignItem, post};
use ot_whisper::reference::search::Arithmetic;
use serde_json::Value;

type TestResult<T = ()> = Result<T, Box<dyn std::error::Error>>;

fn synth() -> PathBuf {
    Path::new(env!("CARGO_MANIFEST_DIR")).join("tests/fixtures/synth/model")
}

/// The fixture checkpoint exported, with `edit` applied to its `generation_config.json` first.
fn export(edit: impl FnOnce(&mut Value)) -> TestResult<(tempfile::TempDir, Manifest)> {
    let model = tempfile::tempdir()?;
    for name in [
        "config.json",
        "generation_config.json",
        "tokenizer.json",
        "model.safetensors",
    ] {
        std::fs::copy(synth().join(name), model.path().join(name))?;
    }
    let path = model.path().join("generation_config.json");
    let mut generation: Value = serde_json::from_slice(&std::fs::read(&path)?)?;
    edit(&mut generation);
    std::fs::write(&path, serde_json::to_vec_pretty(&generation)?)?;
    let out = tempfile::tempdir()?;
    let options = ExportOptions {
        dtype: WeightDtype::F32,
        repository: Some("opentranscribe/synthetic-whisper".into()),
        revision: Some("fixture".into()),
        license: "NOASSERTION".into(),
    };
    let manifest = export_whisper(model.path(), out.path(), &options)?;
    Ok((out, manifest))
}

/// CrisperWhisper's word-timing fields, as its `generation_config.json` has them.
fn crisper_fields(generation: &mut Value) {
    generation["legacy"] = Value::Bool(false);
    generation["median_filter_width"] = 3.into();
    generation["token_ids_to_ignore_for_dtw"] = serde_json::json!([13, 11, 0, 30, 12]);
}

/// `,` in the GPT-2 byte-level vocabulary Whisper shares.
const COMMA: u32 = 11;

/// The frame at which the path enters each row.
fn entries(pairs: &[(u32, u32)]) -> Vec<u32> {
    let mut out = Vec::new();
    for (k, &(row, frame)) in pairs.iter().enumerate() {
        if k == 0 || pairs[k - 1].0 != row {
            out.push(frame);
        }
    }
    out
}

/// One head over 20 frames, the replay `[sot, <|notimestamps|>, Hello, ",", " world", eot]`:
/// `<|notimestamps|>`'s row (predicting `Hello`) attends to frames 0-5, the next (predicting
/// the comma) to frames 6-9, the comma's (predicting ` world`) mostly to 10-15 and a little to
/// 6-9, ` world`'s (predicting the end) to 16-19; the first and last rows are flat. Every span
/// is at least four frames, so the width-7 median filter keeps it.
fn window() -> (Vec<f32>, AlignItem) {
    let frames = 20;
    let row = |spans: &[(usize, usize, f32)]| {
        let mut r = vec![0.0f32; frames];
        for &(from, to, p) in spans {
            r[from..to].iter_mut().for_each(|v| *v = p);
        }
        r
    };
    let flat = vec![1.0 / 20.0; frames];
    let probs = [
        flat.clone(),
        row(&[(0, 6, 1.0 / 6.0)]),
        row(&[(6, 10, 0.25)]),
        row(&[(6, 10, 0.025), (10, 16, 0.15)]),
        row(&[(16, 20, 0.25)]),
        flat,
    ]
    .concat();
    let item = AlignItem {
        tokens: 6,
        first: 1,
        frames,
    };
    (probs, item)
}

/// The entry frame of each row of the window under `timing`.
fn row_entries(timing: &WordTiming) -> TestResult<Vec<u32>> {
    let (probs, item) = window();
    let values = post(
        &probs,
        (1, item.frames),
        item,
        timing.post(),
        Arithmetic::F32,
    )?;
    let matrix = AlignMatrix {
        rows: item.rows(),
        frames: item.frames,
        values,
        text_token_probs: vec![1.0; 3],
    };
    let text = [7, COMMA, 9];
    Ok(entries(&matrix.alignment_for(timing, &text)?.pairs))
}

#[test]
fn a_checkpoint_for_the_crisperwhisper_fork_exports_its_authors_word_timing() -> TestResult {
    let (_, crisper) = export(crisper_fields)?;
    assert_eq!(
        crisper.word_timing,
        WordTiming {
            normalise: false,
            median_filter_width: 3,
            dtw_ignore_tokens: vec![13, 11, 0, 30, 12],
            dtw_vertical_moves: false,
        }
    );
    let (out, stock) = export(|_| {})?;
    assert_eq!(stock.word_timing, WordTiming::default());
    let written = std::fs::read_to_string(out.path().join(MANIFEST_FILE))?;
    assert!(
        !written.contains("word_timing"),
        "a model timed as CTranslate2 times it keeps the manifest it had"
    );
    let (_, width_only) = export(|g| g["median_filter_width"] = 3.into())?;
    assert_eq!(
        width_only.word_timing,
        WordTiming::default(),
        "without the fork's `legacy` the settings are CTranslate2's"
    );
    Ok(())
}

#[test]
fn the_two_word_timings_put_the_word_boundaries_on_different_frames() -> TestResult {
    // CTranslate2's: every row walked; ` world` (row 2) starts at frame 10, where its attention
    // peaks after the comma's, and ends where the end token's row starts (16).
    assert_eq!(row_entries(&WordTiming::default())?, [0, 6, 10, 16]);
    // The authors': the comma's and the end token's rows are not walked; ` world` takes frames
    // 6-9, which its unnormalised, width-3-filtered attention still holds, the comma takes the
    // next walked row's start (6), and the end token the path's last frame (19).
    let (_, crisper) = export(crisper_fields)?;
    assert_eq!(row_entries(&crisper.word_timing)?, [0, 6, 6, 19]);
    Ok(())
}
