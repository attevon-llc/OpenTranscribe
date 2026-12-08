//! The shipped preset layers (`engine/config/classes/`): a VRAM-budget class and the light Whisper
//! models. A class is a TOML layer applied over the GPU profile and under the operator file, named
//! by `gpu.classes`; unlike a profile it describes no card, so it applies to any of them.

use crate::error::ConfigError;

macro_rules! class_file {
    ($name:literal) => {
        (
            $name,
            include_str!(concat!("../../../config/classes/", $name, ".toml")),
        )
    };
}

const TABLE: &[(&str, &str)] = &[
    class_file!("vram-4g"),
    class_file!("light-tiny"),
    class_file!("light-tiny-en"),
    class_file!("light-base"),
    class_file!("light-base-en"),
    class_file!("light-small"),
    class_file!("light-small-en"),
    class_file!("light-distil-large-v3"),
];

/// The shipped class names.
#[must_use]
pub fn known_classes() -> Vec<&'static str> {
    TABLE.iter().map(|(name, _)| *name).collect()
}

/// The TOML text of a shipped class.
#[must_use]
pub fn class_text(name: &str) -> Option<&'static str> {
    TABLE
        .iter()
        .find(|(n, _)| *n == name)
        .map(|(_, text)| *text)
}

/// The class named `name`, or an error that lists the known ones.
///
/// # Errors
/// [`ConfigError::Profile`] for a name that is not a shipped class.
pub(crate) fn resolve(name: &str) -> Result<(&'static str, &'static str), ConfigError> {
    TABLE
        .iter()
        .find(|(n, _)| *n == name)
        .copied()
        .ok_or_else(|| {
            ConfigError::Profile(format!(
                "gpu.classes names `{name}`, which is not a shipped class; known classes: {}",
                known_classes().join(", ")
            ))
        })
}
