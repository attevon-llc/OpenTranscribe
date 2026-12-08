//! The bench binary's offline subcommands run without a GPU.

use std::process::{Command, Output};

fn run(args: &[&str]) -> Result<Output, std::io::Error> {
    Command::new(env!("CARGO_BIN_EXE_ot-whisper-bench"))
        .args(args)
        .output()
}

fn text(bytes: &[u8]) -> String {
    String::from_utf8_lossy(bytes).into_owned()
}

#[test]
fn tolerances_accepts_the_committed_file() -> Result<(), std::io::Error> {
    let file = concat!(
        env!("CARGO_MANIFEST_DIR"),
        "/../ot-whisper/tests/kernel_tolerances.toml"
    );
    let out = run(&["tolerances", file])?;
    assert!(out.status.success(), "{}", text(&out.stderr));
    // Kernels are listed as they land, so count the file's own `[kernels.*]` tables.
    let listed = std::fs::read_to_string(file)?
        .lines()
        .filter(|line| line.starts_with("[kernels."))
        .count();
    assert!(listed > 0, "the committed file lists no kernel");
    assert!(
        text(&out.stdout).contains(&format!("kernels: {listed}")),
        "{}",
        text(&out.stdout)
    );
    Ok(())
}

#[test]
fn tolerances_refuses_a_loose_kernel_without_a_reason() -> Result<(), std::io::Error> {
    let dir = tempfile::tempdir()?;
    let file = dir.path().join("t.toml");
    std::fs::write(
        &file,
        "[classes.exact]\nmax_ulp = 0\n[kernels.k]\nclass = \"exact\"\nmax_ulp = 1\n",
    )?;
    let out = run(&["tolerances", &file.to_string_lossy()])?;
    assert_eq!(out.status.code(), Some(1));
    assert!(
        text(&out.stderr).contains("loosens its class"),
        "{}",
        text(&out.stderr)
    );
    Ok(())
}

#[test]
fn tolerances_reports_a_missing_file() -> Result<(), std::io::Error> {
    let out = run(&["tolerances", "/nonexistent/kernel_tolerances.toml"])?;
    assert_eq!(out.status.code(), Some(1));
    Ok(())
}

#[test]
fn help_lists_the_subcommand() -> Result<(), std::io::Error> {
    let out = run(&["--help"])?;
    assert!(out.status.success());
    assert!(text(&out.stdout).contains("tolerances"));
    Ok(())
}

#[test]
fn export_whisper_writes_a_manifest_for_the_synthetic_model()
-> Result<(), Box<dyn std::error::Error>> {
    let model = concat!(
        env!("CARGO_MANIFEST_DIR"),
        "/../ot-whisper/tests/fixtures/synth/model"
    );
    let out = tempfile::tempdir()?;
    let out_dir = out.path().to_string_lossy().into_owned();
    let args = [
        "export-whisper",
        "--model-dir",
        model,
        "--out",
        &out_dir,
        "--license",
        "NOASSERTION",
        "--repository",
        "opentranscribe/synthetic-whisper",
        "--revision",
        "fixture",
    ];
    let done = run(&args)?;
    assert!(done.status.success(), "{}", text(&done.stderr));
    assert!(
        text(&done.stdout).contains("exported 75 tensors"),
        "{}",
        text(&done.stdout)
    );
    let manifest = std::fs::read_to_string(out.path().join("manifest.json"))?;
    assert!(manifest.contains("\"dtype\": \"f16\""), "{manifest}");
    Ok(())
}

#[test]
fn export_whisper_outside_a_hub_cache_needs_the_source() -> Result<(), std::io::Error> {
    let model = concat!(
        env!("CARGO_MANIFEST_DIR"),
        "/../ot-whisper/tests/fixtures/synth/model"
    );
    let out = tempfile::tempdir()?;
    let out_dir = out.path().to_string_lossy().into_owned();
    let done = run(&[
        "export-whisper",
        "--model-dir",
        model,
        "--out",
        &out_dir,
        "--license",
        "MIT",
    ])?;
    assert_eq!(done.status.code(), Some(1));
    assert!(
        text(&done.stderr).contains("pass it explicitly"),
        "{}",
        text(&done.stderr)
    );
    Ok(())
}

/// An O-real-T shaped oracle directory from the synthetic fixtures: the first `count` inputs as
/// `features_fw.<n>` and the greedy oracle's prompt.
fn synthetic_oracle(dir: &std::path::Path, count: usize) -> Result<(), Box<dyn std::error::Error>> {
    let synth = concat!(
        env!("CARGO_MANIFEST_DIR"),
        "/../ot-whisper/tests/fixtures/synth"
    );
    let bytes = std::fs::read(format!("{synth}/transformers/inputs.safetensors"))?;
    let inputs = safetensors::SafeTensors::deserialize(&bytes)?;
    let features = inputs.tensor("features")?;
    let shape = features.shape().to_vec();
    let per = shape[1] * shape[2] * 4;
    let views = (0..count)
        .map(|n| {
            let data = &features.data()[n * per..(n + 1) * per];
            let view = safetensors::tensor::TensorView::new(
                safetensors::Dtype::F32,
                shape[1..].to_vec(),
                data,
            )?;
            Ok((format!("features_fw.{n}"), view))
        })
        .collect::<Result<Vec<_>, safetensors::SafeTensorError>>()?;
    safetensors::serialize_to_file(views, None, &dir.join("reference.safetensors"))?;
    let greedy: serde_json::Value = serde_json::from_str(&std::fs::read_to_string(format!(
        "{synth}/transformers/greedy.json"
    ))?)?;
    let windows: Vec<serde_json::Value> =
        (0..count).map(|n| serde_json::json!({ "n": n })).collect();
    let reference = serde_json::json!({
        "prompt": greedy["sequences"][0]["prompt"],
        "windows": windows,
    });
    std::fs::write(dir.join("reference.json"), reference.to_string())?;
    Ok(())
}

