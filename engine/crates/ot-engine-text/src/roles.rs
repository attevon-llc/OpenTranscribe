//! Roles: which `Text` capabilities one engine process serves.
//!
//! The owner's deployment rule (full-pipeline plan section 10.1): every capability runs both
//! **all in one** engine process on a single GPU and **as a separately scaled role** in the
//! cloud, from the same binary. A role is one capability, named by its contract feature
//! (`text.embed`, ...). `text.roles = ["all"]` serves every capability the build has a backend
//! for (the single-host shape); `text.roles = ["text.embed"]` serves only embeddings (an
//! embedder service scaled on its own). A role that is listed by name but has no backend is a
//! deployment error the engine reports as not ready, never a silent gap.

use std::collections::BTreeSet;
use std::fmt;

use ot_engine_config::TextRole;

/// One `Text` capability.
#[derive(Debug, Clone, Copy, PartialEq, Eq, PartialOrd, Ord, Hash)]
pub enum Role {
    /// Sequence classification (toxicity): `Text.Classify`.
    Classify,
    /// Cross-encoder reranking: `Text.Rerank`.
    Rerank,
    /// Sentence embeddings: `Text.EmbedText` and `POST /v1/embeddings`.
    Embed,
    /// Span NER (GLiNER): `Text.Ner`.
    Ner,
    /// Presidio-compatible PII: `Text.DetectPii`.
    Pii,
    /// Sentence splitting: `Text.Sentences`.
    Sentences,
    /// Snowball stems, stopword lists and word tokens: `Text.Stem`, `Text.Stopwords`,
    /// `Text.WordTokens`.
    Lexical,
}

impl Role {
    /// Every role, in contract order.
    pub const ALL: [Self; 7] = [
        Self::Classify,
        Self::Rerank,
        Self::Embed,
        Self::Ner,
        Self::Pii,
        Self::Sentences,
        Self::Lexical,
    ];

    /// The contract feature that advertises this role (`ot_engine_proto::FEATURES`).
    #[must_use]
    pub const fn feature(self) -> &'static str {
        match self {
            Self::Classify => "text.classify",
            Self::Rerank => "text.rerank",
            Self::Embed => "text.embed",
            Self::Ner => "text.ner",
            Self::Pii => "text.pii",
            Self::Sentences => "text.sentences",
            Self::Lexical => "text.lexical",
        }
    }

    const fn from_config(role: TextRole) -> Option<Self> {
        match role {
            TextRole::All => None,
            TextRole::Classify => Some(Self::Classify),
            TextRole::Rerank => Some(Self::Rerank),
            TextRole::Embed => Some(Self::Embed),
            TextRole::Ner => Some(Self::Ner),
            TextRole::Pii => Some(Self::Pii),
            TextRole::Sentences => Some(Self::Sentences),
            TextRole::Lexical => Some(Self::Lexical),
        }
    }
}

impl fmt::Display for Role {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(self.feature())
    }
}

/// What `text.roles` asks for.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum RoleSelection {
    /// Every role the build has a backend for (the all-in-one shape).
    All,
    /// Exactly these roles; each must have a backend (the separately scaled shape). Empty: no
    /// `Text` service at all.
    Only(BTreeSet<Role>),
}

/// Roles listed by name that the build has no backend for.
#[derive(Debug, Clone, PartialEq, Eq, thiserror::Error)]
#[error("text.roles lists {} but this engine has no backend for it", names(.0))]
pub struct MissingRoles(pub BTreeSet<Role>);

fn names(roles: &BTreeSet<Role>) -> String {
    roles
        .iter()
        .map(|r| r.feature())
        .collect::<Vec<_>>()
        .join(", ")
}

impl RoleSelection {
    /// The selection a validated `text.roles` value describes (`all` is listed alone; the
    /// config crate refuses it beside a named role).
    #[must_use]
    pub fn from_config(roles: &[TextRole]) -> Self {
        if roles.contains(&TextRole::All) {
            return Self::All;
        }
        Self::Only(roles.iter().filter_map(|r| Role::from_config(*r)).collect())
    }

    /// Whether `role` should be loaded at all: a backend factory asks this before it loads a
    /// model, so a role that is not served costs no memory.
    #[must_use]
    pub fn wants(&self, role: Role) -> bool {
        match self {
            Self::All => true,
            Self::Only(roles) => roles.contains(&role),
        }
    }

    /// The roles to serve, given the roles the build has backends for.
    ///
    /// # Errors
    ///
    /// [`MissingRoles`] when a role listed by name has no backend.
    pub fn resolve(&self, available: &BTreeSet<Role>) -> Result<BTreeSet<Role>, MissingRoles> {
        match self {
            Self::All => Ok(available.clone()),
            Self::Only(roles) => {
                let missing: BTreeSet<Role> = roles.difference(available).copied().collect();
                if missing.is_empty() {
                    Ok(roles.clone())
                } else {
                    Err(MissingRoles(missing))
                }
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn set(roles: &[Role]) -> BTreeSet<Role> {
        roles.iter().copied().collect()
    }

    #[test]
    fn all_serves_whatever_has_a_backend() {
        let available = set(&[Role::Embed, Role::Rerank]);
        let sel = RoleSelection::from_config(&[TextRole::All]);
        assert_eq!(sel.resolve(&available), Ok(available.clone()));
        assert!(sel.wants(Role::Pii));
    }

    #[test]
    fn a_named_role_serves_only_that_role() {
        let sel = RoleSelection::from_config(&[TextRole::Embed]);
        let available = set(&Role::ALL);
        assert_eq!(sel.resolve(&available), Ok(set(&[Role::Embed])));
        assert!(sel.wants(Role::Embed));
        assert!(!sel.wants(Role::Classify));
    }

    #[test]
    fn a_named_role_without_a_backend_is_an_error_naming_it() {
        let sel = RoleSelection::from_config(&[TextRole::Embed, TextRole::Pii]);
        let e = sel.resolve(&set(&[Role::Embed])).unwrap_err();
        assert_eq!(e.0, set(&[Role::Pii]));
        assert!(e.to_string().contains("text.pii"), "{e}");
    }

    #[test]
    fn no_roles_serve_nothing() {
        let sel = RoleSelection::from_config(&[]);
        assert_eq!(sel.resolve(&set(&Role::ALL)), Ok(BTreeSet::new()));
    }
}
