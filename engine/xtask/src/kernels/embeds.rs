//! The generated embed module of a project (`Project::host_kernels`).
//!
//! It holds one `const fn <area>() -> cudakit::AreaPtx` per area. A built area embeds each of
//! its variants through a `tier_ptx!` call whose feature and architecture masks are exactly the
//! ones cudakit-build's host check expects; a source-only area returns `AreaPtx::EMPTY`, so the
//! host code compiles with the kernel features on before anything is built, and loading the
//! area fails with cudakit's typed `AreaTierNotCompiledIn` instead of a missing file. Because
//! the file is generated from `kernels/manifest.toml`, the coordinator's build commit changes no
//! hand-written code, and `check` fails when the file and the manifest disagree.
//!
//! The masks follow `cudakit_build::Area::new` (each target embeds the newest variant at or
//! below it); the `pinned_baseline` and `bound_top` bindings are not generated.

use std::fmt::Write as _;

use cudakit_build::{Area, Tier};

use super::projects::KernelProject;

/// The `cudakit::PtxTier` variant of a tier.
fn ptx_tier(tier: Tier) -> &'static str {
    match tier.name() {
        "sm80" => "Sm80",
        "sm90" => "Sm90",
        "sm120" => "Sm120",
        _ => "Sm75",
    }
}

/// The Rust name of the tier crate that carries `tier`, such as `ot_ptx_sm75`.
fn tier_crate(project: &KernelProject, tier: Tier) -> String {
    let path = project.build.tier_crate.path.replace("{tier}", tier.name());
    path.rsplit('/').next().unwrap_or(&path).replace('-', "_")
}

fn host_feature(project: &KernelProject, tier: Tier) -> String {
    project.build.host_feature.replace("{tier}", tier.name())
}

/// `[\"a\", \"b\"]` with each item quoted.
fn quoted_list<I: IntoIterator<Item = String>>(items: I) -> String {
    let items: Vec<String> = items
        .into_iter()
        .map(|item| format!("\"{item}\""))
        .collect();
    format!("[{}]", items.join(", "))
}

/// The features that embed `variant` of `area`: every target whose newest shipped tier of the
/// area is `variant`.
fn variant_features(project: &KernelProject, area: &Area, variant: Tier) -> Vec<String> {
    project
        .build
        .targets
        .iter()
        .copied()
        .filter(|target| area.tiers().iter().rev().find(|tier| **tier <= *target) == Some(&variant))
        .map(|target| host_feature(project, target))
        .collect()
}

/// The features that enable the tier crate of `tier`: every target at or above it.
fn crate_features(project: &KernelProject, tier: Tier) -> Vec<String> {
    project
        .build
        .targets
        .iter()
        .copied()
        .filter(|target| *target >= tier)
        .map(|target| host_feature(project, target))
        .collect()
}

fn render_lookup(out: &mut String, project: &KernelProject, tiers: &[Tier], kind: &str) {
    let (name, ty) = match kind {
        "ptx" => ("shipped_ptx", "&'static str"),
        _ => ("shipped_cubin", "&'static [u8]"),
    };
    let _ = writeln!(
        out,
        "\n/// A shipped {kind} file from the tier crate that carries it. Const context only: a\n\
         /// run-time call would link every file of every enabled tier crate.\n\
         #[expect(\n    clippy::panic,\n    reason = \"const evaluation only: a missing artifact fails the build, never a request\"\n)]\n\
         const fn {name}(path: &str) -> {ty} {{"
    );
    for (index, tier) in tiers.iter().enumerate() {
        if index > 0 {
            let features: Vec<String> = crate_features(project, *tier)
                .iter()
                .map(|feature| format!("feature = \"{feature}\""))
                .collect();
            // `any(..)` of one predicate trips clippy's `non_minimal_cfg` in the host crate.
            let predicate = match features.as_slice() {
                [one] => one.clone(),
                many => format!("any({})", many.join(", ")),
            };
            let _ = writeln!(out, "    #[cfg({predicate})]");
        }
        let _ = writeln!(
            out,
            "    if let Some(found) = {}::{kind}(path) {{\n        return found;\n    }}",
            tier_crate(project, *tier)
        );
    }
    let _ = writeln!(
        out,
        "    panic!(\"no enabled tier crate ships this {kind} file\")\n}}"
    );
}

