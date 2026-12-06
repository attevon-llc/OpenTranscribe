//! The checks cudakit-build has no notion of: kernel features left on for a project that is not
//! fully built, and entry points the host relies on.

use std::collections::{BTreeMap, BTreeSet};

/// One dependency declaration of a workspace package, as `cargo metadata` reports it.
#[derive(Debug, Clone, PartialEq, Eq)]
pub(crate) struct Dep {
    /// The package it names.
    pub package: String,
    /// The name it is known by in features (`rename` or the package name).
    pub alias: String,
    /// Features it turns on.
    pub features: Vec<String>,
    /// Whether it keeps the dependency's default features.
    pub default: bool,
    /// Whether only a feature activates it.
    pub optional: bool,
    /// Whether it is a dev-dependency, which never reaches an image.
    pub dev: bool,
}

/// The feature table and dependencies of one workspace package.
#[derive(Debug, Clone, PartialEq, Eq, Default)]
pub(crate) struct Package {
    /// `[features]`.
    pub features: BTreeMap<String, Vec<String>>,
    /// Every dependency, of every kind (a dev-dependency turns features on for `cargo test`).
    pub deps: Vec<Dep>,
}

/// Every `(package, feature)` turned on when `roots` are built, following feature entries
/// (`f`, `dep:d`, `d/f`, `d?/f`) and dependency declarations across workspace packages.
pub(crate) fn enabled(
    packages: &BTreeMap<String, Package>,
    roots: &[(String, String)],
) -> BTreeSet<(String, String)> {
    let mut on = BTreeSet::new();
    let mut active = BTreeSet::new();
    let mut work: Vec<(String, String)> = roots.to_vec();
    let mut activate = |pkg: &str, dep: &Dep, work: &mut Vec<(String, String)>| {
        if !active.insert((pkg.to_owned(), dep.alias.clone())) {
            return;
        }
        for feature in &dep.features {
            work.push((dep.package.clone(), feature.clone()));
        }
        if dep.default {
            work.push((dep.package.clone(), "default".to_owned()));
        }
    };
    // Every non-optional dependency of a built package is built too.
    let mut seen_packages = BTreeSet::new();
    while let Some((pkg, feature)) = work.pop() {
        let Some(package) = packages.get(&pkg) else {
            continue;
        };
        if seen_packages.insert(pkg.clone()) {
            for dep in package.deps.iter().filter(|dep| !dep.optional) {
                activate(&pkg, dep, &mut work);
            }
        }
        if !package.features.contains_key(&feature) && feature != "default" {
            if let Some(dep) = package.deps.iter().find(|dep| dep.alias == feature) {
                activate(&pkg, dep, &mut work);
            }
            continue;
        }
        if !on.insert((pkg.clone(), feature.clone())) {
            continue;
        }
        for entry in package.features.get(&feature).into_iter().flatten() {
            if let Some(alias) = entry.strip_prefix("dep:") {
                if let Some(dep) = package.deps.iter().find(|dep| dep.alias == alias) {
                    activate(&pkg, dep, &mut work);
                }
            } else if let Some((alias, sub)) = entry.split_once('/') {
                let (alias, weak) = match alias.strip_suffix('?') {
                    Some(alias) => (alias, true),
                    None => (alias, false),
                };
                if let Some(dep) = package.deps.iter().find(|dep| dep.alias == alias) {
                    if !weak {
                        activate(&pkg, dep, &mut work);
                    }
                    work.push((dep.package.clone(), sub.to_owned()));
                }
            } else {
                work.push((pkg.clone(), entry.clone()));
            }
        }
    }
    on
}

/// Why a CUDA image built with `image` (a `(package, feature)` root) cannot launch the kernels
/// `host` embeds under `prefix`: it turns on one of `launched_by` but not `host/prefix`, so the
/// model it serves faults at load ("PTX tier ... is not compiled in"). `None` when it is
/// consistent. Dev-dependencies are left out: they never reach an image.
pub(crate) fn missing_image_kernels(
    packages: &BTreeMap<String, Package>,
    host: &str,
    prefix: &str,
    launched_by: &[(&str, &str)],
    image: (&str, &str),
) -> Option<String> {
    let shipped: BTreeMap<String, Package> = packages
        .iter()
        .map(|(name, package)| {
            let deps = package
                .deps
                .iter()
                .filter(|dep| !dep.dev)
                .cloned()
                .collect();
            let features = package.features.clone();
            (name.clone(), Package { features, deps })
        })
        .collect();
    let on = enabled(&shipped, &[(image.0.to_owned(), image.1.to_owned())]);
    let has = |pkg: &str, feature: &str| on.contains(&(pkg.to_owned(), feature.to_owned()));
    let users: Vec<String> = launched_by
        .iter()
        .filter(|(pkg, feature)| has(pkg, feature))
        .map(|(pkg, feature)| format!("{pkg}/{feature}"))
        .collect();
    if users.is_empty() || has(host, prefix) {
        return None;
    }
    Some(format!(
        "the `{}` image ({}) turns on {}, which launches {host}'s kernels, but not {host}/{prefix}; \
         forward the kernel feature from `{}` so the image embeds them",
        image.1,
        image.0,
        users.join(", "),
        image.1
    ))
}

