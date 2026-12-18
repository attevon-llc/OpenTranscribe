//! Layered loading: defaults < profile < classes < operator file < environment.
//!
//! Library: figment 0.10.19 (<https://docs.rs/figment/0.10.19/figment/>), chosen over `config`
//! because its errors carry the provider (here the layer name) and the key path, which is what
//! an operator needs when one layer of four is wrong.

use std::collections::BTreeMap;
use std::path::Path;

use figment::Figment;

use crate::classes;
use crate::env::{EnvSource, dict_from_env};
use crate::error::{ConfigError, Issue};
use crate::hash;
use crate::layer::Layer;
use crate::lease::{self, WhisperLease, WhisperLeaseSource, WhisperSizer};
use crate::pending::{PendingField, pending_fields};
use crate::profile::{GpuFacts, layer_text, resolve};
use crate::schema::EngineConfig;
use crate::validate::{BudgetSummary, validate_sized};

/// The compiled-in defaults.
pub const DEFAULTS: &str = include_str!("../../../config/defaults.toml");

/// What `load` reads.
pub struct LoadInputs<'a> {
    /// `<models volume>/engine/engine.toml`, if there is one.
    pub operator_file: Option<&'a Path>,
    /// Where `OT_ENGINE__*` variables come from.
    pub env: &'a dyn EnvSource,
    /// The card, from `ot-engine-gpu`; `None` on CPU.
    pub gpu: Option<GpuFacts>,
}

impl std::fmt::Debug for LoadInputs<'_> {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("LoadInputs")
            .field("operator_file", &self.operator_file)
            .finish_non_exhaustive()
    }
}

/// A loaded, validated configuration.
#[derive(Debug)]
pub struct Loaded {
    /// The effective configuration; `gpu.profile` holds the resolved profile name.
    pub config: EngineConfig,
    /// The resolved profile name.
    pub profile: String,
    /// sha256 of the canonical effective configuration.
    pub sha256: String,
    /// The layers that were merged, lowest first.
    pub sources: Vec<String>,
    /// Every key whose value in force the operator file or the environment sets, by the name of
    /// that layer (as in `sources`): measured or derived, the profile's or a class's value is
    /// not the one that serves.
    pub operator_values: BTreeMap<String, String>,
    /// Values still waiting for a measurement row.
    pub pending: Vec<PendingField>,
    /// The VRAM budget check.
    pub budget: BudgetSummary,
    /// Where the Whisper slot's `vram` figures come from: its export's dimensions when the caller
    /// passed a [`WhisperSizer`] and the slot is on the card, else the profile's rows.
    pub whisper_lease: WhisperLeaseSource,
}

impl Loaded {
    /// Refuse a configuration that still has pending values.
    ///
    /// # Errors
    /// One issue per pending key, naming the row it waits for.
    pub fn require_resolved(&self) -> Result<(), ConfigError> {
        if self.pending.is_empty() {
            return Ok(());
        }
        Err(ConfigError::Invalid(
            self.pending
                .iter()
                .map(|p| Issue {
                    key_path: p.key_path.clone(),
                    value: String::new(),
                    layer: p.layer.clone(),
                    message: format!("pending {}", p.row),
                })
                .collect(),
        ))
    }
}

/// Load the layers, resolve the profile, deserialise strictly and validate.
///
/// # Errors
/// [`ConfigError`] naming the key path, the value and the layer of every problem found.
pub fn load(inputs: &LoadInputs<'_>) -> Result<Loaded, ConfigError> {
    load_with(inputs, None)
}

/// [`load`], with the Whisper slot's VRAM lease sized by `sizer` from the model's dimensions: the
/// slot's `vram` rows, the derived profile's placement and the budget check all use that lease
/// (see [`WhisperSizer`]) instead of the profile's hand-kept rows.
///
/// # Errors
/// [`ConfigError`] as for [`load`].
pub fn load_with(
    inputs: &LoadInputs<'_>,
    sizer: Option<&dyn WhisperSizer>,
) -> Result<Loaded, ConfigError> {
    let operator = match inputs.operator_file {
        Some(path) => Some(read_operator(path)?.by_operator()),
        None => None,
    };
    let env = Layer::from_env(dict_from_env(inputs.env).map_err(ConfigError::Invalid)?);
    let requested = requested_profile(operator.as_ref(), &env)?;
    let name = resolve(&requested, inputs.gpu.as_ref())?;
    let classes = requested_classes(operator.as_ref(), &env)?;
    assemble(
        Some(&name),
        &classes,
        (operator, Some(env)),
        &Card {
            gpu: inputs.gpu.as_ref(),
            sizer,
        },
    )
}

