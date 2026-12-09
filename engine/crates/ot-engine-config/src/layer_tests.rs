//! The four-layer order, with a synthetic profile so every layer can carry the key.

use proptest::prelude::*;

use crate::layer::Layer;
use crate::load::{DEFAULTS, build};

fn toml_layer(name: &str, value: Option<u64>) -> Layer {
    let text = value
        .map(|v| format!("[server]\nresult_cache_max = {v}\n"))
        .unwrap_or_default();
    Layer::from_toml(name.to_owned(), &text).unwrap()
}

proptest! {
    #[test]
    fn highest_layer_wins_across_all_four(
        profile in proptest::option::of(1u64..1000),
        file in proptest::option::of(1u64..1000),
        env in proptest::option::of(1u64..1000),
    ) {
        let layers = vec![
            Layer::from_toml("built-in defaults".into(), DEFAULTS).unwrap(),
            toml_layer("profile", profile),
            toml_layer("operator file", file),
            toml_layer("environment", env),
        ];
        let loaded = build(
            layers,
            Some("cpu"),
            &crate::load::Card {
                gpu: None,
                sizer: None,
            },
        ).unwrap();
        // The default is 512.
        prop_assert_eq!(u64::from(loaded.config.server.result_cache_max), env.or(file).or(profile).unwrap_or(512));
    }
}
