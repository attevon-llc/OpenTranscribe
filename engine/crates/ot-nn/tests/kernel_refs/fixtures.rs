//! The committed PyTorch fixtures: per oracle, `refs.safetensors` (inputs and outputs per case)
//! and `refs.json` (each case's parameters). The free functions read `kernel_refs/`
//! (`scripts/bench/encoder_oracle/kernel_refs.py`); [`LSTM_REFS`] is `lstm_refs/`
//! (`scripts/bench/encoder_oracle/lstm_refs.py`).

use std::path::PathBuf;
use std::sync::OnceLock;

use safetensors::{Dtype, SafeTensors};
use serde_json::Value;

/// One oracle's fixture directory, read once.
pub(crate) struct Fixture {
    dir: &'static str,
    bytes: OnceLock<Vec<u8>>,
    meta: OnceLock<Value>,
}

/// `tests/fixtures/kernel_refs/`.
pub(crate) static KERNEL_REFS: Fixture = Fixture::new("kernel_refs");
/// `tests/fixtures/lstm_refs/`.
pub(crate) static LSTM_REFS: Fixture = Fixture::new("lstm_refs");

impl Fixture {
    const fn new(dir: &'static str) -> Self {
        Self {
            dir,
            bytes: OnceLock::new(),
            meta: OnceLock::new(),
        }
    }

    fn path(&self) -> PathBuf {
        PathBuf::from(env!("CARGO_MANIFEST_DIR"))
            .join("tests/fixtures")
            .join(self.dir)
    }

    fn bytes(&self) -> &[u8] {
        self.bytes
            .get_or_init(|| std::fs::read(self.path().join("refs.safetensors")).unwrap())
    }

    /// The parameters of `case`.
    pub(crate) fn case(&self, name: &str) -> Value {
        let meta = self.meta.get_or_init(|| {
            serde_json::from_str(&std::fs::read_to_string(self.path().join("refs.json")).unwrap())
                .unwrap()
        });
        meta["cases"][name].clone()
    }

    fn raw(&self, name: &str, dtype: Dtype) -> Vec<[u8; 4]> {
        let tensors = SafeTensors::deserialize(self.bytes()).unwrap();
        let view = tensors
            .tensor(name)
            .unwrap_or_else(|_| panic!("fixture tensor {}/{name} is missing", self.dir));
        assert_eq!(view.dtype(), dtype, "{name}");
        view.data()
            .chunks_exact(4)
            .map(|c| [c[0], c[1], c[2], c[3]])
            .collect()
    }

    /// An F32 tensor, flattened.
    pub(crate) fn f32s(&self, name: &str) -> Vec<f32> {
        self.raw(name, Dtype::F32)
            .into_iter()
            .map(f32::from_le_bytes)
            .collect()
    }

    /// An I32 tensor, flattened.
    pub(crate) fn i32s(&self, name: &str) -> Vec<i32> {
        self.raw(name, Dtype::I32)
            .into_iter()
            .map(i32::from_le_bytes)
            .collect()
    }

    /// Whether the fixture has a tensor `name`.
    pub(crate) fn has(&self, name: &str) -> bool {
        SafeTensors::deserialize(self.bytes())
            .unwrap()
            .tensor(name)
            .is_ok()
    }
}

/// The parameters of `case` in `kernel_refs/`.
pub(crate) fn case(name: &str) -> Value {
    KERNEL_REFS.case(name)
}

/// A `usize` parameter.
pub(crate) fn int(case: &Value, key: &str) -> usize {
    usize::try_from(
        case[key]
            .as_u64()
            .unwrap_or_else(|| panic!("{key}: {case}")),
    )
    .unwrap()
}

/// The `lens` parameter.
pub(crate) fn lens(case: &Value) -> Vec<u32> {
    case["lens"]
        .as_array()
        .unwrap()
        .iter()
        .map(|v| u32::try_from(v.as_u64().unwrap()).unwrap())
        .collect()
}

/// An F32 tensor of `kernel_refs/`, flattened.
pub(crate) fn f32s(name: &str) -> Vec<f32> {
    KERNEL_REFS.f32s(name)
}

/// An I32 tensor of `kernel_refs/`, flattened.
pub(crate) fn i32s(name: &str) -> Vec<i32> {
    KERNEL_REFS.i32s(name)
}

/// Whether `kernel_refs/` has a tensor `name`.
pub(crate) fn has(name: &str) -> bool {
    KERNEL_REFS.has(name)
}