/// Whether `feature` is one of the kernel features `prefix` names: `kernels`, `kernels-sm75`, ...
pub(crate) fn is_kernel_feature(feature: &str, prefix: &str) -> bool {
    feature == prefix
        || feature
            .strip_prefix(prefix)
            .is_some_and(|rest| rest.starts_with('-'))
}

/// Kernel features of `host` that a default build of any workspace package, or the image's
/// feature list, turns on. Each entry names who turns it on.
pub(crate) fn default_kernel_features(
    packages: &BTreeMap<String, Package>,
    host: &str,
    prefix: &str,
    image: Option<(&str, &[String])>,
) -> Vec<String> {
    let mut found = Vec::new();
    let mut probe = |who: String, roots: Vec<(String, String)>| {
        for (pkg, feature) in enabled(packages, &roots) {
            if pkg == host && is_kernel_feature(&feature, prefix) {
                found.push(format!("{who} turns on {host}/{feature}"));
            }
        }
    };
    for name in packages.keys() {
        probe(
            format!("a default build of {name}"),
            vec![(name.clone(), "default".to_owned())],
        );
    }
    if let Some((package, features)) = image {
        probe(
            format!("the image's feature list for {package}"),
            features
                .iter()
                .map(|feature| (package.to_owned(), feature.clone()))
                .collect(),
        );
    }
    found.sort();
    found.dedup();
    found
}

/// The features in the default of `ARG <arg>=a,b` in a Dockerfile, if it declares one.
pub(crate) fn dockerfile_arg_features(dockerfile: &str, arg: &str) -> Option<Vec<String>> {
    let prefix = format!("ARG {arg}=");
    dockerfile.lines().find_map(|line| {
        line.trim().strip_prefix(&prefix).map(|list| {
            list.trim_matches('"')
                .split(',')
                .map(str::trim)
                .filter(|feature| !feature.is_empty())
                .map(str::to_owned)
                .collect()
        })
    })
}

/// Names of the `#[kernel]` functions in a cuda-oxide source file.
pub(crate) fn kernel_functions(source: &str) -> BTreeSet<String> {
    let mut names = BTreeSet::new();
    let mut pending = false;
    for line in source.lines().map(str::trim) {
        if line == "#[kernel]" {
            pending = true;
        } else if pending && let Some(rest) = line.strip_prefix("pub fn ") {
            let name: String = rest
                .chars()
                .take_while(|c| c.is_alphanumeric() || *c == '_')
                .collect();
            names.insert(name);
            pending = false;
        } else if !(line.is_empty() || line.starts_with("#[") || line.starts_with("//")) {
            // An attribute's continuation lines (`clippy::lint,`, `)]`) keep the kernel pending.
            pending &= !line.ends_with('{') && !line.ends_with(';');
        }
    }
    names
}

/// Names of the `.entry` directives of a PTX module, ignoring `//` comments.
pub(crate) fn ptx_entries(ptx: &str) -> BTreeSet<String> {
    ptx.lines()
        .map(|line| line.split_once("//").map_or(line, |(code, _)| code))
        .filter_map(|line| {
            let mut tokens = line.split_whitespace();
            tokens.by_ref().find(|token| *token == ".entry")?;
            let token = tokens.next()?;
            let name: String = token
                .chars()
                .take_while(|c| c.is_alphanumeric() || *c == '_' || *c == '$')
                .collect();
            (!name.is_empty()).then_some(name)
        })
        .collect()
}

/// What differs between the entry points a list promises and the ones a module has.
pub(crate) fn entry_differences(
    what: &str,
    promised: &[String],
    actual: &BTreeSet<String>,
) -> Vec<String> {
    let promised: BTreeSet<String> = promised.iter().cloned().collect();
    let missing = promised.difference(actual).map(|name| {
        format!("{what} lacks entry point `{name}`, which kernels/manifest.toml lists")
    });
    let extra = actual.difference(&promised).map(|name| {
        format!("{what} has entry point `{name}`, which kernels/manifest.toml does not list")
    });
    missing.chain(extra).collect()
}

#[cfg(test)]
mod tests {
    use std::collections::BTreeMap;

    use super::{
        Dep, Package, default_kernel_features, kernel_functions, missing_image_kernels, ptx_entries,
    };

    fn features(list: &[(&str, &[&str])]) -> BTreeMap<String, Vec<String>> {
        list.iter()
            .map(|(name, entries)| {
                (
                    (*name).to_owned(),
                    entries.iter().map(|e| (*e).to_owned()).collect(),
                )
            })
            .collect()
    }

    fn dep(package: &str, features: &[&str], optional: bool) -> Dep {
        Dep {
            package: package.to_owned(),
            alias: package.to_owned(),
            features: features.iter().map(|f| (*f).to_owned()).collect(),
            default: true,
            optional,
            dev: false,
        }
    }

