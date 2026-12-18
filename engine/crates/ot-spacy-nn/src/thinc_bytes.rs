//! A reader for the bytes `thinc.Model.to_bytes` writes (`thinc/model.py:550-626`).
//!
//! The file is one msgpack map with four aligned lists, one entry per node of `model.walk()`:
//! `nodes` (`{index, name, dims, refs}`), `attrs` (each value is itself msgpack, written by
//! `serialize_attr`), `params` (name to array or nil) and `shims` (empty for spaCy's CPU models).
//! Arrays use srsly's msgpack-numpy encoding: a map with the binary keys `nd`, `type` (the numpy
//! dtype string), `kind`, `shape` and `data` (C-order bytes). Only little-endian `float32`
//! arrays occur in `en_core_web_sm`; anything else is refused rather than converted.

use std::collections::BTreeMap;

use rmpv::Value;

use crate::{Error, Result};

/// One parameter array, `float32`, C order.
#[derive(Clone, Debug, PartialEq)]
pub struct Param {
    /// numpy shape.
    pub shape: Vec<usize>,
    /// Values in C order.
    pub data: Vec<f32>,
}

impl Param {
    /// The array as little-endian bytes, as numpy's `tobytes()` on `<f4` gives them.
    #[must_use]
    pub fn to_le_bytes(&self) -> Vec<u8> {
        self.data.iter().flat_map(|v| v.to_le_bytes()).collect()
    }
}

/// One node of the model tree, in `Model.walk()` order.
#[derive(Clone, Debug, Default)]
pub struct Node {
    /// The node's name, e.g. `hashembed` or `maxout>>layernorm>>dropout`.
    pub name: String,
    /// Dimensions (`nO`, `nI`, `nP`, ...), `None` where unset.
    pub dims: BTreeMap<String, Option<i64>>,
    /// Named references to other nodes, by index.
    pub refs: BTreeMap<String, Option<usize>>,
    /// Attributes, each decoded from its own msgpack bytes.
    pub attrs: BTreeMap<String, Value>,
    /// Parameters; `None` where the node has the name but no value.
    pub params: BTreeMap<String, Option<Param>>,
}

impl Node {
    /// A dimension that must be set.
    ///
    /// # Errors
    /// [`Error::Structure`] when the dimension is missing, unset or negative.
    pub(crate) fn dim(&self, name: &str) -> Result<usize> {
        self.dims
            .get(name)
            .copied()
            .flatten()
            .and_then(|v| usize::try_from(v).ok())
            .ok_or_else(|| Error::Structure(format!("{}: dimension {name} unset", self.name)))
    }

    /// A parameter that must be present, with its expected shape.
    ///
    /// # Errors
    /// [`Error::Structure`] when it is missing or has another shape.
    pub(crate) fn param(&self, name: &str, shape: &[usize]) -> Result<&Param> {
        let param = self
            .params
            .get(name)
            .and_then(Option::as_ref)
            .ok_or_else(|| Error::Structure(format!("{}: parameter {name} missing", self.name)))?;
        if param.shape != shape {
            return Err(Error::Structure(format!(
                "{}: parameter {name} has shape {:?}, expected {shape:?}",
                self.name, param.shape
            )));
        }
        Ok(param)
    }

    /// An integer attribute.
    ///
    /// # Errors
    /// [`Error::Structure`] when it is missing or not an integer.
    pub(crate) fn int_attr(&self, name: &str) -> Result<i64> {
        self.attrs
            .get(name)
            .and_then(Value::as_i64)
            .ok_or_else(|| Error::Structure(format!("{}: attribute {name} missing", self.name)))
    }
}

/// A whole thinc model, its nodes in `Model.walk()` order.
#[derive(Clone, Debug, Default)]
pub struct ThincModel {
    /// The nodes.
    pub nodes: Vec<Node>,
}

impl ThincModel {
    /// Reads `Model.to_bytes()` output.
    ///
    /// # Errors
    /// [`Error::ModelBytes`] when the bytes are not that layout.
    pub fn from_bytes(bytes: &[u8]) -> Result<Self> {
        let root = decode(bytes)?;
        let map = as_map(&root, "root")?;
        let nodes = list(map, "nodes")?;
        let attrs = list(map, "attrs")?;
        let params = list(map, "params")?;
        let shims = list(map, "shims")?;
        if attrs.len() != nodes.len() || params.len() != nodes.len() || shims.len() != nodes.len() {
            return Err(Error::ModelBytes("node lists are not aligned".into()));
        }
        let mut out = Vec::with_capacity(nodes.len());
        for (i, ((node, attr), param)) in nodes.iter().zip(attrs).zip(params).enumerate() {
            if shims
                .get(i)
                .and_then(Value::as_array)
                .is_some_and(|s| !s.is_empty())
            {
                return Err(Error::ModelBytes(format!("node {i} has shims")));
            }
            out.push(read_node(node, attr, param)?);
        }
        Ok(Self { nodes: out })
    }

