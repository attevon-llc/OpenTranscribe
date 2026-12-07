//! Open Inference Protocol v2 tensors: the data types, the element-count rule, and the two wire
//! forms (the REST JSON `data` array and the gRPC `InferTensorContents` / raw bytes).
//!
//! Rules from the specification (`required_api.md`, "Tensor Data" and "Tensor Data Types"):
//! - data is row-major; JSON may nest it in the tensor's shape or give it flat;
//! - the element count is the product of the shape, which has no variable (-1) dimension in a
//!   request;
//! - FP16 and BF16 have no JSON or typed-contents form; this engine serves no model that takes
//!   them, so they are refused rather than decoded;
//! - raw gRPC contents are little-endian with no padding; a raw BYTES element is a 4-byte
//!   little-endian length followed by the bytes (Triton's binary tensor layout, the one the
//!   standard clients send).
//!
//! Docs: <https://github.com/kserve/kserve/blob/master/docs/predict-api/v2/required_api.md#tensor-data>,
//! <https://github.com/triton-inference-server/server/blob/main/docs/protocol/extension_binary_data.md>.

use ot_engine_proto::inference as pb;
use serde_json::Value;

/// A tensor element type, by its protocol name.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Datatype {
    /// `BOOL`.
    Bool,
    /// `UINT8`.
    Uint8,
    /// `UINT16`.
    Uint16,
    /// `UINT32`.
    Uint32,
    /// `UINT64`.
    Uint64,
    /// `INT8`.
    Int8,
    /// `INT16`.
    Int16,
    /// `INT32`.
    Int32,
    /// `INT64`.
    Int64,
    /// `FP16` (refused: no model takes it).
    Fp16,
    /// `FP32`.
    Fp32,
    /// `FP64`.
    Fp64,
    /// `BYTES`.
    Bytes,
    /// `BF16` (refused: no model takes it).
    Bf16,
}

const NAMES: [(Datatype, &str); 14] = [
    (Datatype::Bool, "BOOL"),
    (Datatype::Uint8, "UINT8"),
    (Datatype::Uint16, "UINT16"),
    (Datatype::Uint32, "UINT32"),
    (Datatype::Uint64, "UINT64"),
    (Datatype::Int8, "INT8"),
    (Datatype::Int16, "INT16"),
    (Datatype::Int32, "INT32"),
    (Datatype::Int64, "INT64"),
    (Datatype::Fp16, "FP16"),
    (Datatype::Fp32, "FP32"),
    (Datatype::Fp64, "FP64"),
    (Datatype::Bytes, "BYTES"),
    (Datatype::Bf16, "BF16"),
];

impl Datatype {
    /// The protocol name (`FP32`).
    #[must_use]
    pub fn name(self) -> &'static str {
        NAMES
            .iter()
            .find(|(d, _)| *d == self)
            .map_or("BYTES", |(_, n)| n)
    }

    /// The type a protocol name names; names are case-sensitive.
    #[must_use]
    pub fn parse(name: &str) -> Option<Self> {
        NAMES.iter().find(|(_, n)| *n == name).map(|(d, _)| *d)
    }

    /// Bytes per element of the raw form; `None` for `BYTES`.
    const fn width(self) -> Option<usize> {
        match self {
            Self::Bool | Self::Uint8 | Self::Int8 => Some(1),
            Self::Uint16 | Self::Int16 | Self::Fp16 | Self::Bf16 => Some(2),
            Self::Uint32 | Self::Int32 | Self::Fp32 => Some(4),
            Self::Uint64 | Self::Int64 | Self::Fp64 => Some(8),
            Self::Bytes => None,
        }
    }

    /// The inclusive range of a signed or unsigned integer type.
    const fn int_range(self) -> Option<(i128, i128)> {
        match self {
            Self::Uint8 => Some((0, u8::MAX as i128)),
            Self::Uint16 => Some((0, u16::MAX as i128)),
            Self::Uint32 => Some((0, u32::MAX as i128)),
            Self::Uint64 => Some((0, u64::MAX as i128)),
            Self::Int8 => Some((i8::MIN as i128, i8::MAX as i128)),
            Self::Int16 => Some((i16::MIN as i128, i16::MAX as i128)),
            Self::Int32 => Some((i32::MIN as i128, i32::MAX as i128)),
            Self::Int64 => Some((i64::MIN as i128, i64::MAX as i128)),
            _ => None,
        }
    }
}

/// The elements of a tensor, flattened in row-major order.
#[derive(Debug, Clone, PartialEq)]
pub enum Data {
    /// `BOOL`.
    Bool(Vec<bool>),
    /// Every signed and unsigned integer type, range-checked against its own.
    Int(Vec<i128>),
    /// `FP32`.
    Fp32(Vec<f32>),
    /// `FP64`.
    Fp64(Vec<f64>),
    /// `BYTES`.
    Bytes(Vec<Vec<u8>>),
}

