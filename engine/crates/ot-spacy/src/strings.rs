//! spaCy's string hashing and `StringStore` (`spacy/strings.pyx`).
//!
//! A string's id is 0 for the empty string, its index in `spacy.symbols.NAMES` when it is one
//! of the 457 reserved symbols (`get_string_id`, `StringStore.add`, `strings.pyx:31-57,216-246`),
//! and otherwise `hash64(utf8, len, 1)`: MurmurHash64A with seed 1 (`strings.pyx:62-68`,
//! `murmurhash/mrmr.pyx` `hash64`). Lexeme attributes are ids, so a word such as `nsubj` or
//! `NOUN` reaches the models as a small symbol id, not a hash.

use std::collections::HashMap;

use crate::Error;
use crate::unicode::tables::{SYMBOL_NAMES, SYMBOLS_BY_NAME};

/// The seed spaCy passes to MurmurHash64A for every string (`hash_utf8`).
pub const HASH_SEED: u64 = 1;

/// `spacy.strings.hash_string`: MurmurHash64A of the UTF-8 bytes, seed 1, no symbol lookup.
/// The tokenizer keys its special cases and cache with this.
pub fn hash_string(s: &str) -> u64 {
    murmur2::murmur64a(s.as_bytes(), HASH_SEED)
}

/// The reserved symbol id of `s`, if it is one of `spacy.symbols.NAMES`.
pub fn symbol_id(s: &str) -> Option<u64> {
    SYMBOLS_BY_NAME
        .binary_search_by(|&(name, _)| name.cmp(s))
        .ok()
        .and_then(|at| SYMBOLS_BY_NAME.get(at))
        .map(|&(_, id)| id)
}

/// `spacy.strings.get_string_id`: 0, a symbol id, or [`hash_string`].
pub fn string_id(s: &str) -> u64 {
    if s.is_empty() {
        0
    } else {
        symbol_id(s).unwrap_or_else(|| hash_string(s))
    }
}

/// The symbol name of a reserved id below the table length.
pub fn symbol_name(id: u64) -> Option<&'static str> {
    usize::try_from(id)
        .ok()
        .and_then(|i| SYMBOL_NAMES.get(i))
        .copied()
}

/// The number of reserved symbols (`len(spacy.symbols.NAMES)`).
pub fn symbol_count() -> usize {
    SYMBOL_NAMES.len()
}

/// A `StringStore`: id to string for every string added, symbols answered from the table.
#[derive(Debug, Default, Clone)]
pub struct StringStore {
    map: HashMap<u64, String>,
}

impl StringStore {
    /// Load `vocab/strings.json` (a JSON list) the way `StringStore.from_disk` does: each entry is
    /// added, so symbols, the empty string and duplicates are not stored.
    ///
    /// # Errors
    ///
    /// [`Error::Json`] when the bytes are not a JSON list of strings.
    pub fn from_json(path: &str, bytes: &[u8]) -> Result<Self, Error> {
        let strings: Vec<String> = serde_json::from_slice(bytes).map_err(|source| Error::Json {
            path: path.to_owned(),
            source,
        })?;
        let mut store = Self::default();
        for s in strings {
            store.add(&s);
        }
        Ok(store)
    }

    /// `StringStore.add`: returns the id and remembers the string unless it is a symbol or empty.
    pub fn add(&mut self, s: &str) -> u64 {
        if s.is_empty() {
            return 0;
        }
        if let Some(id) = symbol_id(s) {
            return id;
        }
        let id = hash_string(s);
        self.map.entry(id).or_insert_with(|| s.to_owned());
        id
    }

    /// `len(StringStore)`: the stored strings, symbols excluded.
    pub fn len(&self) -> usize {
        self.map.len()
    }

    /// Whether nothing is stored.
    pub fn is_empty(&self) -> bool {
        self.map.is_empty()
    }

    /// `StringStore[id]`: "" for 0, the symbol name below the symbol count, else a stored string.
    pub fn get(&self, id: u64) -> Option<&str> {
        if id == 0 {
            return Some("");
        }
        symbol_name(id).or_else(|| self.map.get(&id).map(String::as_str))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn symbols_and_hashes() {
        assert_eq!(string_id(""), 0);
        assert_eq!(string_id("ORTH"), 65);
        assert_eq!(symbol_name(65), Some("ORTH"));
        assert_eq!(string_id("apple"), 8_566_208_034_543_834_098);
        assert_eq!(hash_string("apple"), 8_566_208_034_543_834_098);
        assert_ne!(string_id("NOUN"), hash_string("NOUN"));
        let mut store = StringStore::default();
        assert_eq!(store.add("NOUN"), string_id("NOUN"));
        assert!(store.is_empty());
        store.add("apple");
        store.add("apple");
        assert_eq!(store.len(), 1);
        assert_eq!(store.get(string_id("apple")), Some("apple"));
    }
}
