//! The exporter on the synthetic Whisper of LN-A's fixtures (plan section 5.6, LN-C1 tests).
//!
//! The expected values are computed here from the checkpoint by an independent route (direct
//! indexing of the Hugging Face tensors), not through `ot_whisper::layout`.

use std::path::{Path, PathBuf};

use ot_whisper::cuda::weights::fp16_bits;
use ot_whisper::export::{ExportOptions, export_whisper, hex, snapshot_source};
use ot_whisper::layout;
use ot_whisper::manifest::{MANIFEST_FILE, Manifest, WEIGHTS_FILE, WeightDtype};
use ot_whisper::st::MappedSafetensors;
use ot_whisper::weights::ModelWeights;
use sha2::{Digest, Sha256};

type TestResult<T = ()> = Result<T, Box<dyn std::error::Error>>;

fn synth() -> PathBuf {
    Path::new(env!("CARGO_MANIFEST_DIR")).join("tests/fixtures/synth/model")
}

fn options(dtype: WeightDtype) -> ExportOptions {
    ExportOptions {
        dtype,
        repository: Some("opentranscribe/synthetic-whisper".into()),
        revision: Some("fixture".into()),
        license: "NOASSERTION".into(),
    }
}

fn export(dtype: WeightDtype) -> TestResult<(tempfile::TempDir, Manifest)> {
    let out = tempfile::tempdir()?;
    let manifest = export_whisper(&synth(), out.path(), &options(dtype))?;
    Ok((out, manifest))
}

#[test]
fn the_round_trip_keeps_every_value_in_the_documented_layout() -> TestResult {
    let (out, manifest) = export(WeightDtype::F32)?;
    let hf = MappedSafetensors::open(&synth().join("model.safetensors"))?;
    let ours = MappedSafetensors::open(&out.path().join(WEIGHTS_FILE))?;
    let d = 128;

    // Fused self-attention: rows [0, d) are Q, [d, 2d) K, [2d, 3d) V; the K bias is zero.
    let (shape, qkv) = ours.f32("dec.1.qkv.w")?;
    assert_eq!(shape, vec![3 * d, d]);
    for (i, p) in ["q", "k", "v"].iter().enumerate() {
        let (_, w) = hf.f32(&format!("model.decoder.layers.1.self_attn.{p}_proj.weight"))?;
        assert_eq!(&qkv[i * d * d..(i + 1) * d * d], w.as_slice(), "{p}");
    }
    let (_, qkv_b) = ours.f32("enc.0.qkv.b")?;
    let (_, q_b) = hf.f32("model.encoder.layers.0.self_attn.q_proj.bias")?;
    let (_, v_b) = hf.f32("model.encoder.layers.0.self_attn.v_proj.bias")?;
    assert_eq!(&qkv_b[..d], q_b.as_slice());
    assert!(qkv_b[d..2 * d].iter().all(|x| *x == 0.0));
    assert_eq!(&qkv_b[2 * d..], v_b.as_slice());

    // Fused cross K/V: K then V.
    let (_, xkv) = ours.f32("dec.0.xkv.w")?;
    let (_, xv) = hf.f32("model.decoder.layers.0.encoder_attn.v_proj.weight")?;
    assert_eq!(&xkv[d * d..], xv.as_slice());

    // conv1 tap-major: ours[o][k * 80 + c] == hf[o][c][k].
    let (shape, conv) = ours.f32("enc.conv1.w")?;
    assert_eq!(shape, vec![d, 3 * 80]);
    let (_, hf_conv) = hf.f32("model.encoder.conv1.weight")?;
    for (o, c, k) in [(0, 0, 0), (3, 17, 2), (127, 79, 1), (64, 40, 0)] {
        assert_eq!(conv[o * 240 + k * 80 + c], hf_conv[(o * 80 + c) * 3 + k]);
    }

    // Unchanged tensors are bit-equal, and every tensor's hash is the stored bytes' hash.
    let (_, embed) = ours.f32("dec.embed")?;
    assert_eq!(embed, hf.f32("model.decoder.embed_tokens.weight")?.1);
    let parsed = ours.tensors()?;
    assert_eq!(parsed.len(), manifest.tensors.len());
    for (name, entry) in &manifest.tensors {
        let view = parsed.tensor(name)?;
        assert_eq!(view.shape(), entry.shape.as_slice(), "{name}");
        assert_eq!(hex(&Sha256::digest(view.data())), entry.sha256, "{name}");
    }
    assert_eq!(Manifest::load(out.path())?, manifest);
    Ok(())
}

