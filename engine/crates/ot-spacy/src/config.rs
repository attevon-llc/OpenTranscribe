//! The package's `config.cfg`, read as thinc reads it.
//!
//! thinc's `Config` (`thinc/config.py`, `get_configparser`) is Python `configparser` with
//! case-preserving keys, `[a.b.c]` dotted section names, values parsed as JSON when they are
//! JSON (else kept as the raw string), and `${section:key}` references to another value. No Rust
//! crate implements that dialect; the `configparser` crates stop at the INI layer and the JSON
//! and reference layers are what this file is about, so it is read here, strictly: a line
//! outside the grammar is an error, never skipped. Only whole-value references occur in
//! en_core_web_sm's config; a reference inside a longer string is rejected.

use std::collections::BTreeMap;

use crate::Error;

/// Sections of raw `key = value` strings.
#[derive(Debug, Clone, Default)]
pub struct Config {
    sections: BTreeMap<String, BTreeMap<String, String>>,
}

fn config_error(line: usize, detail: impl Into<String>) -> Error {
    Error::Config {
        line,
        detail: detail.into(),
    }
}

impl Config {
    /// Parse `config.cfg` text.
    ///
    /// # Errors
    ///
    /// [`Error::Config`] for a line that is neither a section header, a `key = value` pair, a
    /// comment nor blank, or a value before the first section.
    pub fn parse(text: &str) -> Result<Self, Error> {
        let mut sections: BTreeMap<String, BTreeMap<String, String>> = BTreeMap::new();
        let mut current: Option<String> = None;
        for (n, raw) in text.lines().enumerate() {
            let line = raw.trim();
            if line.is_empty() || line.starts_with('#') || line.starts_with(';') {
                continue;
            }
            if let Some(name) = line.strip_prefix('[').and_then(|l| l.strip_suffix(']')) {
                sections.entry(name.to_owned()).or_default();
                current = Some(name.to_owned());
                continue;
            }
            let (key, value) = line
                .split_once('=')
                .ok_or_else(|| config_error(n + 1, "expected `key = value`"))?;
            let section = current
                .as_ref()
                .ok_or_else(|| config_error(n + 1, "value outside a section"))?;
            sections
                .entry(section.clone())
                .or_default()
                .insert(key.trim().to_owned(), value.trim().to_owned());
        }
        Ok(Self { sections })
    }

    /// The section names, sorted.
    pub fn sections(&self) -> impl Iterator<Item = &str> {
        self.sections.keys().map(String::as_str)
    }

    /// The raw string of `section` / `key`.
    pub fn raw(&self, section: &str, key: &str) -> Option<&str> {
        self.sections.get(section)?.get(key).map(String::as_str)
    }

    /// The value of `section` / `key`: JSON when it parses as JSON, else a JSON string,
    /// following `${section:key}` references.
    ///
    /// # Errors
    ///
    /// [`Error::Config`] when the key is missing, a reference does not resolve, references
    /// nest more than eight deep, or a reference is embedded in a longer string.
    pub fn value(&self, section: &str, key: &str) -> Result<serde_json::Value, Error> {
        let mut at = (section.to_owned(), key.to_owned());
        for _ in 0..8 {
            let raw = self
                .raw(&at.0, &at.1)
                .ok_or_else(|| config_error(0, format!("no {}:{}", at.0, at.1)))?;
            if let Some(reference) = raw.strip_prefix("${").and_then(|r| r.strip_suffix('}')) {
                let (s, k) = reference
                    .split_once(':')
                    .ok_or_else(|| config_error(0, format!("bad reference {raw}")))?;
                at = (s.to_owned(), k.to_owned());
                continue;
            }
            if raw.contains("${") {
                return Err(config_error(0, format!("embedded reference in {raw}")));
            }
            return Ok(serde_json::from_str(raw)
                .unwrap_or_else(|_| serde_json::Value::String(raw.to_owned())));
        }
        Err(config_error(
            0,
            format!("reference loop at {section}:{key}"),
        ))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn values_references_and_strings() -> Result<(), Error> {
        let cfg = Config::parse(
            "[a]\nx = 5\nname = \"en\"\nraw = spacy.v1\n\n[b.c]\n@arch = \"t.v2\"\nw = ${a:x}\n",
        )?;
        assert_eq!(cfg.value("a", "x")?, serde_json::json!(5));
        assert_eq!(cfg.value("a", "name")?, serde_json::json!("en"));
        assert_eq!(cfg.value("a", "raw")?, serde_json::json!("spacy.v1"));
        assert_eq!(cfg.value("b.c", "w")?, serde_json::json!(5));
        assert_eq!(cfg.value("b.c", "@arch")?, serde_json::json!("t.v2"));
        assert!(Config::parse("x = 1\n").is_err());
        assert!(Config::parse("[a]\njunk\n").is_err());
        Ok(())
    }
}
