//! Tolerance classes and the per-kernel tolerance file (`tests/kernel_tolerances.toml`).

use std::collections::BTreeMap;
use std::path::Path;

use serde::Deserialize;

use super::{Agreement, ParityError};

/// The limits one kernel's output must stay inside; an unset limit is not checked
#[derive(Debug, Clone, Copy, PartialEq, Default, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Tolerance {
    /// Largest distance in FP16 steps (needs FP16 data)
    pub max_ulp: Option<u32>,
    /// Largest error beyond one FP16 step over the element's scale, the `γ` of the comparison
    /// (needs a per-element scale; [`super::scaled_excess`])
    pub max_scaled_excess: Option<f64>,
    /// Largest share of elements that may differ at all
    pub max_differing_fraction: Option<f64>,
    /// Largest relative L2 error
    pub max_rel_l2: Option<f64>,
    /// Largest absolute error
    pub max_abs: Option<f64>,
}

/// The outcome of checking an [`Agreement`] against a [`Tolerance`]
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Verdict {
    /// One line per limit that was exceeded or could not be judged
    pub failures: Vec<String>,
}

impl Verdict {
    /// Whether every set limit held
    pub fn is_ok(&self) -> bool {
        self.failures.is_empty()
    }
}

impl Tolerance {
    /// Checks every set limit; a NaN measurement fails every limit it is compared with
    pub fn check(&self, agreement: &Agreement) -> Verdict {
        let mut failures = Vec::new();
        match (self.max_ulp, agreement.max_ulp) {
            (Some(limit), Some(got)) if got > limit => {
                failures.push(format!("max_ulp: {got} > {limit}"));
            }
            (Some(_), None) => failures.push("max_ulp: the data is not FP16".to_owned()),
            _ => {}
        }
        if self.max_scaled_excess.is_some() && agreement.max_scaled_excess.is_none() {
            failures.push("max_scaled_excess: no per-element scale was given".to_owned());
        }
        for (name, limit, got) in [
            (
                "max_differing_fraction",
                self.max_differing_fraction,
                agreement.differing_fraction(),
            ),
            ("max_rel_l2", self.max_rel_l2, agreement.rel_l2),
            ("max_abs", self.max_abs, agreement.max_abs),
            (
                "max_scaled_excess",
                self.max_scaled_excess,
                agreement.max_scaled_excess.unwrap_or(0.0),
            ),
        ] {
            if let Some(limit) = limit
                && (got.is_nan() || got > limit)
            {
                failures.push(format!("{name}: {got} > {limit}"));
            }
        }
        Verdict { failures }
    }

    /// Whether any limit of `self` is looser than the same limit of `class`
    fn loosens(&self, class: &Self) -> bool {
        fn looser<T: PartialOrd + Copy>(over: Option<T>, base: Option<T>) -> bool {
            matches!((over, base), (Some(o), Some(b)) if o > b)
        }
        looser(self.max_ulp, class.max_ulp)
            || looser(self.max_scaled_excess, class.max_scaled_excess)
            || looser(self.max_differing_fraction, class.max_differing_fraction)
            || looser(self.max_rel_l2, class.max_rel_l2)
            || looser(self.max_abs, class.max_abs)
    }

    /// `self` with every limit `over` sets taking its place
    fn overridden_by(&self, over: &Self) -> Self {
        Self {
            max_ulp: over.max_ulp.or(self.max_ulp),
            max_scaled_excess: over.max_scaled_excess.or(self.max_scaled_excess),
            max_differing_fraction: over.max_differing_fraction.or(self.max_differing_fraction),
            max_rel_l2: over.max_rel_l2.or(self.max_rel_l2),
            max_abs: over.max_abs.or(self.max_abs),
        }
    }
}

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
struct RawKernel {
    class: String,
    reason: Option<String>,
    max_ulp: Option<u32>,
    max_scaled_excess: Option<f64>,
    max_differing_fraction: Option<f64>,
    max_rel_l2: Option<f64>,
    max_abs: Option<f64>,
}

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
struct RawFile {
    classes: BTreeMap<String, Tolerance>,
    #[serde(default)]
    kernels: BTreeMap<String, RawKernel>,
}

/// The classes and per-kernel tolerances of `tests/kernel_tolerances.toml`
#[derive(Debug, Clone, PartialEq)]
pub struct ToleranceFile {
    classes: BTreeMap<String, Tolerance>,
    kernels: BTreeMap<String, Tolerance>,
}

impl ToleranceFile {
    /// Parses and validates the file's text
    ///
    /// A kernel must name a defined class. Limits it sets itself replace the class's; setting one
    /// looser than the class's needs a non-empty `reason`. Unknown keys are refused.
    ///
    /// # Errors
    ///
    /// On invalid TOML or keys, an unknown class, or a loosening without a reason
    pub fn parse(text: &str) -> Result<Self, ParityError> {
        let raw: RawFile = toml::from_str(text)?;
        let mut kernels = BTreeMap::new();
        for (name, kernel) in raw.kernels {
            let class = raw
                .classes
                .get(&kernel.class)
                .ok_or_else(|| ParityError::UnknownClass(kernel.class.clone()))?;
            let over = Tolerance {
                max_ulp: kernel.max_ulp,
                max_scaled_excess: kernel.max_scaled_excess,
                max_differing_fraction: kernel.max_differing_fraction,
                max_rel_l2: kernel.max_rel_l2,
                max_abs: kernel.max_abs,
            };
            let reasoned = kernel
                .reason
                .as_deref()
                .is_some_and(|r| !r.trim().is_empty());
            if over.loosens(class) && !reasoned {
                return Err(ParityError::LooseWithoutReason(name));
            }
            kernels.insert(name, class.overridden_by(&over));
        }
        Ok(Self {
            classes: raw.classes,
            kernels,
        })
    }

    /// Reads and parses the file at `path`
    ///
    /// # Errors
    ///
    /// When the file cannot be read, or as [`ToleranceFile::parse`]
    pub fn load(path: &Path) -> Result<Self, ParityError> {
        let text = std::fs::read_to_string(path).map_err(|source| ParityError::Io {
            path: path.to_owned(),
            source,
        })?;
        Self::parse(&text)
    }

    /// The tolerance of a class
    ///
    /// # Errors
    ///
    /// When the class is not defined
    pub fn class(&self, name: &str) -> Result<&Tolerance, ParityError> {
        self.classes
            .get(name)
            .ok_or_else(|| ParityError::UnknownClass(name.to_owned()))
    }

    /// The tolerance of a kernel by its entry-point name
    ///
    /// # Errors
    ///
    /// When the kernel has no entry: a kernel nobody measured has no tolerance
    pub fn tolerance_for(&self, kernel: &str) -> Result<Tolerance, ParityError> {
        self.kernels
            .get(kernel)
            .copied()
            .ok_or_else(|| ParityError::UnknownKernel(kernel.to_owned()))
    }

    /// Names of the kernels that have an entry, sorted
    pub fn kernel_names(&self) -> impl Iterator<Item = &str> {
        self.kernels.keys().map(String::as_str)
    }
}