#[test]
fn the_manifest_carries_the_configs_data() -> TestResult {
    let (_out, manifest) = export(WeightDtype::F32)?;
    let dims = manifest.dims;
    assert_eq!(
        (dims.d_model, dims.encoder_layers, dims.decoder_layers),
        (128, 2, 2)
    );
    assert_eq!((dims.num_mel_bins, dims.vocab_size), (80, 2048));
    assert_eq!(manifest.alignment_heads, vec![[1, 0], [1, 1]]);
    let t = manifest.tokens;
    // wn_common.synth_layout(): text ids end at 535.
    assert_eq!((t.eot, t.sot, t.no_timestamps), (535, 536, 546));
    assert_eq!(
        (t.translate, t.transcribe, t.sot_lm, t.sot_prev, t.no_speech),
        (541, 542, 543, 544, 545)
    );
    assert_eq!(manifest.languages.get("en"), Some(&537));
    assert_eq!(manifest.begin_suppress_tokens, vec![454, 535]);
    assert_eq!(manifest.suppress_tokens.len(), 10);
    assert_eq!(manifest.mel.n_frames, 3000);
    assert_eq!(
        manifest.source.repository,
        "opentranscribe/synthetic-whisper"
    );
    Ok(())
}

#[test]
fn fp16_export_rounds_each_value_to_nearest_even() -> TestResult {
    let (out, manifest) = export(WeightDtype::F16)?;
    assert_eq!(manifest.dtype, WeightDtype::F16);
    let ours = MappedSafetensors::open(&out.path().join(WEIGHTS_FILE))?;
    let hf = MappedSafetensors::open(&synth().join("model.safetensors"))?;
    let (_, fc1) = ours.f32("enc.1.fc1.w")?;
    let (_, src) = hf.f32("model.encoder.layers.1.fc1.weight")?;
    assert!(
        fc1.iter()
            .zip(&src)
            .all(|(a, s)| *a == half::f16::from_f32(*s).to_f32())
    );
    assert!(
        fc1.iter().zip(&src).any(|(a, s)| a != s),
        "nothing was rounded"
    );
    Ok(())
}

#[test]
fn int8_export_quantizes_the_encoder_products_per_row_and_is_deterministic() -> TestResult {
    let (out, manifest) = export(WeightDtype::I8)?;
    let (again, _) = export(WeightDtype::I8)?;
    assert_eq!(manifest.dtype, WeightDtype::I8);
    assert_eq!(
        std::fs::read(out.path().join(WEIGHTS_FILE))?,
        std::fs::read(again.path().join(WEIGHTS_FILE))?,
        "the same snapshot exports to the same bytes"
    );
    let ours = MappedSafetensors::open(&out.path().join(WEIGHTS_FILE))?;
    let hf = MappedSafetensors::open(&synth().join("model.safetensors"))?;
    let parsed = ours.tensors()?;
    let fc1 = parsed.tensor("enc.1.fc1.w")?;
    assert_eq!(fc1.dtype(), safetensors::Dtype::I8);
    let q: Vec<i8> = fc1.data().iter().map(|b| i8::from_le_bytes([*b])).collect();
    let (_, scale) = ours.f32("enc.1.fc1.qscale")?;
    let (_, src) = hf.f32("model.encoder.layers.1.fc1.weight")?;
    let cols = src.len() / scale.len();
    for (r, row) in src.chunks_exact(cols).enumerate() {
        let absmax = row.iter().fold(0.0f32, |m, v| m.max(v.abs()));
        assert_eq!(scale[r].to_bits(), (absmax / 127.0).to_bits(), "row {r}");
        for (c, v) in row.iter().enumerate() {
            let want = (v * (127.0 / absmax))
                .round_ties_even()
                .clamp(-127.0, 127.0);
            assert_eq!(f32::from(q[r * cols + c]), want, "row {r} column {c}");
        }
    }
    assert!(q.contains(&127) || q.contains(&-127));
    // Only the encoder's layer products are INT8; the rest stays FP16.
    for name in [
        "enc.conv1.w",
        "enc.0.attn_ln.w",
        "enc.0.qkv.b",
        "dec.0.fc1.w",
        "dec.0.xkv.w",
    ] {
        assert_eq!(
            parsed.tensor(name)?.dtype(),
            safetensors::Dtype::F16,
            "{name}"
        );
    }
    for name in ["enc.0.qkv.w", "enc.0.out.w", "enc.0.fc2.w"] {
        assert_eq!(
            parsed.tensor(name)?.dtype(),
            safetensors::Dtype::I8,
            "{name}"
        );
    }
    let loaded = ModelWeights::open(out.path())?;
    assert_eq!(loaded.manifest().dtype, WeightDtype::I8);
    Ok(())
}

