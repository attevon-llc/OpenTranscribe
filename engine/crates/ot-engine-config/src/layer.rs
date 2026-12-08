//! One configuration layer as a figment provider, named so errors say where a value came from.

use figment::providers::{Format, Toml};
use figment::value::{Dict, Map, Value};
use figment::{Error, Metadata, Profile, Provider};

use crate::env::variable_name;
use crate::error::Issue;

/// A named dictionary. Environment layers also rebuild the variable name for a key path.
#[derive(Clone)]
pub(crate) struct Layer {
    name: String,
    dict: Dict,
    env: bool,
    operator: bool,
}

impl Layer {
    /// Parse TOML text into a layer called `name`.
    pub(crate) fn from_toml(name: String, text: &str) -> Result<Self, Issue> {
        let data = Toml::string(text).data().map_err(|e| Issue {
            key_path: String::new(),
            value: String::new(),
            layer: name.clone(),
            message: e.to_string(),
        })?;
        let dict = data.into_values().next().unwrap_or_default();
        Ok(Self {
            name,
            dict,
            env: false,
            operator: false,
        })
    }

    /// The same layer, marked as one the operator writes (the operator file).
    #[must_use]
    pub(crate) fn by_operator(self) -> Self {
        Self {
            operator: true,
            ..self
        }
    }

    /// A layer built from the environment.
    #[must_use]
    pub(crate) fn from_env(dict: Dict) -> Self {
        Self {
            name: "environment".to_owned(),
            dict,
            env: true,
            operator: true,
        }
    }

    /// The layer's name, for the list of sources.
    #[must_use]
    pub(crate) fn name(&self) -> &str {
        &self.name
    }

    /// The dotted path of every value the layer sets that is not a table.
    #[must_use]
    pub(crate) fn leaf_keys(&self) -> Vec<String> {
        fn walk(dict: &Dict, prefix: &str, out: &mut Vec<String>) {
            for (key, value) in dict {
                let path = if prefix.is_empty() {
                    key.clone()
                } else {
                    format!("{prefix}.{key}")
                };
                match value {
                    Value::Dict(_, child) => walk(child, &path, out),
                    _ => out.push(path),
                }
            }
        }
        let mut out = Vec::new();
        walk(&self.dict, "", &mut out);
        out
    }

    /// Whether the operator writes this layer (the operator file or the environment), not the
    /// project (the defaults, a profile, a class).
    #[must_use]
    pub(crate) fn is_operator(&self) -> bool {
        self.operator
    }
}

impl Provider for Layer {
    fn metadata(&self) -> Metadata {
        let meta = Metadata::named(self.name.clone());
        if self.env {
            meta.interpolater(|_, keys| variable_name(keys))
        } else {
            // The default interpolater prefixes the profile (`default.`); a key path is clearer.
            meta.interpolater(|_, keys| keys.join("."))
        }
    }

    fn data(&self) -> Result<Map<Profile, Dict>, Error> {
        Ok(Profile::Default.collect(self.dict.clone()))
    }
}