impl Data {
    /// The number of elements.
    #[must_use]
    pub fn len(&self) -> usize {
        match self {
            Self::Bool(v) => v.len(),
            Self::Int(v) => v.len(),
            Self::Fp32(v) => v.len(),
            Self::Fp64(v) => v.len(),
            Self::Bytes(v) => v.len(),
        }
    }

    /// No elements.
    #[must_use]
    pub fn is_empty(&self) -> bool {
        self.len() == 0
    }
}

/// A named tensor.
#[derive(Debug, Clone, PartialEq)]
pub struct Tensor {
    /// Its name.
    pub name: String,
    /// Its element type.
    pub datatype: Datatype,
    /// Its shape.
    pub shape: Vec<i64>,
    /// Its elements.
    pub data: Data,
}

/// The number of elements a request shape holds.
///
/// # Errors
///
/// A negative dimension, or a product that overflows.
pub fn element_count(shape: &[i64]) -> Result<usize, String> {
    shape.iter().try_fold(1_usize, |n, &d| {
        let d =
            usize::try_from(d).map_err(|_| format!("shape {shape:?} has a negative dimension"))?;
        n.checked_mul(d)
            .ok_or_else(|| format!("shape {shape:?} holds too many elements"))
    })
}

impl Tensor {
    /// A tensor whose element count matches its shape.
    ///
    /// # Errors
    ///
    /// The count does not match, or the shape is invalid.
    pub fn new(
        name: String,
        datatype: Datatype,
        shape: Vec<i64>,
        data: Data,
    ) -> Result<Self, String> {
        let want = element_count(&shape)?;
        if data.len() != want {
            return Err(format!(
                "tensor {name:?} of shape {shape:?} needs {want} elements, got {}",
                data.len()
            ));
        }
        Ok(Self {
            name,
            datatype,
            shape,
            data,
        })
    }
}

fn refuse_half(datatype: Datatype) -> Result<(), String> {
    if matches!(datatype, Datatype::Fp16 | Datatype::Bf16) {
        return Err(format!("{} tensors are not served", datatype.name()));
    }
    Ok(())
}

fn int_in_range(datatype: Datatype, v: i128) -> Result<i128, String> {
    match datatype.int_range() {
        Some((lo, hi)) if (lo..=hi).contains(&v) => Ok(v),
        _ => Err(format!("{v} is out of range for {}", datatype.name())),
    }
}

fn flatten<'a>(v: &'a Value, out: &mut Vec<&'a Value>) {
    match v {
        Value::Array(items) => items.iter().for_each(|i| flatten(i, out)),
        other => out.push(other),
    }
}

/// The elements of a JSON `data` array of `datatype`.
///
/// # Errors
///
/// An element that is not of the type, or a type that is refused.
pub fn data_from_json(datatype: Datatype, data: &Value) -> Result<Data, String> {
    refuse_half(datatype)?;
    let mut flat = Vec::new();
    flatten(data, &mut flat);
    let bad = |v: &Value| format!("{v} is not a {} element", datatype.name());
    Ok(match datatype {
        Datatype::Bool => Data::Bool(
            flat.iter()
                .map(|v| v.as_bool().ok_or_else(|| bad(v)))
                .collect::<Result<_, _>>()?,
        ),
        Datatype::Fp32 => Data::Fp32(
            flat.iter()
                .map(|v| {
                    // An FP32 tensor given as JSON numbers is narrowed to f32 by definition.
                    #[expect(clippy::cast_possible_truncation, reason = "FP32 elements are f32")]
                    v.as_f64().map(|f| f as f32).ok_or_else(|| bad(v))
                })
                .collect::<Result<_, _>>()?,
        ),
        Datatype::Fp64 => Data::Fp64(
            flat.iter()
                .map(|v| v.as_f64().ok_or_else(|| bad(v)))
                .collect::<Result<_, _>>()?,
        ),
        Datatype::Bytes => Data::Bytes(
            flat.iter()
                .map(|v| {
                    v.as_str()
                        .map(|s| s.as_bytes().to_vec())
                        .ok_or_else(|| bad(v))
                })
                .collect::<Result<_, _>>()?,
        ),
        _ => Data::Int(
            flat.iter()
                .map(|v| {
                    let n = v
                        .as_i64()
                        .map(i128::from)
                        .or_else(|| v.as_u64().map(i128::from))
                        .ok_or_else(|| bad(v))?;
                    int_in_range(datatype, n)
                })
                .collect::<Result<_, _>>()?,
        ),
    })
}