/// Validate one file as a layer over the defaults (and over its own named profile, if it names
/// one). A profile file has no `gpu.profile`, so it is checked over the defaults alone. No
/// environment is read and no card is known, so the card-total check is skipped.
///
/// # Errors
/// [`ConfigError`] as for [`load`].
pub fn check_file(path: &Path) -> Result<Loaded, ConfigError> {
    check_file_with(path, None)
}

/// [`check_file`], with the Whisper slot sized by `sizer` as [`load_with`] does.
///
/// # Errors
/// [`ConfigError`] as for [`load`].
pub fn check_file_with(
    path: &Path,
    sizer: Option<&dyn WhisperSizer>,
) -> Result<Loaded, ConfigError> {
    let file = read_operator(path)?;
    let requested = requested_profile(Some(&file), &Layer::from_env(Default::default()))?;
    let profile = (requested != "auto")
        .then(|| resolve(&requested, None))
        .transpose()?;
    let classes = requested_classes(Some(&file), &Layer::from_env(Default::default()))?;
    // Over a profile it names, the file is an operator's; otherwise it may be a profile itself,
    // whose derived keys are its own.
    let file = if profile.is_some() {
        file.by_operator()
    } else {
        file
    };
    assemble(
        profile.as_deref(),
        &classes,
        (Some(file), None),
        &Card { gpu: None, sizer },
    )
}

/// The built-in defaults alone (no profile, operator file or environment): what provisioning,
/// which runs before any deployment's configuration exists, reads the engine's defaults from.
///
/// # Errors
/// [`ConfigError`] as for [`load`]; only a broken `defaults.toml` gives one.
pub fn built_in() -> Result<EngineConfig, ConfigError> {
    assemble(
        None,
        &[],
        (None, None),
        &Card {
            gpu: None,
            sizer: None,
        },
    )
    .map(|loaded| loaded.config)
}

fn read_operator(path: &Path) -> Result<Layer, ConfigError> {
    let shown = path.display().to_string();
    let text = std::fs::read_to_string(path).map_err(|source| ConfigError::Io {
        path: shown.clone(),
        source,
    })?;
    Layer::from_toml(format!("operator file {shown}"), &text)
        .map_err(|i| ConfigError::Invalid(vec![i]))
}

fn requested_profile(operator: Option<&Layer>, env: &Layer) -> Result<String, ConfigError> {
    let mut probe = Figment::new().merge(defaults_layer()?);
    if let Some(layer) = operator {
        probe = probe.merge(layer.clone());
    }
    probe = probe.merge(env.clone());
    probe
        .extract_inner::<String>("gpu.profile")
        .map_err(|e| ConfigError::Invalid(issues_from(&probe, &e)))
}

/// `gpu.classes` as the defaults, the operator file and the environment set it (a profile or a
/// class never names classes).
fn requested_classes(operator: Option<&Layer>, env: &Layer) -> Result<Vec<String>, ConfigError> {
    let mut probe = Figment::new().merge(defaults_layer()?);
    if let Some(layer) = operator {
        probe = probe.merge(layer.clone());
    }
    probe = probe.merge(env.clone());
    probe
        .extract_inner::<Vec<String>>("gpu.classes")
        .map_err(|e| ConfigError::Invalid(issues_from(&probe, &e)))
}

fn defaults_layer() -> Result<Layer, ConfigError> {
    Layer::from_toml("built-in defaults".to_owned(), DEFAULTS)
        .map_err(|i| ConfigError::Invalid(vec![i]))
}

/// What a load knows of the machine it loads for: the card, and the sizer of the Whisper slot.
pub(crate) struct Card<'a> {
    pub(crate) gpu: Option<&'a GpuFacts>,
    pub(crate) sizer: Option<&'a dyn WhisperSizer>,
}