#[test]
fn determinism_reports_every_run_of_the_lane_on_the_host() -> Result<(), Box<dyn std::error::Error>>
{
    let dir = tempfile::tempdir()?;
    let model = dir.path().join("model");
    let synth_model = concat!(
        env!("CARGO_MANIFEST_DIR"),
        "/../ot-whisper/tests/fixtures/synth/model"
    );
    let out = run(&[
        "export-whisper",
        "--model-dir",
        synth_model,
        "--out",
        &model.to_string_lossy(),
        "--dtype",
        "f32",
        "--license",
        "NOASSERTION",
        "--repository",
        "synthetic",
        "--revision",
        "fixture",
    ])?;
    assert!(out.status.success(), "{}", text(&out.stderr));
    synthetic_oracle(dir.path(), 3)?;
    let report = dir.path().join("determinism.json");
    let out = run(&[
        "determinism",
        "--model",
        &model.to_string_lossy(),
        "--oracle",
        &dir.path().to_string_lossy(),
        "--groups",
        "1,2",
        "--beam",
        "1,2",
        "--max-new-tokens",
        "12",
        "--report",
        &report.to_string_lossy(),
    ])?;
    assert!(out.status.success(), "{}", text(&out.stderr));
    let doc: serde_json::Value = serde_json::from_str(&std::fs::read_to_string(&report)?)?;
    assert_eq!(doc["schema"], "ot-wn-determinism/v1");
    assert_eq!(doc["windows"], 3);
    let rows = doc["rows"].as_array().ok_or("no rows")?;
    // Per beam: G = 1 and G = 2 in window order, then G = 2 in reverse order.
    assert_eq!(rows.len(), 6);
    for row in rows {
        assert_eq!(row["identical"], 3, "{row}");
    }
    let orders: Vec<&str> = rows.iter().filter_map(|r| r["order"].as_str()).collect();
    assert_eq!(
        orders,
        [
            "forward", "forward", "reverse", "forward", "forward", "reverse"
        ]
    );
    Ok(())
}

#[test]
fn determinism_names_the_input_its_device_needs() -> Result<(), std::io::Error> {
    // The host leg reads an oracle, the CUDA leg a window dump: each refuses the other's input
    // before it opens a model or a card.
    let host = run(&["determinism", "--model", "m", "--report", "r.json"])?;
    assert_eq!(host.status.code(), Some(1));
    assert!(
        text(&host.stderr).contains("--oracle"),
        "{}",
        text(&host.stderr)
    );
    let cuda = run(&[
        "determinism",
        "--device",
        "cuda",
        "--model",
        "m",
        "--oracle",
        "o",
        "--report",
        "r.json",
    ])?;
    assert_eq!(cuda.status.code(), Some(1));
    let stderr = text(&cuda.stderr);
    assert!(
        stderr.contains("--windows") && stderr.contains("--recording"),
        "{stderr}"
    );
    Ok(())
}

#[test]
fn kernels_needs_its_selection_and_a_report() -> Result<(), std::io::Error> {
    assert_eq!(
        run(&["kernels", "--report", "r.json"])?.status.code(),
        Some(2)
    );
    assert_eq!(run(&["kernels", "--all"])?.status.code(), Some(2));
    assert!(text(&run(&["--help"])?.stdout).contains("kernels"));
    Ok(())
}

#[test]
fn kernels_refuses_a_forbidden_card_and_an_unset_selection_before_any_driver_call()
-> Result<(), std::io::Error> {
    let dir = tempfile::tempdir()?;
    let report = dir.path().join("K.json");
    let report = report.to_string_lossy();
    for visible in [None, Some("0"), Some("1,0")] {
        let mut cmd = Command::new(env!("CARGO_BIN_EXE_ot-whisper-bench"));
        cmd.args(["kernels", "--all", "--report", &report])
            .env("OT_FORBIDDEN_GPUS", "0")
            .env("CUDA_DEVICE_ORDER", "PCI_BUS_ID");
        match visible {
            Some(v) => cmd.env("CUDA_VISIBLE_DEVICES", v),
            None => cmd.env_remove("CUDA_VISIBLE_DEVICES"),
        };
        let out = cmd.output()?;
        assert_eq!(out.status.code(), Some(1), "{visible:?}");
        assert!(
            text(&out.stderr).contains("refused"),
            "{}",
            text(&out.stderr)
        );
    }
    assert!(
        !dir.path().join("K.json").exists(),
        "a refused leg writes no report"
    );
    Ok(())
}
