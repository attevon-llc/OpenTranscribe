//! `cargo xtask kernels` end to end on a fixture tree, with stand-ins for the two tools the
//! builder image provides: `cargo oxide build` (writes a canned PTX module) and `ptxas` (copies
//! the PTX as the "cubin"). Everything else is the real thing: the real `ot-engine` project
//! declaration, cudakit-build's build and check, the manifest, the generated embed module and
//! the feature gate. No GPU, CUDA toolkit or nightly is involved.

#![cfg(unix)]
#![expect(
    clippy::unwrap_used,
    reason = "fixture helpers outside #[test] fns: any I/O error must fail the test"
)]

use std::os::unix::fs::PermissionsExt;
use std::path::{Path, PathBuf};
use std::process::{Command, Output};

const MANIFEST: &str = r#"[[area]]
project = "ot-engine"
name = "topk"
state = "source-only"
entry_points = ["topk_chunks", "topk_merge"]
"#;

const KERNEL_SOURCE: &str = "use cuda_device::kernel;\n\n#[kernel]\npub fn topk_chunks() {}\n\n#[kernel]\npub fn topk_merge() {}\n";

const FAKE_CARGO: &str = r#"#!/bin/sh
# `cargo +<nightly> clean|oxide build ...` as cudakit-build calls it; anything else is real cargo
case "$1" in +*) shift ;; esac
case "$1" in
  clean) exit 0 ;;
  oxide) cp "$FAKE_PTX" "$CUDA_OXIDE_PTX_DIR/ot_engine_kernels.ptx"; exit 0 ;;
esac
exec "$REAL_CARGO" "$@"
"#;

const FAKE_PTXAS: &str = r#"#!/bin/sh
if [ "$1" = "--version" ]; then
  printf 'ptxas: NVIDIA (R) Ptx optimizing assembler\nCuda compilation tools, release 13.0, V13.0.88\n'
  exit 0
fi
# -arch=<arch> <input> -o <output>
cp "$2" "$4"
"#;

fn ptx(entries: &[&str]) -> String {
    let mut text =
        String::from("//\n// fixture\n//\n\n.version 8.0\n.target sm_75\n.address_size 64\n");
    for entry in entries {
        text.push_str(&format!(
            "\n.visible .entry {entry}(\n\t.param .u64 {entry}_param_0\n)\n{{\n\tret;\n}}\n"
        ));
    }
    text
}

struct Fixture {
    dir: tempfile::TempDir,
}

impl Fixture {
    /// A source-only `topk` area; the server's default features are `server_default`.
    fn new(server_default: &[&str]) -> Self {
        let dir = tempfile::tempdir().unwrap();
        let fixture = Self { dir };
        let default = server_default
            .iter()
            .map(|feature| format!("\"{feature}\""))
            .collect::<Vec<_>>()
            .join(", ");
        fixture.write(
            "Cargo.toml",
            "[workspace]\nresolver = \"3\"\nmembers = [\"crates/ot-engine-gpu\", \"crates/ot-engine-server\"]\n",
        );
        fixture.write(
            "crates/ot-engine-gpu/Cargo.toml",
            "[package]\nname = \"ot-engine-gpu\"\nversion = \"0.0.0\"\nedition = \"2024\"\n\n[features]\nkernels = [\"kernels-sm75\"]\nkernels-sm75 = []\n",
        );
        fixture.write("crates/ot-engine-gpu/src/lib.rs", "");
        fixture.write(
            "crates/ot-engine-server/Cargo.toml",
            &format!("[package]\nname = \"ot-engine-server\"\nversion = \"0.0.0\"\nedition = \"2024\"\n\n[dependencies]\not-engine-gpu = {{ path = \"../ot-engine-gpu\" }}\n\n[features]\ndefault = [{default}]\nkernels = [\"ot-engine-gpu/kernels\"]\n"),
        );
        fixture.write("crates/ot-engine-server/src/lib.rs", "");
        fixture.write("kernels/manifest.toml", MANIFEST);
        fixture.write(
            "kernels/ot-engine-kernels/Cargo.toml",
            "[package]\nname = \"ot-engine-kernels\"\nversion = \"0.0.0\"\nedition = \"2024\"\n\n[workspace]\n\n[features]\ntopk = []\n",
        );
        fixture.write("kernels/ot-engine-kernels/Cargo.lock", "version = 4\n");
        fixture.write("kernels/ot-engine-kernels/src/lib.rs", "pub mod topk;\n");
        fixture.write("kernels/ot-engine-kernels/src/topk.rs", KERNEL_SOURCE);
        fixture.write("crates/ot-ptx-sm75/Cargo.toml", "");
        fixture.tool("bin/cargo", FAKE_CARGO);
        fixture.tool("cuda/bin/ptxas", FAKE_PTXAS);
        let out = fixture.xtask(&["kernels", "embeds", "--project", "ot-engine"]);
        assert!(out.status.success(), "{}", stderr(&out));
        fixture
    }

    fn root(&self) -> &Path {
        self.dir.path()
    }

    fn path(&self, relative: &str) -> PathBuf {
        self.root().join(relative)
    }

