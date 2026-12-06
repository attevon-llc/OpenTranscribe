//! The fixture tree and stand-in tools shared by the `cargo xtask kernels` tests: `cargo oxide
//! build` copies a canned PTX module for the area and architecture it is asked for, and `ptxas`
//! copies the PTX as the "cubin". Everything else is the real thing.

#![expect(
    clippy::unwrap_used,
    reason = "fixture helpers outside #[test] fns: any I/O error must fail the test"
)]

use std::os::unix::fs::PermissionsExt;
use std::path::{Path, PathBuf};
use std::process::{Command, Output};

/// `cargo +<nightly> clean|oxide build ...` as cudakit-build calls it; anything else is real
/// cargo. `oxide build --arch <arch> --features <area>[,<tier>]` writes
/// `$FAKE_PTX_DIR/<area>.<arch>.ptx` if it exists, and nothing otherwise (an area without
/// kernels).
const FAKE_CARGO: &str = r#"#!/bin/sh
case "$1" in +*) shift ;; esac
case "$1" in
  clean) exit 0 ;;
  oxide)
    arch="" features=""
    while [ $# -gt 0 ]; do
      case "$1" in
        --arch) arch="$2"; shift ;;
        --features) features="$2"; shift ;;
      esac
      shift
    done
    canned="$FAKE_PTX_DIR/${features%%,*}.$arch.ptx"
    if [ -f "$canned" ]; then cp "$canned" "$CUDA_OXIDE_PTX_DIR/$FAKE_PTX_NAME"; fi
    exit 0 ;;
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

/// A PTX module for `arch` (such as `sm_75`) exporting `entries`.
pub(crate) fn ptx(arch: &str, entries: &[&str]) -> String {
    let mut text =
        format!("//\n// fixture\n//\n\n.version 8.0\n.target {arch}\n.address_size 64\n");
    for entry in entries {
        text.push_str(&format!(
            "\n.visible .entry {entry}(\n\t.param .u64 {entry}_param_0\n)\n{{\n\tret;\n}}\n"
        ));
    }
    text
}

/// A `#[kernel] pub fn` per entry.
pub(crate) fn kernel_source(entries: &[&str]) -> String {
    let mut text = String::from("use cuda_device::kernel;\n");
    for entry in entries {
        text.push_str(&format!("\n#[kernel]\npub fn {entry}() {{}}\n"));
    }
    text
}

/// A temporary engine root with the stand-in tools.
pub(crate) struct Fixture {
    dir: tempfile::TempDir,
    /// The PTX file name cuda-oxide gives the project's kernel crate.
    ptx_name: &'static str,
}

impl Fixture {
    /// An empty root whose kernel crate's PTX is called `ptx_name`.
    pub(crate) fn new(ptx_name: &'static str) -> Self {
        let fixture = Self {
            dir: tempfile::tempdir().unwrap(),
            ptx_name,
        };
        fixture.tool("bin/cargo", FAKE_CARGO);
        fixture.tool("cuda/bin/ptxas", FAKE_PTXAS);
        fixture
    }

    pub(crate) fn root(&self) -> &Path {
        self.dir.path()
    }

    pub(crate) fn path(&self, relative: &str) -> PathBuf {
        self.root().join(relative)
    }

    pub(crate) fn write(&self, relative: &str, text: &str) {
        let path = self.path(relative);
        std::fs::create_dir_all(path.parent().unwrap()).unwrap();
        std::fs::write(path, text).unwrap();
    }

    pub(crate) fn read(&self, relative: &str) -> String {
        std::fs::read_to_string(self.path(relative)).unwrap()
    }

    fn tool(&self, relative: &str, script: &str) {
        self.write(relative, script);
        let path = self.path(relative);
        std::fs::set_permissions(path, std::fs::Permissions::from_mode(0o755)).unwrap();
    }

    /// The module the stand-in cuda-oxide writes for `area` on `arch` (such as `sm_75`).
    pub(crate) fn canned(&self, area: &str, arch: &str, entries: &[&str]) {
        self.write(&format!("canned/{area}.{arch}.ptx"), &ptx(arch, entries));
    }

    /// Runs `cargo xtask <args> --root <fixture>` with the stand-in tools first on PATH.
    pub(crate) fn xtask(&self, args: &[&str]) -> Output {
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
            .env("FAKE_PTX_DIR", self.path("canned"))
            .env("FAKE_PTX_NAME", self.ptx_name)
            .env("CARGO_TARGET_DIR", self.path("target"))
            .output()
            .unwrap()
    }
}

pub(crate) fn stderr(out: &Output) -> String {
    String::from_utf8_lossy(&out.stderr).into_owned()
}
