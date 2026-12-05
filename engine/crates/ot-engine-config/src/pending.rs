//! Finding the values that still wait for a measurement row.

use crate::schema::EngineConfig;

/// A key whose value is `{ pending = "<row>" }`.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct PendingField {
    /// Dotted key path.
    pub key_path: String,
    /// The measurement row it waits for.
    pub row: String,
    /// The layer that wrote the marker.
    pub layer: String,
}

/// Every pending value of the effective configuration, in key order.
pub(crate) fn pending_fields(
    config: &EngineConfig,
    origin: &dyn Fn(&str) -> String,
) -> Vec<PendingField> {
    let mut found = Vec::new();
    if let Ok(value) = toml::Value::try_from(config) {
        walk(&value, &mut Vec::new(), &mut |key_path, row| {
            found.push(PendingField {
                layer: origin(&key_path),
                key_path,
                row,
            });
        });
    }
    found
}

fn walk(value: &toml::Value, path: &mut Vec<String>, found: &mut dyn FnMut(String, String)) {
    let toml::Value::Table(table) = value else {
        return;
    };
    if let (1, Some(toml::Value::String(row))) = (table.len(), table.get("pending")) {
        found(path.join("."), row.clone());
        return;
    }
    for (key, child) in table {
        path.push(key.clone());
        walk(child, path, found);
        path.pop();
    }
}