/// The JSON `data` array of `data`, flat.
#[must_use]
pub fn data_to_json(data: &Data) -> Value {
    match data {
        Data::Bool(v) => Value::from(v.clone()),
        Data::Int(v) => Value::Array(
            v.iter()
                .map(|n| {
                    i64::try_from(*n).map_or_else(
                        |_| u64::try_from(*n).map_or(Value::Null, Value::from),
                        Value::from,
                    )
                })
                .collect(),
        ),
        Data::Fp32(v) => Value::Array(v.iter().map(|f| Value::from(f64::from(*f))).collect()),
        Data::Fp64(v) => Value::from(v.clone()),
        Data::Bytes(v) => Value::Array(
            v.iter()
                .map(|b| Value::from(String::from_utf8_lossy(b).into_owned()))
                .collect(),
        ),
    }
}

/// The elements of typed gRPC `contents` of `datatype`.
///
/// # Errors
///
/// A refused type, or an integer out of its type's range.
pub fn data_from_contents(datatype: Datatype, c: pb::InferTensorContents) -> Result<Data, String> {
    refuse_half(datatype)?;
    Ok(match datatype {
        Datatype::Bool => Data::Bool(c.bool_contents),
        Datatype::Fp32 => Data::Fp32(c.fp32_contents),
        Datatype::Fp64 => Data::Fp64(c.fp64_contents),
        Datatype::Bytes => Data::Bytes(c.bytes_contents),
        Datatype::Int8 | Datatype::Int16 | Datatype::Int32 => Data::Int(
            c.int_contents
                .into_iter()
                .map(|v| int_in_range(datatype, i128::from(v)))
                .collect::<Result<_, _>>()?,
        ),
        Datatype::Int64 => Data::Int(c.int64_contents.into_iter().map(i128::from).collect()),
        Datatype::Uint8 | Datatype::Uint16 | Datatype::Uint32 => Data::Int(
            c.uint_contents
                .into_iter()
                .map(|v| int_in_range(datatype, i128::from(v)))
                .collect::<Result<_, _>>()?,
        ),
        _ => Data::Int(c.uint64_contents.into_iter().map(i128::from).collect()),
    })
}

fn le<const N: usize>(chunk: &[u8]) -> [u8; N] {
    let mut out = [0; N];
    out.copy_from_slice(chunk);
    out
}

/// The elements of a raw gRPC buffer of `datatype`.
///
/// # Errors
///
/// A buffer whose length is not a whole number of elements, or a malformed BYTES element.
pub fn data_from_raw(datatype: Datatype, raw: &[u8]) -> Result<Data, String> {
    refuse_half(datatype)?;
    let Some(width) = datatype.width() else {
        return bytes_from_raw(raw).map(Data::Bytes);
    };
    if !raw.len().is_multiple_of(width) {
        return Err(format!(
            "{} raw contents of {} bytes are not whole elements",
            datatype.name(),
            raw.len()
        ));
    }
    let chunks = raw.chunks_exact(width);
    Ok(match datatype {
        Datatype::Bool => Data::Bool(chunks.map(|c| c[0] != 0).collect()),
        Datatype::Fp32 => Data::Fp32(chunks.map(|c| f32::from_le_bytes(le(c))).collect()),
        Datatype::Fp64 => Data::Fp64(chunks.map(|c| f64::from_le_bytes(le(c))).collect()),
        Datatype::Uint8 => Data::Int(chunks.map(|c| i128::from(c[0])).collect()),
        Datatype::Uint16 => Data::Int(
            chunks
                .map(|c| i128::from(u16::from_le_bytes(le(c))))
                .collect(),
        ),
        Datatype::Uint32 => Data::Int(
            chunks
                .map(|c| i128::from(u32::from_le_bytes(le(c))))
                .collect(),
        ),
        Datatype::Uint64 => Data::Int(
            chunks
                .map(|c| i128::from(u64::from_le_bytes(le(c))))
                .collect(),
        ),
        Datatype::Int8 => Data::Int(
            chunks
                .map(|c| i128::from(i8::from_le_bytes(le(c))))
                .collect(),
        ),
        Datatype::Int16 => Data::Int(
            chunks
                .map(|c| i128::from(i16::from_le_bytes(le(c))))
                .collect(),
        ),
        Datatype::Int32 => Data::Int(
            chunks
                .map(|c| i128::from(i32::from_le_bytes(le(c))))
                .collect(),
        ),
        _ => Data::Int(
            chunks
                .map(|c| i128::from(i64::from_le_bytes(le(c))))
                .collect(),
        ),
    })
}

fn bytes_from_raw(mut raw: &[u8]) -> Result<Vec<Vec<u8>>, String> {
    let mut out = Vec::new();
    while !raw.is_empty() {
        let (len, rest) = raw
            .split_first_chunk::<4>()
            .ok_or("a raw BYTES element has a truncated length prefix")?;
        let len = usize::try_from(u32::from_le_bytes(*len))
            .map_err(|_| "a raw BYTES element is too long".to_owned())?;
        if rest.len() < len {
            return Err("a raw BYTES element is longer than its buffer".into());
        }
        let (item, tail) = rest.split_at(len);
        out.push(item.to_vec());
        raw = tail;
    }
    Ok(out)
}