fn render_area(out: &mut String, project: &KernelProject, area: &Area, built: bool) {
    let name = area.name();
    let state = if built {
        "built"
    } else {
        "source-only: embeds nothing"
    };
    let _ = writeln!(
        out,
        "\n/// The embedded variants of the `{name}` area ({state}).\npub(crate) const fn {name}() -> AreaPtx {{"
    );
    if !built {
        let _ = writeln!(out, "    AreaPtx::EMPTY\n}}");
        return;
    }
    let _ = write!(out, "    AreaPtx::EMPTY");
    for &variant in area.tiers() {
        let arches: Vec<String> = project
            .build
            .cubin_arches
            .iter()
            .filter(|arch| arch.0 >= variant.capability())
            .map(|arch| arch.0.to_string())
            .collect();
        let _ = write!(
            out,
            "\n        .with(\n            PtxTier::{},\n            tier_ptx!(\n                {},\n                \"ptx/{name}.{}\",\n                [{}]\n            ),\n        )",
            ptx_tier(variant),
            quoted_list(variant_features(project, area, variant)),
            variant.name(),
            arches.join(", ")
        );
    }
    let _ = writeln!(out, "\n}}");
}

/// The generated module for `project` with `built` areas embedded.
pub(crate) fn render(project: &KernelProject, built: &[&str]) -> String {
    let mut out = format!(
        "// Generated by `{} embeds` (and `build`) from kernels/manifest.toml; do not edit.\n\
         //! The embedded PTX and cubins of each kernel area of `{}`.\n\
         //!\n\
         //! A built area embeds each variant for exactly the features that select it; a source-only\n\
         //! area embeds nothing, so loading it fails with a typed error.\n\
         \n\
         use cudakit::AreaPtx;\n",
        project.build.command, project.build.name
    );
    let mut shipped: Vec<Tier> = project
        .build
        .areas
        .iter()
        .filter(|area| built.contains(&area.name()))
        .flat_map(|area| area.tiers().iter().copied())
        .collect();
    shipped.sort();
    shipped.dedup();
    if !shipped.is_empty() {
        out.push_str(
            "use cudakit::PtxTier;\n\n\
             /// Embeds a variant under exactly the features for which it is the best shipped PTX;\n\
             /// cudakit-build checks every call's masks against the area declarations.\n\
             macro_rules! tier_ptx {\n    ($($variant:tt)*) => {\n        \
             cudakit::embed_tier!(shipped_ptx, shipped_cubin; $($variant)*)\n    };\n}\n",
        );
        render_lookup(&mut out, project, &shipped, "ptx");
        render_lookup(&mut out, project, &shipped, "cubin");
    }
    for area in project.build.areas {
        render_area(&mut out, project, area, built.contains(&area.name()));
    }
    out
}

#[cfg(test)]
mod tests {
    use super::render;
    use crate::kernels::projects::{ENGINE, WHISPER};

    #[test]
    fn a_source_only_area_embeds_nothing() {
        let text = render(&ENGINE, &[]);
        assert!(text.contains("pub(crate) const fn topk() -> AreaPtx {\n    AreaPtx::EMPTY\n}"));
        assert!(!text.contains("tier_ptx!("), "{text}");
        assert!(!text.contains("ot_ptx_"), "{text}");
    }

    #[test]
    fn a_tier_crate_one_feature_enables_gets_a_plain_cfg() {
        // The Whisper project's top tier (sm80) is enabled by one feature only.
        let text = render(&WHISPER, &["wenc", "wattn"]);
        assert!(
            text.contains("    #[cfg(feature = \"kernels-sm80\")]\n"),
            "{text}"
        );
        assert!(!text.contains("any(feature = \"kernels-sm80\")"), "{text}");
        let engine = render(&ENGINE, &["topk"]);
        assert!(!engine.contains("#[cfg(feature"), "{engine}");
    }

    #[test]
    fn a_built_baseline_area_embeds_for_every_target_with_every_cubin() {
        let text = render(&ENGINE, &["topk"]);
        assert!(text.contains(
            "[\"kernels-sm75\", \"kernels-sm80\", \"kernels-sm120\"],\n                \"ptx/topk.sm75\",\n                [75, 80, 86, 89, 90, 120]"
        ), "{text}");
        assert!(text.contains("ot_ptx_sm75::ptx(path)"), "{text}");
        assert!(!text.contains("ot_ptx_sm80"), "{text}");
    }
}
