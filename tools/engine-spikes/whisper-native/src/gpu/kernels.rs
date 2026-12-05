//! The kernel module: cudakit profile and area, loading the offline-built PTX/cubin, and
//! launches checked against each kernel's parameter list
//!
//! The kernels are `kernels/whisper.cu` (ported from mimizuku), compiled offline by
//! `kernels/build-ptx.sh` in the pinned builder container. Like scriptrs before cudakit-build
//! rendered its tier crates (`src/cuda/kernels.rs` at 859cea0), the area hands cudakit an
//! [`EmbeddedPtx`]; here its bytes come from the build directory at start-up, checked against
//! that directory's `MANIFEST`, so the host crate builds without a toolkit or an artifact.
//!
//! Every launch names its kernel and passes [`Arg`]s that are checked against
//! [`SIGNATURES`], and a CPU test checks [`SIGNATURES`] against the `.cu` source, so a
//! mismatched argument list is an error instead of undefined behaviour.

use std::collections::HashMap;
use std::path::Path;
use std::sync::{Arc, OnceLock};

use cudakit::cudarc::driver::{CudaFunction, CudaStream, LaunchConfig, PushKernelArg};
use cudakit::{
    AreaPtx, ComputeCapability, EmbeddedCubin, EmbeddedPtx, ExtraSymbols, KernelArea,
    LibraryPolicy, Options, Profile, PtxTier, Runtime, TierSet,
};
use sha2::{Digest, Sha256};

use super::mem::cuda;
use crate::error::{Error, Result};

/// Build policy: one `sm_80` PTX (mma.sync and cp.async need Ampere), cuBLASLt allowed
pub static PROFILE: Profile = Profile {
    consumer: "whisper-native",
    compiled: TierSet::of(&[PtxTier::Sm80]),
    shipped: TierSet::of(&[PtxTier::Sm80]),
    tier_features: &[(PtxTier::Sm80, "cuda")],
    libraries: LibraryPolicy::Allowed,
    extra_symbols: ExtraSymbols::NONE,
};

/// The single kernel area
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
pub enum Area {
    /// Every Whisper kernel
    Whisper,
}

static LOADED: OnceLock<EmbeddedPtx> = OnceLock::new();

impl KernelArea for Area {
    const PROFILE: &'static Profile = &PROFILE;

    fn name(self) -> &'static str {
        "whisper"
    }

    #[inline(never)]
    fn variants(self) -> AreaPtx {
        AreaPtx::EMPTY.with(PtxTier::Sm80, LOADED.get().copied())
    }
}

/// Parameter kinds of every kernel, in order: `P` pointer, `I` int, `L` long, `F` float
pub const SIGNATURES: &[(&str, &str)] = &[
    ("layernorm", "PPPPIF"),
    ("add_layernorm", "PPPPPIF"),
    ("gelu_inplace", "PL"),
    ("add_pos", "PPLII"),
    ("im2col1", "PPLI"),
    ("im2col2", "PPLI"),
    ("enc_flash", "PPI"),
    ("embed", "PPPPPII"),
    ("kv_write", "PPPPII"),
    ("self_attn", "PPPPPPII"),
    ("xkv_relayout", "PPLIIII"),
    ("cross_scores", "PPPPPPPPIIIII"),
    ("cross_pv", "PPPPPIII"),
    ("cross_combine", "PPPI"),
    ("argmax_tok", "PIIPPPPIIIIIIPP"),
    ("advance", "P"),
    ("gemv_1", "PIPPIIIIP"),
    ("gemv_2", "PIPPIIIIP"),
    ("gemv_4", "PIPPIIIIP"),
    ("gemv_8", "PIPPIIIIP"),
    ("logmel_frames", "PPPLL"),
    ("logmel_power", "PPL"),
    ("logmel_log", "PPPI"),
    ("logmel_out", "PPPPLI"),
];

/// One kernel argument
#[derive(Debug, Clone, Copy)]
pub enum Arg {
    /// A device pointer (`0` for a null optional pointer)
    P(u64),
    /// `int`
    I(i32),
    /// `long`
    L(i64),
    /// `float`
    F(f32),
}

impl Arg {
    fn kind(self) -> char {
        match self {
            Self::P(_) => 'P',
            Self::I(_) => 'I',
            Self::L(_) => 'L',
            Self::F(_) => 'F',
        }
    }
}

/// `usize` as a kernel `int`
///
/// # Errors
///
/// When it does not fit
pub fn int(v: usize) -> Result<Arg> {
    i32::try_from(v)
        .map(Arg::I)
        .map_err(|_| Error::invalid(format!("{v} does not fit a kernel int")))
}

/// `usize` as a kernel `long`
pub fn long(v: usize) -> Arg {
    Arg::L(v as i64)
}

/// The runtime plus every kernel function
pub struct Kernels {
    /// cudakit runtime: context, stream, cuBLASLt
    pub rt: Runtime<Area>,
    funcs: HashMap<&'static str, (CudaFunction, &'static str)>,
}

