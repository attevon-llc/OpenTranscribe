//! `live-capacity` run from a directory with relative paths, as an operator types them: the files
//! the runner is handed (the derived mix and its manifests, the engine file, the result) must not
//! depend on the runner's own idea of the working directory.

use std::os::unix::fs::PermissionsExt;
use std::process::Command;

const RUNNER_BIN: &str = env!("CARGO_BIN_EXE_ot-engine-bench");

const MIX: &str = r#"{"schema":"ot-load-mix/v1","seed":1,
  "batch":{"arrival":{"kind":"closed_loop","clients":1},"source":{"kind":"scratch_path"},
    "class":"bulk","asr":{"family":"auto"},"corpora":[{"manifest":"b.json","root":"/r"}]},
  "live":[{"engine":"auto","sessions":1,"stagger_s":1,"corpus":{"manifest":"l.json","root":"/r"}}]}"#;

/// A cell runner that fails unless every path it is handed is absolute and every manifest of the
/// mix it is handed exists as written, from any directory (it `cd`s away first).
const CELL_RUNNER: &str = r#"#!/bin/sh
while [ $# -gt 0 ]; do case "$1" in --out) out="$2";; --config) cfg="$2";; --mix) mix="$2";; esac; shift; done
for p in "$out" "$cfg" "$mix"; do case "$p" in /*) ;; *) echo "relative path: $p" >&2; exit 7;; esac; done
cd /
for m in $(sed -n 's/.*"manifest": *"\([^"]*\)".*/\1/p' "$mix"); do
  [ -f "$m" ] || { echo "manifest not found: $m" >&2; exit 8; }
done
n=$(sed -n 's/^max_streams = //p' "$cfg")
printf '{"schema":"ot-tune-cell/v1","audio_s_per_s":100.0,"live_sessions":%s,"live":{"live.streaming.chunk_ms":{"p95_ms":20.0,"n":99},"live.streaming.first_word_ms":{"p95_ms":300.0,"n":99}},"vram_peak_mb":5000,"oom_events":0,"resource_exhausted":0}' "$n" > "$out"
"#;

#[test]
fn relative_paths_reach_the_cell_runner_as_absolute_ones() {
    let dir = tempfile::tempdir().unwrap();
    std::fs::create_dir(dir.path().join("mixes_in")).unwrap();
    for name in ["mix.json", "b.json", "l.json"] {
        let body = if name == "mix.json" { MIX } else { "{}" };
        std::fs::write(dir.path().join("mixes_in").join(name), body).unwrap();
    }
    let runner = dir.path().join("runner.sh");
    std::fs::write(&runner, CELL_RUNNER).unwrap();
    std::fs::set_permissions(&runner, std::fs::Permissions::from_mode(0o755)).unwrap();
    let thresholds = std::path::Path::new(env!("CARGO_MANIFEST_DIR"))
        .join("../../../docs/results/benchmark-corpus/parity_thresholds.json");

    let out = Command::new(RUNNER_BIN)
        .current_dir(dir.path())
        .args(["live-capacity", "--profile", "rtx3080ti-12g"])
        .args(["--mix", "mixes_in/mix.json", "--out", "result"])
        .args(["--write-tune", "tune.toml", "--cell-runner", "./runner.sh"])
        .args(["--engines", "nvidia-streaming", "--max-sessions", "4"])
        .args(["--seconds", "1", "--runs", "1", "--thresholds"])
        .arg(thresholds)
        .output()
        .unwrap();
    let stderr = String::from_utf8_lossy(&out.stderr);
    assert!(out.status.success(), "{stderr}");
    assert!(dir.path().join("tune.toml").is_file());
    assert!(dir.path().join("result/live-capacity.json").is_file());
}
