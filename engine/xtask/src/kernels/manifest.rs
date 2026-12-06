//! `kernels/manifest.toml`: the state and the entry points of every kernel area.
//!
//! Hashes are not here: cudakit-build writes them per area (`<area>.manifest` in the project's
//! `manifest_dir`) and checks them, so they have one home. This file holds what cudakit-build has
//! no notion of: whether an area has been built yet (lanes commit source only; the coordinator
//! builds in the pinned image) and the entry points the host relies on.
//!
//! Parsed and edited with `toml_edit`, which keeps comments and layout when `build` flips an
//! area to `built` (<https://docs.rs/toml_edit/0.25.21>).

use std::path::Path;

use toml_edit::{DocumentMut, Item, value};

use super::KernelsError;

/// The manifest, relative to the root.
pub(crate) const PATH: &str = "kernels/manifest.toml";

/// Whether an area's artifacts exist.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(crate) enum State {
    /// Device source only: nothing embedded, the host features must stay off.
    SourceOnly,
    /// PTX, cubins and the tier crates are committed and checked.
    Built,
}

impl State {
    fn parse(text: &str) -> Option<Self> {
        match text {
            "source-only" => Some(Self::SourceOnly),
            "built" => Some(Self::Built),
            _ => None,
        }
    }
}

/// One `[[area]]` table.
#[derive(Debug, Clone, PartialEq, Eq)]
pub(crate) struct AreaEntry {
    /// The kernel project's name.
    pub project: String,
    /// The area's name (its module and feature in the kernel crate).
    pub name: String,
    /// Built or not.
    pub state: State,
    /// Every kernel entry the area exports, which is every name the host may look up.
    pub entry_points: Vec<String>,
}

/// Every area of every project.
#[derive(Debug, Clone, PartialEq, Eq)]
pub(crate) struct Manifest {
    /// The areas in file order.
    pub areas: Vec<AreaEntry>,
}

impl Manifest {
    /// Reads and validates `root/kernels/manifest.toml`.
    ///
    /// # Errors
    ///
    /// [`KernelsError::Io`] when the file cannot be read, [`KernelsError::Manifest`] when a
    /// table or field is missing or malformed.
    pub(crate) fn read(root: &Path) -> Result<Self, KernelsError> {
        Self::parse(&super::read(&root.join(PATH))?)
    }

    /// Parses the manifest text.
    ///
    /// # Errors
    ///
    /// [`KernelsError::Manifest`] naming the area and field that are missing or malformed.
    pub(crate) fn parse(text: &str) -> Result<Self, KernelsError> {
        let doc: DocumentMut = text
            .parse()
            .map_err(|error| KernelsError::Manifest(format!("{PATH}: {error}")))?;
        let mut areas = Vec::new();
        let Some(tables) = doc.get("area") else {
            return Ok(Self { areas });
        };
        let tables = tables
            .as_array_of_tables()
            .ok_or_else(|| KernelsError::Manifest(format!("{PATH}: `area` must be [[area]]")))?;
        for (index, table) in tables.iter().enumerate() {
            let field = |key: &str| {
                table.get(key).and_then(Item::as_str).ok_or_else(|| {
                    KernelsError::Manifest(format!("{PATH}: area #{index} has no string `{key}`"))
                })
            };
            let name = field("name")?.to_owned();
            let state_text = field("state")?;
            let state = State::parse(state_text).ok_or_else(|| {
                KernelsError::Manifest(format!(
                    "{PATH}: area `{name}` has state `{state_text}`; use `source-only` or `built`"
                ))
            })?;
            let entry_points = table
                .get("entry_points")
                .and_then(Item::as_array)
                .map(|list| list.iter().map(|v| v.as_str().map(str::to_owned)).collect())
                .and_then(|list: Option<Vec<String>>| list)
                .ok_or_else(|| {
                    KernelsError::Manifest(format!(
                        "{PATH}: area `{name}` needs `entry_points`, an array of strings"
                    ))
                })?;
            areas.push(AreaEntry {
                project: field("project")?.to_owned(),
                name,
                state,
                entry_points,
            });
        }
        Ok(Self { areas })
    }

    /// The areas of `project`, in file order.
    pub(crate) fn areas_of<'a>(
        &'a self,
        project: &'a str,
    ) -> impl Iterator<Item = &'a AreaEntry> + 'a {
        self.areas
            .iter()
            .filter(move |area| area.project == project)
    }
}

/// Rewrites `state = "built"` for `areas` of `project`, keeping the rest of the file as is.
///
/// # Errors
///
/// [`KernelsError::Io`] or [`KernelsError::Manifest`] when the file cannot be read, parsed or
/// written, or names none of `areas`.
pub(crate) fn mark_built(root: &Path, project: &str, areas: &[&str]) -> Result<(), KernelsError> {
    let path = root.join(PATH);
    let mut doc: DocumentMut = super::read(&path)?
        .parse()
        .map_err(|error| KernelsError::Manifest(format!("{PATH}: {error}")))?;
    let mut marked = 0;
    if let Some(tables) = doc.get_mut("area").and_then(Item::as_array_of_tables_mut) {
        for table in tables.iter_mut() {
            let ours = table.get("project").and_then(Item::as_str) == Some(project)
                && table
                    .get("name")
                    .and_then(Item::as_str)
                    .is_some_and(|name| areas.contains(&name));
            if ours {
                table["state"] = value("built");
                marked += 1;
            }
        }
    }
    if marked != areas.len() {
        return Err(KernelsError::Manifest(format!(
            "{PATH} lists {marked} of the built areas {areas:?} of `{project}`"
        )));
    }
    super::write(&path, &doc.to_string())
}

#[cfg(test)]
mod tests {
    use super::{Manifest, State};

    const TEXT: &str = r#"
# a comment that must survive
[[area]]
project = "p"
name = "topk"
state = "source-only"
entry_points = ["topk_chunks", "topk_merge"]
"#;

    #[test]
    fn parses_areas_and_their_state() {
        let manifest = Manifest::parse(TEXT).unwrap();
        assert_eq!(manifest.areas.len(), 1);
        assert_eq!(manifest.areas[0].state, State::SourceOnly);
        assert_eq!(
            manifest.areas[0].entry_points,
            ["topk_chunks", "topk_merge"]
        );
    }

    #[test]
    fn an_unknown_state_is_rejected() {
        let text = TEXT.replace("source-only", "maybe");
        let error = Manifest::parse(&text).unwrap_err().to_string();
        assert!(error.contains("`maybe`"), "{error}");
    }

    #[test]
    fn mark_built_flips_the_state_and_keeps_comments() {
        let dir = tempfile::tempdir().unwrap();
        let path = dir.path().join(super::PATH);
        std::fs::create_dir_all(path.parent().unwrap()).unwrap();
        std::fs::write(&path, TEXT).unwrap();
        super::mark_built(dir.path(), "p", &["topk"]).unwrap();
        let text = std::fs::read_to_string(&path).unwrap();
        assert!(text.contains("# a comment that must survive"));
        assert_eq!(Manifest::parse(&text).unwrap().areas[0].state, State::Built);
        assert!(super::mark_built(dir.path(), "p", &["dsp"]).is_err());
    }
}
