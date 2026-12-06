//! `cargo xtask kernels check`: every check, collected into one report.

use std::collections::{BTreeMap, BTreeSet};
use std::path::Path;

use cudakit_build::Area;

use super::gate::{self, Dep, Package};
use super::manifest::{AreaEntry, Manifest, State};
use super::projects::{CUDA_IMAGES, KernelProject};
use super::{KernelsError, embeds, scope};

/// Checks `projects` under `root`; `rebuild` also rebuilds cubins byte for byte (pinned
/// ptxas required).
///
/// # Errors
///
/// [`KernelsError::Check`] listing every problem found, or the error that stopped the check.
pub(crate) fn check(
    projects: &[&KernelProject],
    root: &Path,
    rebuild: bool,
) -> Result<(), KernelsError> {
    let manifest = Manifest::read(root)?;
    let mut problems = unknown_projects(&manifest);
    let packages = workspace_packages(root)?;
    for project in projects {
        let areas: Vec<&AreaEntry> = manifest.areas_of(project.build.name).collect();
        problems.extend(declaration_problems(project, &areas));
        problems.extend(source_problems(project, root, &areas));
        let built: Vec<&str> = areas
            .iter()
            .filter(|area| area.state == State::Built)
            .map(|area| area.name.as_str())
            .collect();
        if !built.is_empty() {
            problems.extend(built_problems(project, root, &areas, &built, rebuild));
        }
        let host = root.join(project.build.host_kernels);
        if std::fs::read_to_string(&host).ok() != Some(embeds::render(project, &built)) {
            problems.push(format!(
                "{} is missing or stale; run `cargo xtask kernels embeds`",
                project.build.host_kernels
            ));
        }
        if areas.iter().any(|area| area.state == State::SourceOnly) {
            problems.extend(feature_problems(project, root, &packages));
        }
        problems.extend(CUDA_IMAGES.iter().filter_map(|image| {
            gate::missing_image_kernels(
                &packages,
                project.host_crate,
                project.feature_prefix,
                project.launched_by,
                *image,
            )
        }));
    }
    if problems.is_empty() {
        println!("kernel checks passed for {} project(s)", projects.len());
        Ok(())
    } else {
        Err(KernelsError::Check(problems))
    }
}

fn unknown_projects(manifest: &Manifest) -> Vec<String> {
    manifest
        .areas
        .iter()
        .filter(|area| super::projects::find(&area.project).is_none())
        .map(|area| {
            format!(
                "kernels/manifest.toml: area `{}` names unknown project `{}`",
                area.name, area.project
            )
        })
        .collect()
}

/// The manifest and the project's `areas` must list the same areas.
fn declaration_problems(project: &KernelProject, areas: &[&AreaEntry]) -> Vec<String> {
    let listed: BTreeSet<&str> = areas.iter().map(|area| area.name.as_str()).collect();
    let declared: BTreeSet<&str> = project.build.areas.iter().map(|area| area.name()).collect();
    let name = project.build.name;
    let unlisted = declared.difference(&listed).map(|area| {
        format!("{name}: area `{area}` is declared in xtask but not in kernels/manifest.toml")
    });
    let undeclared = listed.difference(&declared).map(|area| {
        format!("{name}: area `{area}` is in kernels/manifest.toml but not declared in xtask")
    });
    unlisted.chain(undeclared).collect()
}

/// Every listed entry point is a `#[kernel]` in the area's source, and nothing else is.
fn source_problems(project: &KernelProject, root: &Path, areas: &[&AreaEntry]) -> Vec<String> {
    let src = root.join(project.build.kernel_crate).join("src");
    areas
        .iter()
        .flat_map(|area| {
            let path = src.join(format!("{}.rs", area.name));
            let mut kernels = BTreeSet::new();
            let mut files = vec![path];
            files.extend(rust_files(&src.join(&area.name)));
            for file in &files {
                if let Ok(text) = std::fs::read_to_string(file) {
                    kernels.extend(gate::kernel_functions(&text));
                }
            }
            let what = format!("the `{}` kernel source", area.name);
            gate::entry_differences(&what, &area.entry_points, &kernels)
        })
        .collect()
}

