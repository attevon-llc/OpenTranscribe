//! Export round trip and the loader's refusals (plan section 11.3): a weights file whose tensor
//! shape or hash differs from the manifest is refused, and so are snapshots the runtime cannot
//! run (pickle-only weights, a non-GELU activation) and batches that do not fit the model.

mod common;

use std::path::Path;

use common::{TINY, TestResult, export_tiny, options, tiny_batch, tiny_dir};
use ot_encoder::export::export_encoder;
use ot_encoder::manifest::{MANIFEST_FILE, MANIFEST_FORMAT, WEIGHTS_FILE, WeightDtype};
use ot_encoder::reference::bert::HostEncoder;
use ot_encoder::weights::{EncoderWeights, TensorSource};
use ot_encoder::{EncoderError, TokenBatch};
use safetensors::SafeTensors;
use safetensors::tensor::TensorView;

fn written(name: &str, dtype: WeightDtype) -> TestResult<tempfile::TempDir> {
    let dir = tempfile::tempdir()?;
    export_encoder(&tiny_dir(name), &options(name, dtype))?.write(dir.path())?;
    Ok(dir)
}

fn open_error(dir: &Path) -> String {
    match EncoderWeights::open(dir) {
        Ok(_) => "accepted".into(),
        Err(e) => e.to_string(),
    }
}

#[test]
fn a_written_export_runs_bit_identically_to_the_in_memory_one() -> TestResult {
    for name in TINY {
        let dir = written(name, WeightDtype::F32)?;
        let loaded = HostEncoder::new(&EncoderWeights::open(dir.path())?)?;
        let in_memory = HostEncoder::new(&export_tiny(name)?)?;
        let batch = tiny_batch(name)?;
        assert_eq!(
            loaded.hidden(&batch, None)?,
            in_memory.hidden(&batch, None)?,
            "{name}"
        );
    }
    Ok(())
}

#[test]
fn an_f16_export_is_verified_and_has_another_digest() -> TestResult {
    let f16 = EncoderWeights::open(written("bert-cls", WeightDtype::F16)?.path())?;
    let f32 = EncoderWeights::open(written("bert-cls", WeightDtype::F32)?.path())?;
    assert_eq!(f16.manifest().dtype, WeightDtype::F16);
    assert_ne!(f16.digest(), f32.digest());
    Ok(())
}

#[test]
fn a_tensor_whose_bytes_changed_is_refused_by_its_hash() -> TestResult {
    let dir = written("bert-cls", WeightDtype::F32)?;
    let path = dir.path().join(WEIGHTS_FILE);
    let mut bytes = std::fs::read(&path)?;
    let last = bytes.len() - 1;
    bytes[last] ^= 0x01;
    std::fs::write(&path, bytes)?;
    let error = open_error(dir.path());
    assert!(error.contains("sha256"), "{error}");
    Ok(())
}

#[test]
fn a_tensor_stored_in_another_shape_is_refused() -> TestResult {
    let dir = written("roberta-cls", WeightDtype::F32)?;
    let path = dir.path().join(WEIGHTS_FILE);
    let bytes = std::fs::read(&path)?;
    let parsed = SafeTensors::deserialize(&bytes)?;
    // Same bytes, transposed shape: the hash still matches, only the shape check can catch it.
    let tensors: Vec<(String, TensorView<'_>)> = parsed
        .tensors()
        .into_iter()
        .map(|(name, view)| {
            let shape = if name == "layer.0.qkv.w" {
                view.shape().iter().rev().copied().collect()
            } else {
                view.shape().to_vec()
            };
            TensorView::new(view.dtype(), shape, view.data()).map(|v| (name, v))
        })
        .collect::<Result<_, _>>()?;
    let metadata = std::collections::HashMap::from([("format".into(), MANIFEST_FORMAT.into())]);
    let rewritten = safetensors::serialize(tensors, Some(metadata))?;
    std::fs::write(&path, rewritten)?;
    let error = open_error(dir.path());
    assert!(error.contains("`layer.0.qkv.w` has shape"), "{error}");
    Ok(())
}

#[test]
fn a_manifest_missing_a_tensor_is_refused() -> TestResult {
    let dir = written("distilbert-st", WeightDtype::F32)?;
    let path = dir.path().join(MANIFEST_FILE);
    let mut manifest: serde_json::Value = serde_json::from_str(&std::fs::read_to_string(&path)?)?;
    manifest["tensors"]
        .as_object_mut()
        .ok_or("no tensors")?
        .remove("head.dense.0.b");
    std::fs::write(&path, serde_json::to_string(&manifest)?)?;
    let error = open_error(dir.path());
    assert!(error.contains("head.dense.0.b"), "{error}");
    Ok(())
}

fn export_error(dir: &Path) -> String {
    match export_encoder(dir, &options("broken", WeightDtype::F32)) {
        Ok(_) => "exported".into(),
        Err(e) => e.to_string(),
    }
}

#[test]
fn pickle_only_weights_are_refused_with_the_conversion_to_run() -> TestResult {
    let dir = tempfile::tempdir()?;
    std::fs::copy(
        tiny_dir("bert-cls").join("config.json"),
        dir.path().join("config.json"),
    )?;
    std::fs::write(dir.path().join("pytorch_model.bin"), b"not read")?;
    let error = export_error(dir.path());
    assert!(error.contains("convert_for_mirror.py"), "{error}");
    Ok(())
}

#[test]
fn a_non_gelu_activation_is_refused() -> TestResult {
    let dir = tempfile::tempdir()?;
    let config = std::fs::read_to_string(tiny_dir("bert-cls").join("config.json"))?;
    std::fs::write(
        dir.path().join("config.json"),
        config.replace("\"hidden_act\": \"gelu\"", "\"hidden_act\": \"gelu_new\""),
    )?;
    let error = export_error(dir.path());
    assert!(error.contains("gelu_new"), "{error}");
    Ok(())
}

#[test]
fn batches_that_do_not_fit_the_model_are_refused() -> TestResult {
    let bert_export = export_tiny("bert-cls")?;
    let bert = HostEncoder::new(&bert_export)?;
    let distil = HostEncoder::new(&export_tiny("distilbert-cls")?)?;
    let vocab = u32::try_from(bert_export.manifest().dims.vocab_size)?;
    let outside = TokenBatch::from_rows(&[vec![2, vocab]], None, 0)?;
    assert!(
        matches!(bert.hidden(&outside, None), Err(EncoderError::Token { id, .. }) if id == vocab)
    );
    let typed = TokenBatch::from_rows(&[vec![2, 3]], Some(&[vec![0, 1]]), 0)?;
    assert!(matches!(
        distil.hidden(&typed, None),
        Err(EncoderError::TokenType(_))
    ));
    let too_long = vec![3; bert_export.manifest().max_seq_length + 1];
    let long = TokenBatch::from_rows(&[too_long], None, 0)?;
    assert!(matches!(
        bert.hidden(&long, None),
        Err(EncoderError::TooLong { .. })
    ));
    Ok(())
}