#[test]
fn alignment_heads_come_from_generation_config() -> TestResult {
    let model = tempfile::tempdir()?;
    for file in ["config.json", "tokenizer.json", "model.safetensors"] {
        std::fs::copy(synth().join(file), model.path().join(file))?;
    }
    let generation = std::fs::read_to_string(synth().join("generation_config.json"))?;
    let mut doc: serde_json::Value = serde_json::from_str(&generation)?;
    doc["alignment_heads"] = serde_json::json!([[0, 1], [1, 0]]);
    std::fs::write(model.path().join("generation_config.json"), doc.to_string())?;
    let out = tempfile::tempdir()?;
    let manifest = export_whisper(model.path(), out.path(), &options(WeightDtype::F32))?;
    assert_eq!(manifest.alignment_heads, vec![[0, 1], [1, 0]]);
    let (_, reference) = export(WeightDtype::F32)?;
    assert_ne!(manifest, reference);
    Ok(())
}

#[test]
fn a_checkpoint_with_a_wrong_shape_is_refused() -> TestResult {
    let model = tempfile::tempdir()?;
    for file in [
        "generation_config.json",
        "tokenizer.json",
        "model.safetensors",
    ] {
        std::fs::copy(synth().join(file), model.path().join(file))?;
    }
    let config = std::fs::read_to_string(synth().join("config.json"))?;
    let mut doc: serde_json::Value = serde_json::from_str(&config)?;
    doc["encoder_ffn_dim"] = serde_json::json!(256);
    std::fs::write(model.path().join("config.json"), doc.to_string())?;
    let out = tempfile::tempdir()?;
    let err = export_whisper(model.path(), out.path(), &options(WeightDtype::F32))
        .err()
        .ok_or("a 256-wide config over 512-wide weights exported")?;
    assert!(err.to_string().contains("fc1.weight"), "{err}");
    assert!(!out.path().join(MANIFEST_FILE).exists());
    Ok(())
}

#[test]
fn the_source_is_read_from_a_hub_cache_path() {
    let path = Path::new(
        "/models/huggingface/hub/models--openai--whisper-large-v3-turbo/snapshots/41f01f3",
    );
    assert_eq!(
        snapshot_source(path),
        Some(("openai/whisper-large-v3-turbo".into(), "41f01f3".into()))
    );
    assert_eq!(snapshot_source(Path::new("/tmp/model")), None);
}

/// The device copy (`ot_whisper::cuda::weights`): an FP32 export rounded on upload gives the bits
/// of an FP16 export, tensor by tensor, so the oracle-mode export and the serving export run the
/// same device arithmetic. The bits are computed before any upload, so this needs no GPU.
#[test]
fn an_fp32_export_uploads_the_bits_of_an_fp16_export() -> TestResult {
    let (d32, _) = export(WeightDtype::F32)?;
    let (d16, _) = export(WeightDtype::F16)?;
    let (w32, w16) = (
        ModelWeights::open(d32.path())?,
        ModelWeights::open(d16.path())?,
    );
    let mut values = 0;
    for (name, shape) in layout::tensor_shapes(&w32.manifest().dims) {
        let (a, b) = (fp16_bits(&w32, &name)?, fp16_bits(&w16, &name)?);
        assert_eq!(a.len(), shape.iter().product::<usize>(), "{name}");
        assert!(a == b, "{name}: the FP32 export rounds to other bits");
        values += a.len();
    }
    assert!(values > 1_000_000, "{values} values compared");
    assert!(fp16_bits(&w32, "dec.99.qkv.w").is_err());
    Ok(())
}
