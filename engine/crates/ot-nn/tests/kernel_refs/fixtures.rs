//! The committed PyTorch fixtures: `refs.safetensors` (inputs and outputs per case) and
//! `refs.json` (each case's parameters).

use std::path::PathBuf;
use std::sync::OnceLock;

use safetensors::{Dtype, SafeTensors};
use serde_json::Value;

fn dir() -> PathBuf {
    PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("tests/fixtures/kernel_refs")
}

fn bytes() -> &'static [u8] {
    static BYTES: OnceLock<Vec<u8>> = OnceLock::new();
    BYTES.get_or_init(|| std::fs::read(dir().join("refs.safetensors")).unwrap())
}

/// The parameters of `case`.
pub(crate) fn case(name: &str) -> Value {
    static META: OnceLock<Value> = OnceLock::new();
    let meta = META.get_or_init(|| {
        serde_json::from_str(&std::fs::read_to_string(dir().join("refs.json")).unwrap()).unwrap()
    });
    meta["cases"][name].clone()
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

fn raw(name: &str, dtype: Dtype) -> Vec<[u8; 4]> {
    let tensors = SafeTensors::deserialize(bytes()).unwrap();
    let view = tensors
        .tensor(name)
        .unwrap_or_else(|_| panic!("fixture tensor {name} is missing"));
    assert_eq!(view.dtype(), dtype, "{name}");
    view.data()
        .chunks_exact(4)
        .map(|c| [c[0], c[1], c[2], c[3]])
        .collect()
}

/// An F32 tensor, flattened.
pub(crate) fn f32s(name: &str) -> Vec<f32> {
    raw(name, Dtype::F32)
        .into_iter()
        .map(f32::from_le_bytes)
        .collect()
}

/// An I32 tensor, flattened.
pub(crate) fn i32s(name: &str) -> Vec<i32> {
    raw(name, Dtype::I32)
        .into_iter()
        .map(i32::from_le_bytes)
        .collect()
}

/// Whether the fixture has a tensor `name`.
pub(crate) fn has(name: &str) -> bool {
    SafeTensors::deserialize(bytes())
        .unwrap()
        .tensor(name)
        .is_ok()
}