/// Reads `dir/MANIFEST` lines `name: sha256` and checks the file of `name` against it
fn checked(dir: &Path, name: &str, manifest: &str) -> Result<Vec<u8>> {
    let p = dir.join(name);
    let bytes = std::fs::read(&p).map_err(|e| Error::io(&p, e))?;
    let want = manifest
        .lines()
        .find_map(|l| l.strip_prefix(&format!("{name}: ")))
        .ok_or_else(|| Error::invalid(format!("{}/MANIFEST lists no {name}", dir.display())))?;
    let got: String = Sha256::digest(&bytes)
        .iter()
        .map(|b| format!("{b:02x}"))
        .collect();
    if got != want.trim() {
        return Err(Error::Checksum {
            path: p,
            expected: want.trim().into(),
            actual: got,
        });
    }
    Ok(bytes)
}

/// Refuses to open a GPU unless `CUDA_DEVICE_ORDER` is `PCI_BUS_ID` and `CUDA_VISIBLE_DEVICES` names exactly one device other than 0
/// (the host's GPU 0 runs unrelated work and is never a target)
///
/// # Errors
///
/// When the variable is unset, lists several devices, or is `0`
pub fn check_visible_devices(value: Option<&str>, order: Option<&str>) -> Result<()> {
    if order != Some("PCI_BUS_ID") {
        return Err(Error::invalid(format!(
            "set CUDA_DEVICE_ORDER=PCI_BUS_ID (got {order:?}); CUDA's default order is \
             fastest-first, so CUDA_VISIBLE_DEVICES indices otherwise do not match nvidia-smi"
        )));
    }
    match value.map(str::trim) {
        Some(v) if !v.is_empty() && !v.contains(',') && v != "0" => Ok(()),
        other => Err(Error::invalid(format!(
            "set CUDA_VISIBLE_DEVICES to one device other than 0 (got {other:?})"
        ))),
    }
}

impl Kernels {
    /// Opens the visible device and loads the kernels built into `dir`
    /// (`whisper.sm80.ptx`, optional `whisper.sm86.cubin`, `MANIFEST`)
    ///
    /// # Errors
    ///
    /// When the device is not allowed or not available, an artifact is missing or differs
    /// from its manifest, or a kernel is missing from the module
    pub fn open(dir: &Path) -> Result<Self> {
        check_visible_devices(
            std::env::var("CUDA_VISIBLE_DEVICES").ok().as_deref(),
            std::env::var("CUDA_DEVICE_ORDER").ok().as_deref(),
        )?;
        let mp = dir.join("MANIFEST");
        let manifest = std::fs::read_to_string(&mp).map_err(|e| Error::io(&mp, e))?;
        let ptx = String::from_utf8(checked(dir, "whisper.sm80.ptx", &manifest)?)
            .map_err(|_| Error::invalid("whisper.sm80.ptx is not UTF-8"))?;
        let cubins: Vec<EmbeddedCubin> = match checked(dir, "whisper.sm86.cubin", &manifest) {
            Ok(bytes) => vec![EmbeddedCubin {
                arch: ComputeCapability::new(8, 6),
                bytes: Box::leak(bytes.into_boxed_slice()),
            }],
            Err(Error::Io { .. }) => vec![],
            Err(e) => return Err(e),
        };
        // cudakit's areas hold 'static artifacts; this process loads exactly one, once
        let embedded = EmbeddedPtx {
            text: Box::leak(ptx.into_boxed_str()),
            cubins: Box::leak(cubins.into_boxed_slice()),
        };
        if LOADED.set(embedded).is_err() {
            return Err(Error::invalid("kernels are already loaded in this process"));
        }
        let rt = Runtime::<Area>::open(0, Options::default()).map_err(cuda)?;
        rt.prepare(cudakit::Library::CublasLt).map_err(cuda)?;
        let module = rt.load_embedded(Area::Whisper).map_err(cuda)?;
        let mut funcs = HashMap::new();
        for &(name, sig) in SIGNATURES {
            funcs.insert(name, (module.function(name).map_err(cuda)?, sig));
        }
        Ok(Self { rt, funcs })
    }

    /// The stream everything runs on
    pub fn stream(&self) -> &Arc<CudaStream> {
        self.rt.stream()
    }

    /// Launches `name` with a `block`-thread block per grid cell
    ///
    /// # Errors
    ///
    /// For an unknown kernel, arguments that do not match its signature, or a launch failure
    pub fn launch(
        &self,
        name: &str,
        grid: (u32, u32, u32),
        block: u32,
        smem: u32,
        args: &[Arg],
    ) -> Result<()> {
        let (f, sig) = self
            .funcs
            .get(name)
            .ok_or_else(|| Error::invalid(format!("no kernel {name}")))?;
        let kinds: String = args.iter().map(|a| a.kind()).collect();
        if kinds != *sig {
            return Err(Error::invalid(format!(
                "{name} takes ({sig}), launched with ({kinds})"
            )));
        }
        let vals = args.to_vec();
        let mut b = self.stream().launch_builder(f);
        for a in &vals {
            match a {
                Arg::P(v) => b.arg(v),
                Arg::I(v) => b.arg(v),
                Arg::L(v) => b.arg(v),
                Arg::F(v) => b.arg(v),
            };
        }
        let cfg = LaunchConfig {
            grid_dim: grid,
            block_dim: (block, 1, 1),
            shared_mem_bytes: smem,
        };
        // SAFETY: the argument kinds match the kernel's parameter list (checked above against
        // SIGNATURES, which a test checks against whisper.cu); every pointer is a `Buf` of an
        // arena the engine owns for its whole life, sized by the engine for the launch's
        // dimensions as the kernel's comment in whisper.cu states
        unsafe { b.launch(cfg) }.map_err(cuda)?;
        Ok(())
    }