    fn write(&self, relative: &str, text: &str) {
        let path = self.path(relative);
        std::fs::create_dir_all(path.parent().unwrap()).unwrap();
        std::fs::write(path, text).unwrap();
    }

    fn tool(&self, relative: &str, script: &str) {
        self.write(relative, script);
        let path = self.path(relative);
        std::fs::set_permissions(path, std::fs::Permissions::from_mode(0o755)).unwrap();
    }

    /// Runs `cargo xtask <args> --root <fixture>` with the stand-in tools first on PATH.
    fn xtask(&self, args: &[&str]) -> Output {
        let path = format!(
            "{}:{}",
            self.path("bin").display(),
            std::env::var("PATH").unwrap_or_default()
        );
        Command::new(env!("CARGO_BIN_EXE_xtask"))
            .args(args)
            .arg("--root")
            .arg(self.root())
            .env("PATH", path)
            .env("REAL_CARGO", env!("CARGO"))
            .env("CARGO", env!("CARGO"))
            .env("CUDA13_HOME", self.path("cuda"))
            .env("FAKE_PTX", self.path("canned.ptx"))
            .env("CARGO_TARGET_DIR", self.path("target"))
            .output()
            .unwrap()
    }

    /// `kernels build` with a canned PTX module exporting `entries`.
    fn build(&self, entries: &[&str]) -> Output {
        self.write("canned.ptx", &ptx(entries));
        self.xtask(&["kernels", "build", "--project", "ot-engine"])
    }
}

fn stderr(out: &Output) -> String {
    String::from_utf8_lossy(&out.stderr).into_owned()
}

#[test]
fn a_source_only_project_with_kernels_off_passes() {
    let fixture = Fixture::new(&[]);
    let out = fixture.xtask(&["kernels", "check", "--project", "ot-engine"]);
    assert!(out.status.success(), "{}", stderr(&out));
}

#[test]
fn source_only_with_kernels_enabled_fails() {
    let fixture = Fixture::new(&["kernels"]);
    let out = fixture.xtask(&["kernels", "check", "--project", "ot-engine"]);
    assert!(!out.status.success());
    let message = stderr(&out);
    assert!(
        message.contains("a default build of ot-engine-server turns on ot-engine-gpu/kernels")
            && message.contains("source-only area"),
        "{message}"
    );
}

#[test]
fn a_built_area_passes_and_a_planted_hash_mismatch_fails() {
    let fixture = Fixture::new(&[]);
    let out = fixture.build(&["topk_chunks", "topk_merge"]);
    assert!(out.status.success(), "{}", stderr(&out));
    let manifest = std::fs::read_to_string(fixture.path("kernels/manifest.toml")).unwrap();
    assert!(manifest.contains("state = \"built\""), "{manifest}");
    let embeds =
        std::fs::read_to_string(fixture.path("crates/ot-engine-gpu/src/embedded.rs")).unwrap();
    assert!(embeds.contains("\"ptx/topk.sm75\""), "{embeds}");
    // Once built, kernels may be on: the gate only guards source-only projects.
    assert!(
        fixture
            .xtask(&["kernels", "check", "--project", "ot-engine"])
            .status
            .success()
    );

    let file = fixture.path("crates/ot-ptx-sm75/ptx/topk.sm75.ptx");
    let mut text = std::fs::read_to_string(&file).unwrap();
    text.push_str("// edited by hand\n");
    std::fs::write(&file, text).unwrap();
    let out = fixture.xtask(&["kernels", "check", "--project", "ot-engine"]);
    assert!(!out.status.success());
    let message = stderr(&out);
    assert!(
        message.contains("topk.sm75.ptx does not match its manifest"),
        "{message}"
    );
}

#[test]
fn a_missing_entry_point_fails() {
    let fixture = Fixture::new(&[]);
    let out = fixture.build(&["topk_chunks"]);
    assert!(!out.status.success());
    let message = stderr(&out);
    assert!(
        message.contains("topk.sm75.ptx lacks entry point `topk_merge`"),
        "{message}"
    );
}

#[test]
fn a_listed_entry_point_missing_from_the_source_fails() {
    let fixture = Fixture::new(&[]);
    fixture.write(
        "kernels/ot-engine-kernels/src/topk.rs",
        &KERNEL_SOURCE.replace("topk_merge", "topk_merged"),
    );
    let out = fixture.xtask(&["kernels", "check", "--project", "ot-engine"]);
    assert!(!out.status.success());
    let message = stderr(&out);
    assert!(
        message.contains("kernel source lacks entry point `topk_merge`"),
        "{message}"
    );
}

#[test]
fn a_stale_embed_module_fails() {
    let fixture = Fixture::new(&[]);
    fixture.write("crates/ot-engine-gpu/src/embedded.rs", "// edited\n");
    let out = fixture.xtask(&["kernels", "check", "--project", "ot-engine"]);
    assert!(!out.status.success());
    assert!(
        stderr(&out).contains("embedded.rs is missing or stale"),
        "{}",
        stderr(&out)
    );
}
