//! The model descriptor reader (Wave 2 plan section 2.5) on the committed three-model fixture.

use std::path::Path;

use ot_engine_asr::{DescriptorError, Descriptors, Family, LanguageSet, Runtime, Task, Tier};

const MIN: &str = include_str!("fixtures/models.min.json");

const REVISION: &str = "0123456789abcdef0123456789abcdef01234567";

#[test]
fn descriptors_min_fixture_parses() -> Result<(), DescriptorError> {
    let d = Descriptors::from_str(MIN)?;
    assert_eq!(d.all().len(), 3);

    let turbo = d.by_engine_id("whisper-large-v3-turbo")?;
    assert_eq!(turbo.family, Family::Whisper);
    assert_eq!(turbo.runtimes, [Runtime::Ct2]);
    assert_eq!(turbo.languages, LanguageSet::Named("whisper-99".to_owned()));
    assert!(turbo.supports(Task::Transcribe) && !turbo.supports(Task::Translate));

    let base_en = d.by_catalog_id("base.en")?;
    assert_eq!(base_en.engine_id, "whisper-base.en");
    assert_eq!(base_en.tier, Tier::Light);
    assert!(base_en.english_only);

    let parakeet = d.by_engine_id("parakeet-tdt-0_6b-v3")?;
    assert_eq!(parakeet.family, Family::Parakeet);
    assert_eq!(parakeet.timestamp_grid_ms, 80);
    assert_eq!(parakeet.timing_offset_ms, -40);
    assert!(matches!(&parakeet.languages, LanguageSet::Codes(c) if c.len() == 25));
    assert_eq!(parakeet.licence.id, "CC-BY-4.0");
    assert!(parakeet.speaks("de") && !parakeet.speaks("ja"));
    assert!(
        turbo.speaks("ja"),
        "a named set is every language of the family"
    );

    assert_eq!(
        d.by_engine_id("nope"),
        Err(DescriptorError::Unknown("nope".to_owned()))
    );
    Ok(())
}

#[test]
fn descriptors_reject_unknown_key() {
    let top = MIN.replacen("\"models\"", "\"extra\": 1, \"models\"", 1);
    assert!(matches!(
        Descriptors::from_str(&top),
        Err(DescriptorError::Parse(_))
    ));

    let model = MIN.replacen("\"tier\"", "\"vram_mb\": 3000, \"tier\"", 1);
    let err = Descriptors::from_str(&model);
    assert!(
        matches!(&err, Err(DescriptorError::Parse(m)) if m.contains("vram_mb")),
        "{err:?}"
    );

    let licence = MIN.replacen(
        "\"commercial_use\"",
        "\"gated\": true, \"commercial_use\"",
        1,
    );
    assert!(matches!(
        Descriptors::from_str(&licence),
        Err(DescriptorError::Parse(_))
    ));
}

#[test]
fn descriptors_reject_a_broken_document() {
    let schema = MIN.replacen("ot-engine-models/v1", "ot-engine-models/v2", 1);
    assert!(matches!(
        Descriptors::from_str(&schema),
        Err(DescriptorError::Invalid(_))
    ));

    let dup = MIN.replacen("\"base.en\"", "\"large-v3-turbo\"", 1);
    assert!(
        matches!(Descriptors::from_str(&dup), Err(DescriptorError::Invalid(m)) if m.contains("catalog_id"))
    );

    let family = MIN.replacen("\"family\": \"parakeet\"", "\"family\": \"wav2vec\"", 1);
    assert!(matches!(
        Descriptors::from_str(&family),
        Err(DescriptorError::Parse(_))
    ));

    let repo = MIN.replacen("nvidia/parakeet-tdt-0.6b-v3\"", "parakeet\"", 1);
    assert!(matches!(
        Descriptors::from_str(&repo),
        Err(DescriptorError::Invalid(_))
    ));
}

#[test]
fn cache_dir_uses_the_pinned_revision() -> Result<(), DescriptorError> {
    let d = Descriptors::from_str(MIN)?;
    let turbo = d.by_engine_id("whisper-large-v3-turbo")?;
    let hub = Path::new("/models/hf/hub");
    assert_eq!(
        turbo.cache_dir(hub, REVISION)?,
        hub.join("models--mobiuslabsgmbh--faster-whisper-large-v3-turbo")
            .join("snapshots")
            .join(REVISION)
    );
    for moving in ["main", "refs/pr/1", "../../etc", &REVISION.to_uppercase()] {
        assert_eq!(
            turbo.cache_dir(hub, moving),
            Err(DescriptorError::Revision(moving.to_owned())),
            "{moving}"
        );
    }
    Ok(())
}

#[test]
fn the_embedded_descriptors_parse() {
    assert!(Descriptors::embedded().is_ok());
}

#[test]
fn a_hosted_catalog_offers_exactly_the_commercially_usable_models() -> Result<(), DescriptorError> {
    let d = Descriptors::embedded()?;
    for m in d.all() {
        assert_eq!(
            m.offered_when_hosted(),
            m.licence.commercial_use,
            "{}",
            m.engine_id
        );
    }
    assert!(
        d.by_engine_id("whisper-large-v3-turbo")?
            .offered_when_hosted()
    );
    assert!(
        !d.by_engine_id("whisper-crisperwhisper")?
            .offered_when_hosted()
    );
    Ok(())
}
