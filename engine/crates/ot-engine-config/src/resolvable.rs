//! A value that is either known or waiting for a measurement row.
//!
//! A number that M0 or a later measurement has to supply is never invented in a profile. The
//! profile says `key = { pending = "S1" }` instead; the loader accepts it, `config check`
//! reports it, and `Loaded::pending` lists it so the server can refuse to serve with one.

use std::fmt;
use std::marker::PhantomData;

use serde::de::{self, MapAccess, SeqAccess, Visitor};
use serde::ser::SerializeMap;
use serde::{Deserialize, Deserializer, Serialize, Serializer};

/// A value, or the name of the measurement row that will supply it.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum Resolvable<T> {
    /// The value is known.
    Value(T),
    /// The value is waiting for this row (for example `S1` or `L0-G item 3a`).
    Pending(String),
}

impl<T> Resolvable<T> {
    /// A pending value.
    #[must_use]
    pub fn pending(row: &str) -> Self {
        Self::Pending(row.to_owned())
    }

    /// The value, if it is known.
    #[must_use]
    pub fn value(&self) -> Option<&T> {
        match self {
            Self::Value(v) => Some(v),
            Self::Pending(_) => None,
        }
    }
}

impl<T: Serialize> Serialize for Resolvable<T> {
    fn serialize<S: Serializer>(&self, serializer: S) -> Result<S::Ok, S::Error> {
        match self {
            Self::Value(v) => v.serialize(serializer),
            Self::Pending(row) => {
                let mut map = serializer.serialize_map(Some(1))?;
                map.serialize_entry("pending", row)?;
                map.end()
            }
        }
    }
}

struct ResolvableVisitor<T>(PhantomData<T>);

macro_rules! forward_scalar {
    ($($method:ident($ty:ty) => $de:ident),* $(,)?) => {$(
        fn $method<E: de::Error>(self, v: $ty) -> Result<Self::Value, E> {
            T::deserialize(de::value::$de::<E>::new(v)).map(Resolvable::Value)
        }
    )*};
}

impl<'de, T: Deserialize<'de>> Visitor<'de> for ResolvableVisitor<T> {
    type Value = Resolvable<T>;

    fn expecting(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str("a value, or `{ pending = \"<measurement row>\" }`")
    }

    forward_scalar!(
        visit_bool(bool) => BoolDeserializer,
        visit_i64(i64) => I64Deserializer,
        visit_u64(u64) => U64Deserializer,
        visit_f64(f64) => F64Deserializer,
        visit_str(&str) => StrDeserializer,
    );

    fn visit_seq<A: SeqAccess<'de>>(self, seq: A) -> Result<Self::Value, A::Error> {
        T::deserialize(de::value::SeqAccessDeserializer::new(seq)).map(Resolvable::Value)
    }

    fn visit_map<A: MapAccess<'de>>(self, mut map: A) -> Result<Self::Value, A::Error> {
        let Some(key) = map.next_key::<String>()? else {
            return Err(de::Error::custom(
                "empty table; write `{ pending = \"<row>\" }`",
            ));
        };
        if key != "pending" {
            return Err(de::Error::custom(format!(
                "unknown key `{key}`; the only table form is `{{ pending = \"<row>\" }}`"
            )));
        }
        let row: String = map.next_value()?;
        if let Some(extra) = map.next_key::<String>()? {
            return Err(de::Error::custom(format!(
                "unknown key `{extra}` next to `pending`"
            )));
        }
        Ok(Resolvable::Pending(row))
    }
}

impl<'de, T: Deserialize<'de>> Deserialize<'de> for Resolvable<T> {
    fn deserialize<D: Deserializer<'de>>(deserializer: D) -> Result<Self, D::Error> {
        deserializer.deserialize_any(ResolvableVisitor(PhantomData))
    }
}
