//! The loader refuses weights that do not match their manifest, and uploads a model once.

use std::cell::Cell;
use std::path::{Path, PathBuf};

use ot_whisper::export::{ExportOptions, export_whisper};
use ot_whisper::layout::stored_tensors;
use ot_whisper::manifest::{MANIFEST_FILE, Manifest, WEIGHTS_FILE, WeightDtype};
use ot_whisper::st::MappedSafetensors;
use ot_whisper::weights::{ModelWeights, UploadRegistry};

type TestResult<T = ()> = Result<T, Box<dyn std::error::Error>>;

fn synth() -> PathBuf {
    Path::new(env!("CARGO_MANIFEST_DIR")).join("tests/fixtures/synth/model")
}

fn exported(dtype: WeightDtype) -> TestResult<tempfile::TempDir> {
    let out = tempfile::tempdir()?;
    let options = ExportOptions {
        dtype,
        repository: Some("opentranscribe/synthetic-whisper".into()),
        revision: Some("fixture".into()),
        license: "NOASSERTION".into(),
    };
    export_whisper(&synth(), out.path(), &options)?;
    Ok(out)
}

fn edit_manifest(dir: &Path, edit: impl FnOnce(&mut serde_json::Value)) -> TestResult {
    let path = dir.join(MANIFEST_FILE);
    let mut doc: serde_json::Value = serde_json::from_str(&std::fs::read_to_string(&path)?)?;
    edit(&mut doc);
    std::fs::write(&path, doc.to_string())?;
    Ok(())
}

fn refusal(dir: &Path) -> TestResult<String> {
    match ModelWeights::open(dir) {
        Ok(_) => Err("the loader accepted it".into()),
        Err(e) => Ok(e.to_string()),
    }
}

#[test]
fn an_intact_export_loads_with_its_values() -> TestResult {
    let dir = exported(WeightDtype::F16)?;
    let weights = ModelWeights::open(dir.path())?;
    let file = MappedSafetensors::open(&dir.path().join(WEIGHTS_FILE))?;
    assert_eq!(weights.f32("dec.0.xkv.w")?, file.f32("dec.0.xkv.w")?.1);
    assert_eq!(weights.bytes("enc.ln.b")?.len(), 128 * 2);
    assert_eq!(weights.manifest().dims.d_model, 128);
    assert_eq!(weights.digest().len(), 64);
    Ok(())
}

#[test]
fn a_changed_byte_fails_the_hash() -> TestResult {
    let dir = exported(WeightDtype::F32)?;
    let path = dir.path().join(WEIGHTS_FILE);
    let mut bytes = std::fs::read(&path)?;
    let last = bytes.len() - 1;
    bytes[last] ^= 0x01;
    std::fs::write(&path, bytes)?;
    let message = refusal(dir.path())?;
    assert!(message.contains("sha256"), "{message}");
    Ok(())
}

/// The tensors are hashed on several threads; the refusal still names the first bad tensor in
/// the layout's order, whichever thread finished first.
#[test]
fn of_several_changed_tensors_the_first_in_layout_order_is_named() -> TestResult {
    let dir = exported(WeightDtype::F32)?;
    let manifest = Manifest::load(dir.path())?;
    let order: Vec<String> = stored_tensors(&manifest.dims, manifest.dtype)
        .into_iter()
        .map(|(name, _, _)| name)
        .collect();
    assert!(
        order.len() > 8,
        "the fixture has too few tensors to hash in parallel"
    );
    let (first, middle, last) = (&order[1], &order[order.len() / 2], &order[order.len() - 1]);
    edit_manifest(dir.path(), |doc| {
        for name in [last, middle, first] {
            doc["tensors"][name]["sha256"] = serde_json::json!("0".repeat(64));
        }
    })?;
    for _ in 0..8 {
        let message = refusal(dir.path())?;
        assert!(
            message.contains(&format!("`{first}`")) && message.contains("sha256"),
            "{message}"
        );
    }
    Ok(())
}

#[test]
fn a_shape_the_dimensions_do_not_give_is_refused() -> TestResult {
    let dir = exported(WeightDtype::F32)?;
    edit_manifest(dir.path(), |doc| {
        doc["tensors"]["enc.0.fc1.w"]["shape"] = serde_json::json!([256, 128]);
    })?;
    let message = refusal(dir.path())?;
    assert!(
        message.contains("enc.0.fc1.w") && message.contains("shape"),
        "{message}"
    );
    Ok(())
}

#[test]
fn a_tensor_missing_from_the_manifest_is_refused() -> TestResult {
    let dir = exported(WeightDtype::F32)?;
    edit_manifest(dir.path(), |doc| {
        if let Some(t) = doc["tensors"].as_object_mut() {
            t.remove("dec.1.xout.b");
        }
    })?;
    let message = refusal(dir.path())?;
    assert!(message.contains("dec.1.xout.b"), "{message}");
    Ok(())
}

#[test]
fn a_storage_type_other_than_the_manifests_is_refused() -> TestResult {
    let dir = exported(WeightDtype::F32)?;
    edit_manifest(dir.path(), |doc| doc["dtype"] = serde_json::json!("f16"))?;
    let message = refusal(dir.path())?;
    assert!(message.contains("F32"), "{message}");
    Ok(())
}

#[test]
fn a_model_is_uploaded_once_while_it_is_held() -> TestResult {
    let (f16, f32) = (exported(WeightDtype::F16)?, exported(WeightDtype::F32)?);
    let a = ModelWeights::open(f16.path())?;
    let a_again = ModelWeights::open(f16.path())?;
    let b = ModelWeights::open(f32.path())?;
    let registry: UploadRegistry<String> = UploadRegistry::new();
    let uploads = Cell::new(0);
    let upload = |w: &ModelWeights| -> Result<String, std::convert::Infallible> {
        uploads.set(uploads.get() + 1);
        Ok(w.digest().to_string())
    };
    let first = registry.get_or_upload(&a, upload)?;
    let second = registry.get_or_upload(&a_again, upload)?;
    assert_eq!(
        uploads.get(),
        1,
        "the same weights from another handle uploaded again"
    );
    let other = registry.get_or_upload(&b, upload)?;
    assert_eq!(uploads.get(), 2);
    assert_ne!(first, other);
    drop((first, second));
    let _reloaded = registry.get_or_upload(&a, upload)?;
    assert_eq!(uploads.get(), 3, "a dropped copy was not uploaded again");
    Ok(())
}
