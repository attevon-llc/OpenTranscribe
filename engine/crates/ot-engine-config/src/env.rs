//! Environment overrides: `OT_ENGINE__<SECTION>__<KEY>`, nested by the double underscore.

use std::collections::BTreeMap;

use figment::value::{Dict, Value};

use crate::error::Issue;

/// The prefix of every engine variable.
pub(crate) const PREFIX: &str = "OT_ENGINE__";

/// A source of environment variables, so tests never touch the process environment.
pub trait EnvSource {
    /// Every variable as (name, value).
    fn vars(&self) -> Vec<(String, String)>;
}

/// The process environment.
#[derive(Debug, Clone, Copy, Default)]
pub struct ProcessEnv;

impl EnvSource for ProcessEnv {
    fn vars(&self) -> Vec<(String, String)> {
        std::env::vars().collect()
    }
}

/// A fixed set of variables, for tests and tools.
#[derive(Debug, Clone, Default)]
pub struct MapEnv(pub BTreeMap<String, String>);

impl MapEnv {
    /// Build from pairs.
    #[must_use]
    pub fn new<const N: usize>(pairs: [(&str, &str); N]) -> Self {
        Self(
            pairs
                .iter()
                .map(|(k, v)| ((*k).to_owned(), (*v).to_owned()))
                .collect(),
        )
    }
}

impl EnvSource for MapEnv {
    fn vars(&self) -> Vec<(String, String)> {
        self.0.iter().map(|(k, v)| (k.clone(), v.clone())).collect()
    }
}

/// The name shown to an operator for a key path.
#[must_use]
pub(crate) fn variable_name(keys: &[&str]) -> String {
    format!("{PREFIX}{}", keys.join("__").to_uppercase())
}

/// Turn the engine variables into a nested dictionary.
///
/// Values parse the way figment parses them (numbers, booleans, arrays, else a string). A
/// variable that addresses `models` is an issue, never silently ignored: model ids contain
/// characters a variable name cannot hold, so model tables live in the operator file.
pub(crate) fn dict_from_env(env: &dyn EnvSource) -> Result<Dict, Vec<Issue>> {
    let mut vars: Vec<_> = env
        .vars()
        .into_iter()
        .filter(|(k, _)| k.starts_with(PREFIX))
        .collect();
    vars.sort();
    let mut root = Dict::new();
    let mut issues = Vec::new();
    for (name, text) in vars {
        let path: Vec<String> = name[PREFIX.len()..]
            .split("__")
            .map(str::to_lowercase)
            .collect();
        let issue = |message: &str| Issue {
            key_path: path.join("."),
            value: text.clone(),
            layer: format!("environment variable {name}"),
            message: message.to_owned(),
        };
        if path.iter().any(String::is_empty) {
            issues.push(issue(
                "empty path segment; write OT_ENGINE__<SECTION>__<KEY>",
            ));
        } else if path[0] == "models" {
            issues.push(issue(
                "model tables cannot be set from the environment (model ids contain `-` and `.`); \
                 set them in the operator file <models volume>/engine/engine.toml",
            ));
        } else if trips_figment_escape_bug(&text) {
            issues.push(issue(
                "a quoted value with a backslash escape cannot also hold non-ASCII text from the \
                 environment (figment 0.10.19 mis-slices it); set it in the operator file instead",
            ));
        } else {
            let value: Value = text.parse().unwrap_or_else(|never| match never {});
            insert(&mut root, &path, value);
        }
    }
    if issues.is_empty() {
        Ok(root)
    } else {
        Err(issues)
    }
}

/// Whether figment 0.10.19's value parser would mis-slice `text`.
///
/// `figment::value::escape` indexes a quoted string by character count where it needs a byte
/// offset, so a non-ASCII character ahead of a backslash panics, or silently drops text when the
/// offset happens to land on a boundary. The parser reaches that code only through a quoted
/// string, so a value with no `"`, no `\` or only ASCII is safe. The check is deliberately
/// wider than the exact trigger (it ignores order and nesting) to stay independent of the
/// parser's internals; a value it rejects is still expressible in the operator file.
fn trips_figment_escape_bug(text: &str) -> bool {
    text.contains('"') && text.contains('\\') && !text.is_ascii()
}

fn insert(dict: &mut Dict, path: &[String], value: Value) {
    match path {
        [] => {}
        [last] => {
            dict.insert(last.clone(), value);
        }
        [head, rest @ ..] => {
            let slot = dict
                .entry(head.clone())
                .or_insert_with(|| Value::Dict(figment::value::Tag::Default, Dict::new()));
            if !matches!(slot, Value::Dict(..)) {
                *slot = Value::Dict(figment::value::Tag::Default, Dict::new());
            }
            if let Value::Dict(_, inner) = slot {
                insert(inner, rest, value);
            }
        }
    }
}