    /// The nodes with this exact name, in walk order.
    pub(crate) fn named<'a>(&'a self, name: &'a str) -> impl Iterator<Item = &'a Node> + 'a {
        self.nodes.iter().filter(move |n| n.name == name)
    }
}

fn decode(bytes: &[u8]) -> Result<Value> {
    let mut reader = bytes;
    let value =
        rmpv::decode::read_value(&mut reader).map_err(|e| Error::ModelBytes(e.to_string()))?;
    if !reader.is_empty() {
        return Err(Error::ModelBytes(format!(
            "{} trailing bytes",
            reader.len()
        )));
    }
    Ok(value)
}

/// Looks a key up in a msgpack map whose keys may be `str` or `bin` (srsly writes both).
pub(crate) fn get<'a>(map: &'a [(Value, Value)], key: &str) -> Option<&'a Value> {
    map.iter().find_map(|(k, v)| {
        let matches = match k {
            Value::String(s) => s.as_str() == Some(key),
            Value::Binary(b) => b.as_slice() == key.as_bytes(),
            _ => false,
        };
        matches.then_some(v)
    })
}

pub(crate) fn as_map<'a>(value: &'a Value, what: &str) -> Result<&'a [(Value, Value)]> {
    value
        .as_map()
        .map(Vec::as_slice)
        .ok_or_else(|| Error::ModelBytes(format!("{what} is not a map")))
}

fn list<'a>(map: &'a [(Value, Value)], key: &str) -> Result<&'a [Value]> {
    get(map, key)
        .and_then(Value::as_array)
        .map(Vec::as_slice)
        .ok_or_else(|| Error::ModelBytes(format!("{key} is missing or not a list")))
}

fn key_str(key: &Value) -> Result<String> {
    match key {
        Value::String(s) => s
            .as_str()
            .map(str::to_owned)
            .ok_or_else(|| Error::ModelBytes("non-UTF-8 key".into())),
        Value::Binary(b) => {
            String::from_utf8(b.clone()).map_err(|_| Error::ModelBytes("non-UTF-8 key".into()))
        }
        _ => Err(Error::ModelBytes("key is not a string".into())),
    }
}

fn read_node(node: &Value, attrs: &Value, params: &Value) -> Result<Node> {
    let map = as_map(node, "node")?;
    let name = get(map, "name")
        .and_then(Value::as_str)
        .ok_or_else(|| Error::ModelBytes("node without a name".into()))?
        .to_owned();
    let mut out = Node {
        name,
        ..Node::default()
    };
    if let Some(dims) = get(map, "dims") {
        for (k, v) in as_map(dims, "dims")? {
            out.dims.insert(key_str(k)?, v.as_i64());
        }
    }
    if let Some(refs) = get(map, "refs") {
        for (k, v) in as_map(refs, "refs")? {
            let index = v.as_u64().and_then(|i| usize::try_from(i).ok());
            out.refs.insert(key_str(k)?, index);
        }
    }
    for (k, v) in as_map(attrs, "attrs")? {
        let raw = v
            .as_slice()
            .ok_or_else(|| Error::ModelBytes(format!("{}: attribute is not bytes", out.name)))?;
        out.attrs.insert(key_str(k)?, decode(raw)?);
    }
    for (k, v) in as_map(params, "params")? {
        let param = if v.is_nil() {
            None
        } else {
            Some(read_array(v)?)
        };
        out.params.insert(key_str(k)?, param);
    }
    Ok(out)
}

fn read_array(value: &Value) -> Result<Param> {
    let map = as_map(value, "array")?;
    if get(map, "nd").and_then(Value::as_bool) != Some(true) {
        return Err(Error::ModelBytes("parameter is not a numpy array".into()));
    }
    let dtype = get(map, "type").and_then(|v| match v {
        Value::String(s) => s.as_str().map(str::to_owned),
        Value::Binary(b) => String::from_utf8(b.clone()).ok(),
        _ => None,
    });
    if dtype.as_deref() != Some("<f4") {
        return Err(Error::ModelBytes(format!(
            "array dtype {dtype:?} is not <f4"
        )));
    }
    let shape = get(map, "shape")
        .and_then(Value::as_array)
        .ok_or_else(|| Error::ModelBytes("array without a shape".into()))?
        .iter()
        .map(|d| d.as_u64().and_then(|d| usize::try_from(d).ok()))
        .collect::<Option<Vec<_>>>()
        .ok_or_else(|| Error::ModelBytes("array shape is not unsigned".into()))?;
    let data = get(map, "data")
        .and_then(Value::as_slice)
        .ok_or_else(|| Error::ModelBytes("array without data".into()))?;
    let count: usize = shape.iter().product();
    if data.len() != count * 4 {
        return Err(Error::ModelBytes(format!(
            "array of shape {shape:?} has {} bytes",
            data.len()
        )));
    }
    let data = data
        .chunks_exact(4)
        .map(|c| f32::from_le_bytes([c[0], c[1], c[2], c[3]]))
        .collect();
    Ok(Param { shape, data })
}
