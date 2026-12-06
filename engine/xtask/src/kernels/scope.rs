//! A project narrowed to the areas that have artifacts, so built and source-only areas can live
//! in one project.
//!
//! cudakit-build 0.3.0 (<https://docs.rs/cudakit-build/0.3.0>) knows one area list per
//! [`Project`]. Every area in it must have committed PTX, cubins and a manifest, and every
//! generated tier crate embeds every area's files, so a project with a source-only area cannot
//! be handed over whole. Narrowing `areas` alone is not enough either: an area's source hash
//! covers the kernel crate's shared files and its own module, and cudakit-build tells the two
//! apart by the area names it knows (`Project::area_of`). A module of an area left out of the
//! list would count as a shared file of every other area, so editing a source-only area would
//! make every built one stale, and building one more area would change the others' hashes.
//!
//! [`narrow`] therefore also points the project at a staging copy of the kernel crate without
//! the left-out areas' modules (`src/<area>.rs`, `src/<area>/`). Every remaining file is
//! classified as the full project classifies it, so each built area hashes exactly the files and
//! bytes it would with every area declared, and its hash does not depend on which other areas
//! are built. Everything else cudakit-build reads or writes (tier crates, manifests, host
//! embeds) stays under the real root.

use std::path::{Path, PathBuf};

use cudakit_build::{Area, Project};

use super::KernelsError;

/// A narrowed project and the staging copy its `kernel_crate` points at, removed on drop.
pub(super) struct Narrowed {
    /// The project with only the kept areas.
    pub project: Project,
    _staging: Option<tempfile::TempDir>,
}

/// `project` with only the areas named in `kept`, in declaration order. When every area is
/// kept this is `project` itself, on the real kernel crate.
///
/// # Errors
///
/// [`KernelsError::Io`] when the kernel crate cannot be copied.
pub(super) fn narrow(
    project: &Project,
    root: &Path,
    kept: &[&str],
) -> Result<Narrowed, KernelsError> {
    let areas: Vec<Area> = project
        .areas
        .iter()
        .copied()
        .filter(|area| kept.contains(&area.name()))
        .collect();
    if areas.len() == project.areas.len() {
        return Ok(Narrowed {
            project: *project,
            _staging: None,
        });
    }
    let left_out: Vec<&str> = project
        .areas
        .iter()
        .map(|area| area.name())
        .filter(|name| !kept.contains(name))
        .collect();
    let staging = tempfile::Builder::new()
        .prefix("ot-kernel-crate.")
        .tempdir()
        .map_err(|source| KernelsError::Io {
            path: std::env::temp_dir(),
            source,
        })?;
    let crate_dir = root.join(project.kernel_crate);
    copy_crate(&crate_dir, &crate_dir, staging.path(), &left_out)?;
    let staged = staging.path().to_str().ok_or_else(|| {
        KernelsError::Toolchain(format!(
            "the staging directory {} is not UTF-8",
            staging.path().display()
        ))
    })?;
    // cudakit-build takes `&'static` declarations; the xtask is a short-lived process.
    let project = Project {
        areas: Box::leak(areas.into_boxed_slice()),
        // An absolute path: `root.join` of it is the path itself.
        kernel_crate: Box::leak(staged.to_owned().into_boxed_str()),
        ..*project
    };
    Ok(Narrowed {
        project,
        _staging: Some(staging),
    })
}

/// Whether `relative` (to the crate, with `/`) is the module of one of `areas`, by the rule
/// cudakit-build uses: `src/<area>.rs` or anything under `src/<area>/`.
fn is_module_of(relative: &str, areas: &[&str]) -> bool {
    relative.strip_prefix("src/").is_some_and(|rest| {
        areas.iter().any(|area| {
            rest.strip_prefix(area)
                .is_some_and(|tail| tail == ".rs" || tail.starts_with('/'))
        })
    })
}

/// Copies `dir` (inside `crate_dir`) to the same place under `staging`, without build output
/// and without the modules of `left_out`.
fn copy_crate(
    crate_dir: &Path,
    dir: &Path,
    staging: &Path,
    left_out: &[&str],
) -> Result<(), KernelsError> {
    let io = |path: &Path| {
        let path = path.to_owned();
        move |source| KernelsError::Io { path, source }
    };
    for entry in std::fs::read_dir(dir).map_err(io(dir))? {
        let path: PathBuf = entry.map_err(io(dir))?.path();
        let relative = path.strip_prefix(crate_dir).unwrap_or(&path);
        let mut unix = relative.to_string_lossy().replace('\\', "/");
        let is_dir = path.is_dir();
        if is_dir {
            // `src/<area>/` itself is the module, not only the files under it.
            unix.push('/');
        }
        if unix == "target/" || is_module_of(&unix, left_out) {
            continue;
        }
        let target = staging.join(relative);
        if is_dir {
            std::fs::create_dir_all(&target).map_err(io(&target))?;
            copy_crate(crate_dir, &path, staging, left_out)?;
        } else {
            std::fs::copy(&path, &target).map_err(io(&path))?;
        }
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::{is_module_of, narrow};
    use crate::kernels::projects::WHISPER;

    #[test]
    fn only_an_area_module_belongs_to_the_area() {
        let areas = ["wattn", "wdec"];
        assert!(is_module_of("src/wattn.rs", &areas));
        assert!(is_module_of("src/wattn/flash.rs", &areas));
        assert!(is_module_of("src/wattn/", &areas));
        assert!(!is_module_of("src/wattn_common.rs", &areas));
        assert!(!is_module_of("src/lib.rs", &areas));
        assert!(!is_module_of("wattn.rs", &areas));
    }

    #[test]
    fn the_staging_copy_drops_only_the_left_out_modules() {
        let root = tempfile::tempdir().unwrap();
        let src = root.path().join(WHISPER.build.kernel_crate).join("src");
        std::fs::create_dir_all(src.join("wattn")).unwrap();
        for file in [
            "lib.rs",
            "common.rs",
            "wenc.rs",
            "wattn.rs",
            "wattn/flash.rs",
        ] {
            std::fs::write(src.join(file), file).unwrap();
        }
        std::fs::write(src.join("../Cargo.toml"), "").unwrap();
        let narrowed = narrow(&WHISPER.build, root.path(), &["wenc"]).unwrap();
        let names: Vec<&str> = narrowed
            .project
            .areas
            .iter()
            .map(|area| area.name())
            .collect();
        assert_eq!(names, ["wenc"]);
        let staged = std::path::Path::new(narrowed.project.kernel_crate);
        assert!(staged.is_absolute());
        for kept in ["Cargo.toml", "src/lib.rs", "src/common.rs", "src/wenc.rs"] {
            assert!(staged.join(kept).is_file(), "{kept} was not staged");
        }
        assert!(!staged.join("src/wattn.rs").exists());
        assert!(!staged.join("src/wattn").exists());

        let all: Vec<&str> = WHISPER.build.areas.iter().map(|a| a.name()).collect();
        let whole = narrow(&WHISPER.build, root.path(), &all).unwrap();
        assert_eq!(whole.project.kernel_crate, WHISPER.build.kernel_crate);
    }
}