    /// An elementwise launch over `n` items, 256 threads per block
    ///
    /// # Errors
    ///
    /// As [`Self::launch`]
    pub fn launch1(&self, name: &str, n: usize, args: &[Arg]) -> Result<()> {
        let blocks = u32::try_from(n.div_ceil(256))
            .map_err(|_| Error::invalid(format!("{name}: {n} items")))?;
        self.launch(name, (blocks.max(1), 1, 1), 256, 0, args)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    const SOURCE: &str = include_str!("../../kernels/whisper.cu");
    const ENTRY_POINTS: &str = include_str!("../../kernels/entry-points.txt");

    fn kind(param: &str) -> char {
        let p = param.trim();
        if p.contains('*') {
            'P'
        } else if p.starts_with("int ") {
            'I'
        } else if p.starts_with("long ") {
            'L'
        } else if p.starts_with("float ") {
            'F'
        } else {
            panic!("unknown parameter type {p:?}")
        }
    }

    /// `extern "C"` kernels of the source with their parameter kinds; the GEMV macro's
    /// instances take the macro's signature
    fn parsed() -> Vec<(String, String)> {
        let mut out = vec![];
        for (i, _) in SOURCE.match_indices("extern \"C\" __global__ void ") {
            let rest = &SOURCE[i + "extern \"C\" __global__ void ".len()..];
            let rest = rest.trim_start_matches("__launch_bounds__(128) ");
            let open = rest.find('(').expect("(");
            let name = rest[..open].trim().to_string();
            let close = rest.find(')').expect(")");
            let params = &rest[open + 1..close];
            let sig: String = params.split(',').map(kind).collect();
            if name == "gemv_##MR" {
                for line in SOURCE.lines().filter(|l| l.starts_with("GEMV(")) {
                    let mr = line["GEMV(".len()..].split(',').next().expect("MR").trim();
                    out.push((format!("gemv_{mr}"), sig.clone()));
                }
            } else {
                out.push((name, sig));
            }
        }
        out.sort();
        out
    }

    #[test]
    fn signatures_match_the_source() {
        let mut ours: Vec<(String, String)> = SIGNATURES
            .iter()
            .map(|&(n, s)| (n.to_string(), s.to_string()))
            .collect();
        ours.sort();
        assert_eq!(ours, parsed());
    }

    #[test]
    fn entry_points_list_every_kernel() {
        let mut listed: Vec<&str> = ENTRY_POINTS
            .lines()
            .filter(|l| !l.starts_with('#') && !l.is_empty())
            .collect();
        listed.sort_unstable();
        let mut ours: Vec<&str> = SIGNATURES.iter().map(|&(n, _)| n).collect();
        ours.sort_unstable();
        assert_eq!(listed, ours);
    }

    #[test]
    fn gpu_zero_is_refused() {
        let pci = Some("PCI_BUS_ID");
        assert!(check_visible_devices(None, pci).is_err());
        assert!(check_visible_devices(Some("0"), pci).is_err());
        assert!(check_visible_devices(Some("1,2"), pci).is_err());
        assert!(check_visible_devices(Some(""), pci).is_err());
        assert!(check_visible_devices(Some("1"), pci).is_ok());
        assert!(check_visible_devices(Some("GPU-1234"), pci).is_ok());
    }

    #[test]
    fn device_order_must_be_pci_bus_id() {
        for order in [None, Some("FASTEST_FIRST"), Some("pci_bus_id"), Some("")] {
            let err = check_visible_devices(Some("1"), order)
                .unwrap_err()
                .to_string();
            assert!(err.contains("CUDA_DEVICE_ORDER=PCI_BUS_ID"), "{err}");
            assert!(err.contains("nvidia-smi"), "{err}");
        }
    }

    #[test]
    fn manifest_checks_artifacts() {
        let dir = tempfile::tempdir().expect("tempdir");
        std::fs::write(dir.path().join("a.ptx"), "x").expect("write");
        let ok = "a.ptx: 2d711642b726b04401627ca9fbac32f5c8530fb1903cc4db02258717921a4881\n";
        assert!(checked(dir.path(), "a.ptx", ok).is_ok());
        let bad = "a.ptx: 00\n";
        assert!(matches!(
            checked(dir.path(), "a.ptx", bad),
            Err(Error::Checksum { .. })
        ));
        assert!(checked(dir.path(), "a.ptx", "").is_err());
    }
}