/// The typed gRPC `contents` of `data`.
#[must_use]
pub fn data_to_contents(datatype: Datatype, data: &Data) -> pb::InferTensorContents {
    let mut c = pb::InferTensorContents::default();
    match data {
        Data::Bool(v) => c.bool_contents.clone_from(v),
        Data::Fp32(v) => c.fp32_contents.clone_from(v),
        Data::Fp64(v) => c.fp64_contents.clone_from(v),
        Data::Bytes(v) => c.bytes_contents.clone_from(v),
        Data::Int(v) => match datatype {
            Datatype::Int64 => {
                c.int64_contents = v.iter().filter_map(|n| i64::try_from(*n).ok()).collect();
            }
            Datatype::Uint64 => {
                c.uint64_contents = v.iter().filter_map(|n| u64::try_from(*n).ok()).collect();
            }
            Datatype::Uint8 | Datatype::Uint16 | Datatype::Uint32 => {
                c.uint_contents = v.iter().filter_map(|n| u32::try_from(*n).ok()).collect();
            }
            _ => c.int_contents = v.iter().filter_map(|n| i32::try_from(*n).ok()).collect(),
        },
    }
    c
}

#[cfg(test)]
mod tests {
    use serde_json::json;

    use super::*;

    #[test]
    fn every_protocol_name_round_trips_and_names_are_case_sensitive() {
        for (d, n) in NAMES {
            assert_eq!(Datatype::parse(n), Some(d));
            assert_eq!(d.name(), n);
        }
        assert_eq!(Datatype::parse("fp32"), None);
    }

    #[test]
    fn json_data_may_be_nested_or_flat() {
        let nested = data_from_json(Datatype::Uint32, &json!([[1, 2], [4, 5]])).unwrap();
        let flat = data_from_json(Datatype::Uint32, &json!([1, 2, 4, 5])).unwrap();
        assert_eq!(nested, flat);
        assert!(Tensor::new("x".into(), Datatype::Uint32, vec![2, 2], flat).is_ok());
    }

    #[test]
    fn a_count_that_does_not_match_the_shape_is_refused() {
        let data = data_from_json(Datatype::Fp32, &json!([1.0, 2.0, 3.0])).unwrap();
        let err = Tensor::new("x".into(), Datatype::Fp32, vec![2, 2], data).unwrap_err();
        assert!(err.contains("needs 4 elements, got 3"), "{err}");
        assert!(element_count(&[-1, 3]).is_err());
    }

    #[test]
    fn integers_are_checked_against_their_type() {
        assert!(data_from_json(Datatype::Uint8, &json!([256])).is_err());
        assert!(data_from_json(Datatype::Int8, &json!([-128, 127])).is_ok());
        assert!(data_from_json(Datatype::Bool, &json!([1])).is_err());
    }

    #[test]
    fn half_precision_is_refused_in_every_form() {
        assert!(data_from_json(Datatype::Fp16, &json!([1.0])).is_err());
        assert!(data_from_raw(Datatype::Bf16, &[0, 0]).is_err());
    }

    #[test]
    fn raw_bytes_are_length_prefixed_and_raw_numbers_little_endian() {
        let mut raw = Vec::new();
        for item in ["hi", ""] {
            raw.extend_from_slice(&u32::try_from(item.len()).unwrap().to_le_bytes());
            raw.extend_from_slice(item.as_bytes());
        }
        assert_eq!(
            data_from_raw(Datatype::Bytes, &raw).unwrap(),
            Data::Bytes(vec![b"hi".to_vec(), Vec::new()])
        );
        assert!(data_from_raw(Datatype::Bytes, &[9, 0, 0, 0, 1]).is_err());
        let floats: Vec<u8> = [1.5_f32, -2.0]
            .iter()
            .flat_map(|f| f.to_le_bytes())
            .collect();
        assert_eq!(
            data_from_raw(Datatype::Fp32, &floats).unwrap(),
            Data::Fp32(vec![1.5, -2.0])
        );
        assert!(data_from_raw(Datatype::Fp32, &floats[..5]).is_err());
    }

    #[test]
    fn typed_contents_round_trip() {
        let data = Data::Fp32(vec![0.25, 1.0]);
        let c = data_to_contents(Datatype::Fp32, &data);
        assert_eq!(data_from_contents(Datatype::Fp32, c).unwrap(), data);
        let ints = Data::Int(vec![-3, 7]);
        let c = data_to_contents(Datatype::Int32, &ints);
        assert_eq!(c.int_contents, vec![-3, 7]);
        assert_eq!(data_to_json(&ints), json!([-3, 7]));
    }
}