fn assemble(
    profile: Option<&str>,
    classes: &[String],
    (operator, env): (Option<Layer>, Option<Layer>),
    card: &Card<'_>,
) -> Result<Loaded, ConfigError> {
    // Everything above the profile: its lane and export, which a derived profile is placed
    // against, are set here.
    let mut above = Vec::new();
    for name in classes {
        let (name, text) = classes::resolve(name)?;
        above.push(
            Layer::from_toml(format!("class {name}"), text)
                .map_err(|i| ConfigError::Invalid(vec![i]))?,
        );
    }
    above.extend(operator);
    above.extend(env);
    let mut layers = vec![defaults_layer()?];
    if let Some(name) = profile {
        let text = {
            let sized = derived_lease(&layers, &above, card.sizer);
            layer_text(
                name,
                sized
                    .as_ref()
                    .map(|f| f as &dyn Fn(bool) -> Option<WhisperLease>),
            )?
        };
        layers.push(
            Layer::from_toml(format!("profile {name}"), &text)
                .map_err(|i| ConfigError::Invalid(vec![i]))?,
        );
    }
    layers.extend(above);
    build(layers, profile, card)
}

/// The Whisper slot's lease as a derived profile asks for it, by whether the lane reads the
/// device PCM arena: sized by `sizer` over the slot the layers below the profile configure.
/// `None` without a sizer, or when those layers alone do not deserialise (the full build reports why).
fn derived_lease<'a>(
    base: &'a [Layer],
    above: &'a [Layer],
    sizer: Option<&'a dyn WhisperSizer>,
) -> Option<impl Fn(bool) -> Option<WhisperLease> + 'a> {
    let sizer = sizer?;
    let figment = base
        .iter()
        .chain(above)
        .cloned()
        .fold(Figment::new(), Figment::merge);
    let probe: EngineConfig = figment.extract().ok()?;
    if !lease::on_the_card(&probe.models.whisper_large_v3_turbo) {
        return None;
    }
    let capture = lease::decode_capture(&probe);
    Some(move |device_input| {
        sizer
            .size(&probe.models.whisper_large_v3_turbo, device_input, capture)
            .ok()
    })
}

pub(crate) fn build(
    layers: Vec<Layer>,
    profile: Option<&str>,
    card: &Card<'_>,
) -> Result<Loaded, ConfigError> {
    let (gpu, sizer) = (card.gpu, card.sizer);
    let sources = layers.iter().map(|l| l.name().to_owned()).collect();
    let operator_layers: Vec<String> = layers
        .iter()
        .filter(|l| l.is_operator())
        .map(|l| l.name().to_owned())
        .collect();
    let operator_keys: Vec<String> = layers
        .iter()
        .filter(|l| l.is_operator())
        .flat_map(Layer::leaf_keys)
        .collect();
    let figment = layers.into_iter().fold(Figment::new(), Figment::merge);
    let mut config: EngineConfig = figment
        .extract()
        .map_err(|e| ConfigError::Invalid(issues_from(&figment, &e)))?;
    let resolved = profile.unwrap_or("(unnamed)").to_owned();
    config.gpu.profile.clone_from(&resolved);
    let origin = |key: &str| layer_of(&figment, key);
    let whisper_lease = lease::apply(&mut config, sizer);
    let budget = validate_sized(
        &config,
        gpu,
        &origin,
        whisper_lease.lease().map(|l| l.smallest_mb),
    )
    .map_err(ConfigError::Invalid)?;
    let pending = pending_fields(&config, &origin);
    let operator_values = operator_keys
        .into_iter()
        .filter_map(|key| {
            let layer = origin(&key);
            operator_layers.contains(&layer).then_some((key, layer))
        })
        .collect();
    Ok(Loaded {
        sha256: hash::sha256(&config),
        config,
        profile: resolved,
        sources,
        operator_values,
        pending,
        budget,
        whisper_lease,
    })
}

/// The layer a key's value came from.
pub(crate) fn layer_of(figment: &Figment, key: &str) -> String {
    figment
        .find_metadata(key)
        .map_or_else(|| "unknown layer".to_owned(), |m| m.name.to_string())
}

/// Map a figment error chain to one issue per error.
fn issues_from(figment: &Figment, error: &figment::Error) -> Vec<Issue> {
    error
        .clone()
        .into_iter()
        .map(|e| {
            let keys: Vec<&str> = e.path.iter().map(String::as_str).collect();
            let key_path = keys.join(".");
            let layer = e.metadata.as_ref().map_or_else(
                || layer_of(figment, &key_path),
                |m| {
                    let shown = m.interpolate(&figment::Profile::Default, &keys);
                    if shown == key_path {
                        m.name.to_string()
                    } else {
                        format!("{} {shown}", m.name)
                    }
                },
            );
            Issue {
                key_path,
                value: String::new(),
                layer,
                message: e.kind.to_string(),
            }
        })
        .collect()
}