    /// The engine's shape: a server forwarding `kernels` to the GPU crate.
    fn workspace(server_default: &[&str]) -> BTreeMap<String, Package> {
        BTreeMap::from([
            (
                "gpu".to_owned(),
                Package {
                    features: features(&[
                        ("kernels", &["kernels-sm75"]),
                        ("kernels-sm75", &["dep:ptx"]),
                    ]),
                    deps: vec![dep("ptx", &[], true)],
                },
            ),
            (
                "server".to_owned(),
                Package {
                    features: features(&[
                        ("default", server_default),
                        ("kernels", &["gpu/kernels"]),
                        ("cpu", &[]),
                    ]),
                    deps: vec![dep("gpu", &[], false)],
                },
            ),
        ])
    }

    #[test]
    fn kernels_off_by_default_passes() {
        let found = default_kernel_features(&workspace(&["cpu"]), "gpu", "kernels", None);
        assert!(found.is_empty(), "{found:?}");
    }

    #[test]
    fn a_default_that_forwards_kernels_is_found() {
        let found = default_kernel_features(&workspace(&["kernels"]), "gpu", "kernels", None);
        assert!(
            found.contains(&"a default build of server turns on gpu/kernels-sm75".to_owned()),
            "{found:?}"
        );
    }

    #[test]
    fn a_dependency_declaration_that_enables_kernels_is_found() {
        let mut packages = workspace(&[]);
        if let Some(server) = packages.get_mut("server") {
            server.deps = vec![dep("gpu", &["kernels"], false)];
        }
        let found = default_kernel_features(&packages, "gpu", "kernels", None);
        assert!(!found.is_empty());
    }

    #[test]
    fn the_image_feature_list_is_checked() {
        let image = ["cpu".to_owned(), "kernels".to_owned()];
        let found = default_kernel_features(
            &workspace(&[]),
            "gpu",
            "kernels",
            Some(("server", &image[..])),
        );
        assert!(
            found
                .iter()
                .any(|f| f.starts_with("the image's feature list")),
            "{found:?}"
        );
    }

    /// A server whose `cuda` image builds a model crate's `gender`, which launches `nn`'s kernels.
    fn model_workspace(cuda: &[&str], dev_kernels: bool) -> BTreeMap<String, Package> {
        let mut server_deps = vec![dep("model", &[], false)];
        if dev_kernels {
            let mut dev = dep("model", &["kernels"], false);
            dev.dev = true;
            server_deps.push(dev);
        }
        BTreeMap::from([
            (
                "nn".to_owned(),
                Package {
                    features: features(&[("kernels", &[])]),
                    deps: Vec::new(),
                },
            ),
            (
                "model".to_owned(),
                Package {
                    features: features(&[("gender", &[]), ("kernels", &["gender", "nn/kernels"])]),
                    deps: vec![dep("nn", &[], false)],
                },
            ),
            (
                "server".to_owned(),
                Package {
                    features: features(&[("cuda", cuda)]),
                    deps: server_deps,
                },
            ),
        ])
    }

    #[test]
    fn a_cuda_image_that_serves_a_model_without_its_kernels_is_found() {
        let launched = [("model", "gender")];
        let missing = |cuda: &[&str], dev: bool| {
            missing_image_kernels(
                &model_workspace(cuda, dev),
                "nn",
                "kernels",
                &launched,
                ("server", "cuda"),
            )
        };
        let found = missing(&["model/gender"], false);
        assert!(
            found.as_deref().is_some_and(|f| f.contains("model/gender")),
            "{found:?}"
        );
        // A dev-dependency that turns the kernels on for tests does not put them in the image.
        assert!(missing(&["model/gender"], true).is_some());
        assert_eq!(missing(&["model/kernels"], false), None);
        // An image that does not serve the model needs none of its kernels.
        assert_eq!(missing(&[], false), None);
    }

    #[test]
    fn dockerfile_arg_defaults_are_read() {
        let text = "FROM x\nARG ENGINE_FEATURES=cuda-rtx30,cpu\nRUN y\n";
        assert_eq!(
            super::dockerfile_arg_features(text, "ENGINE_FEATURES"),
            Some(vec!["cuda-rtx30".to_owned(), "cpu".to_owned()])
        );
    }

    #[test]
    fn kernel_functions_are_found_through_attributes() {
        let source = "#[kernel]\npub fn a(x: u32) {}\n\n#[kernel]\n#[expect(\n    clippy::x,\n    reason = \"y\"\n)]\npub fn b(\n    x: u32,\n) {}\nfn helper() {}\npub fn not_a_kernel() {}\n";
        let names: Vec<String> = kernel_functions(source).into_iter().collect();
        assert_eq!(names, ["a", "b"]);
    }

    #[test]
    fn ptx_entries_ignore_comments() {
        let ptx = "// .entry fake(\n.visible .entry topk_chunks(\n\t.param .u64 a\n)\n.visible .entry topk_merge(\n";
        let names: Vec<String> = ptx_entries(ptx).into_iter().collect();
        assert_eq!(names, ["topk_chunks", "topk_merge"]);
    }
}