fn rust_files(dir: &Path) -> Vec<std::path::PathBuf> {
    let Ok(entries) = std::fs::read_dir(dir) else {
        return Vec::new();
    };
    entries
        .filter_map(Result::ok)
        .map(|entry| entry.path())
        .flat_map(|path| {
            if path.is_dir() {
                rust_files(&path)
            } else if path.extension().is_some_and(|ext| ext == "rs") {
                vec![path]
            } else {
                Vec::new()
            }
        })
        .collect()
}

/// cudakit-build's check over the built areas (narrowed by [`scope::narrow`], so source-only
/// areas neither fail it nor change its hashes), then the PTX entry points of each variant.
fn built_problems(
    project: &KernelProject,
    root: &Path,
    areas: &[&AreaEntry],
    built: &[&str],
    rebuild: bool,
) -> Vec<String> {
    let built_areas: Vec<Area> = project
        .build
        .areas
        .iter()
        .copied()
        .filter(|area| built.contains(&area.name()))
        .collect();
    let mut problems = Vec::new();
    match scope::narrow(&project.build, root, built) {
        Ok(narrowed) => {
            if let Err(error) = narrowed.project.check(root, rebuild) {
                problems.push(format!("{}: {error:#}", project.build.name));
            }
        }
        Err(error) => problems.push(format!("{}: {error}", project.build.name)),
    }
    for area in &built_areas {
        let Some(entry) = areas.iter().find(|entry| entry.name == area.name()) else {
            continue;
        };
        for tier in area.tiers() {
            let dir = project.build.tier_crate.path.replace("{tier}", tier.name());
            let file = format!("{dir}/ptx/{}.{}.ptx", area.name(), tier.name());
            match std::fs::read_to_string(root.join(&file)) {
                Ok(ptx) => problems.extend(gate::entry_differences(
                    &file,
                    &entry.entry_points,
                    &gate::ptx_entries(&ptx),
                )),
                Err(error) => problems.push(format!("{file}: {error}")),
            }
        }
    }
    problems
}

/// A project with a source-only area must have its kernel features off in every default build
/// and image.
fn feature_problems(
    project: &KernelProject,
    root: &Path,
    packages: &BTreeMap<String, Package>,
) -> Vec<String> {
    let image = match project.image_features {
        Some(image) => std::fs::read_to_string(root.join(image.dockerfile))
            .ok()
            .and_then(|text| gate::dockerfile_arg_features(&text, image.arg))
            .map(|features| (image.package, features)),
        None => None,
    };
    let found = gate::default_kernel_features(
        packages,
        project.host_crate,
        project.feature_prefix,
        image
            .as_ref()
            .map(|(pkg, features)| (*pkg, features.as_slice())),
    );
    found
        .into_iter()
        .map(|why| {
            format!(
                "{}: {why}, but the project has a source-only area (kernels/manifest.toml); \
                 keep the kernel features off until `cargo xtask kernels build` has run",
                project.build.name
            )
        })
        .collect()
}

/// The feature tables and dependencies of the workspace at `root` (`cargo metadata --no-deps`,
/// which reads manifests only and needs no network).
fn workspace_packages(root: &Path) -> Result<BTreeMap<String, Package>, KernelsError> {
    let metadata = cargo_metadata::MetadataCommand::new()
        .manifest_path(root.join("Cargo.toml"))
        .no_deps()
        .exec()
        .map_err(|error| KernelsError::Metadata(error.to_string()))?;
    Ok(metadata
        .packages
        .into_iter()
        .map(|package| {
            let deps = package
                .dependencies
                .into_iter()
                .map(|dep| Dep {
                    alias: dep.rename.clone().unwrap_or_else(|| dep.name.clone()),
                    package: dep.name,
                    features: dep.features,
                    default: dep.uses_default_features,
                    optional: dep.optional,
                    dev: dep.kind == cargo_metadata::DependencyKind::Development,
                })
                .collect();
            let features = package.features.into_iter().collect();
            (package.name.to_string(), Package { features, deps })
        })
        .collect())
}
