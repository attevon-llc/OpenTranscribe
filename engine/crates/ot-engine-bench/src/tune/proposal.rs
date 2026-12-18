//! The proposed profile: the starting profile's file with the tuned values written into it.
//!
//! The values come from the typed configuration, never from text, so an unknown key cannot be
//! written; `toml_edit` keeps the rest of the file (its measurement comments, its layout) as it
//! was. A changed key's old comment, which described the superseded measurement, is replaced by
//! one line naming the tuning run. The caller checks the result with the engine's own
//! `check_file`, which is what `ot-engine config check` runs.
//!
//! Docs: <https://docs.rs/toml_edit/0.25.21/toml_edit/> (`DocumentMut`, `TableLike`, `KeyMut`).

use ot_engine_config::EngineConfig;
use toml_edit::{DocumentMut, Item, Table, TableLike};

/// A key that changed: its path and the new value.
#[derive(Debug, Clone, PartialEq)]
pub(crate) struct Change {
    /// Dotted-path segments from the document root.
    pub path: Vec<String>,
    /// The new value.
    pub value: toml::Value,
    /// The old value, if the key had one.
    pub was: Option<toml::Value>,
}

impl Change {
    /// The dotted path.
    #[must_use]
    pub(crate) fn key(&self) -> String {
        self.path.join(".")
    }
}

/// Why a proposal could not be made.
#[derive(Debug, thiserror::Error)]
pub(crate) enum ProposalError {
    /// The starting profile's text is not TOML.
    #[error("starting profile: {0}")]
    Parse(#[from] toml_edit::TomlError),
    /// A configuration did not convert to TOML values.
    #[error("configuration to TOML: {0}")]
    Convert(#[from] toml::ser::Error),
    /// A key on the path to a change is a value, not a table.
    #[error("{0} is not a table in the starting profile")]
    NotATable(String),
}

/// Every leaf that differs between two configurations.
///
/// # Errors
///
/// [`ProposalError::Convert`] if a configuration does not serialise.
pub(crate) fn changes(
    from: &EngineConfig,
    to: &EngineConfig,
) -> Result<Vec<Change>, ProposalError> {
    let mut out = Vec::new();
    diff(
        &mut Vec::new(),
        Some(&toml::Value::try_from(from)?),
        &toml::Value::try_from(to)?,
        &mut out,
    );
    Ok(out)
}

fn diff(
    path: &mut Vec<String>,
    from: Option<&toml::Value>,
    to: &toml::Value,
    out: &mut Vec<Change>,
) {
    if from == Some(to) {
        return;
    }
    if let (Some(toml::Value::Table(a)), toml::Value::Table(b)) = (from, to) {
        for (key, value) in b {
            path.push(key.clone());
            diff(path, a.get(key), value, out);
            path.pop();
        }
        return;
    }
    out.push(Change {
        path: path.clone(),
        value: to.clone(),
        was: from.cloned(),
    });
}

/// `profile_text` with every change written in. `note` is the comment placed above each changed
/// key (without the `# `).
///
/// # Errors
///
/// [`ProposalError`] if the text is not TOML or a change cannot be placed.
pub(crate) fn apply(
    profile_text: &str,
    changes: &[Change],
    note: &dyn Fn(&Change) -> String,
) -> Result<String, ProposalError> {
    let mut doc: DocumentMut = profile_text.parse()?;
    for change in changes {
        place(&mut doc, change, &note(change))?;
    }
    Ok(doc.to_string())
}

fn place(doc: &mut DocumentMut, change: &Change, note: &str) -> Result<(), ProposalError> {
    let (last, parents) = change
        .path
        .split_last()
        .ok_or_else(|| ProposalError::NotATable(String::new()))?;
    let mut table: &mut dyn TableLike = doc.as_table_mut();
    for (depth, segment) in parents.iter().enumerate() {
        if table.get(segment).is_none() {
            let mut fresh = Table::new();
            fresh.set_implicit(true);
            table.insert(segment, Item::Table(fresh));
        }
        table = table
            .get_mut(segment)
            .and_then(Item::as_table_like_mut)
            .ok_or_else(|| ProposalError::NotATable(change.path[..=depth].join(".")))?;
    }
    table.insert(last, item(&change.value)?);
    if let Some(mut key) = table.key_mut(last) {
        key.leaf_decor_mut().set_prefix(format!("# {note}\n"));
    }
    Ok(())
}

/// A TOML value as a `toml_edit` item, through its own text form.
fn item(value: &toml::Value) -> Result<Item, ProposalError> {
    let wrapper = toml::Table::from_iter([("v".to_owned(), value.clone())]);
    let mut doc: DocumentMut = toml::to_string(&wrapper)?.parse()?;
    Ok(doc.remove("v").unwrap_or_default())
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::tune::testing::base_config;
    use ot_engine_config::Resolvable;

    #[test]
    fn only_the_changed_leaves_are_listed() {
        let from = base_config();
        let mut to = from.clone();
        to.models.whisper_large_v3_turbo.batching.max_batch = Resolvable::Value(24);
        to.gpu.vram_budget_mb = Resolvable::Value(4096);
        let keys: Vec<String> = changes(&from, &to)
            .unwrap()
            .iter()
            .map(Change::key)
            .collect();
        assert_eq!(
            keys,
            [
                "gpu.vram_budget_mb",
                "models.whisper-large-v3-turbo.batching.max_batch"
            ]
        );
    }

    #[test]
    fn a_change_replaces_the_value_and_the_stale_comment_and_keeps_the_rest() {
        let text = "# header\n[models.whisper-large-v3-turbo.batching]\n# old measurement\nmax_batch = 12\nmax_queue_delay_us = 0\n";
        let change = Change {
            path: ["models", "whisper-large-v3-turbo", "batching", "max_batch"]
                .map(String::from)
                .to_vec(),
            value: toml::Value::Integer(24),
            was: Some(toml::Value::Integer(12)),
        };
        let out = apply(text, &[change], &|c| format!("tuned {}", c.key())).unwrap();
        assert!(out.starts_with("# header\n"), "{out}");
        assert!(!out.contains("old measurement"), "{out}");
        assert!(
            out.contains(
                "# tuned models.whisper-large-v3-turbo.batching.max_batch\nmax_batch = 24\n"
            ),
            "{out}"
        );
        assert!(out.contains("max_queue_delay_us = 0"), "{out}");
    }

    #[test]
    fn a_key_in_a_table_the_profile_lacks_creates_the_table() {
        let change = Change {
            path: ["models", "parakeet-tdt-0_6b-v3", "batching", "max_batch"]
                .map(String::from)
                .to_vec(),
            value: toml::Value::Integer(16),
            was: None,
        };
        let out = apply("[gpu]\nkernel_tier = \"sm86\"\n", &[change], &|_| {
            "n".into()
        })
        .unwrap();
        let parsed: toml::Table = out.parse().unwrap();
        assert_eq!(
            parsed["models"]["parakeet-tdt-0_6b-v3"]["batching"]["max_batch"],
            toml::Value::Integer(16)
        );
    }

    #[test]
    fn a_path_through_a_value_is_refused() {
        let change = Change {
            path: ["gpu", "kernel_tier", "x"].map(String::from).to_vec(),
            value: toml::Value::Integer(1),
            was: None,
        };
        assert!(matches!(
            apply("[gpu]\nkernel_tier = \"sm86\"\n", &[change], &|_| {
                String::new()
            }),
            Err(ProposalError::NotATable(_))
        ));
    }
}
