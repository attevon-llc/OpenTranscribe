//! The languages each streaming model set transcribes, as the live engine gates sessions on them
//! and opens their streams.
//!
//! - Nemotron Speech Streaming EN: English, no prompt.
//! - Nemotron 3.5 ASR Streaming: the 32 language-locales its card says transcribe out of the box
//!   ("Supported Languages": 19 transcription-ready and 13 broad-coverage), each a tag of the
//!   model's prompt table, and `auto`, in which the model identifies the language itself. The
//!   card's 8 adaptation-ready locales (el-GR, lt-LT, lv-LV, mt-MT, sl-SI, he-IL, th-TH, nn-NO)
//!   are left out: they need fine-tuning on in-domain data before they transcribe. A bare language
//!   opens in the tag the model's own prompt table gives it where it has one (`en`, `es`, `fr`,
//!   `pt`), otherwise in its first tag below; `no` (Norwegian) opens in Bokmål, the card's ready
//!   Norwegian locale (the table's own `no` prompt is not on the card).
//!
//! Docs: <https://huggingface.co/nvidia/nemotron-3.5-asr-streaming-0.6b> ("Supported Languages";
//! "Automatic language detection"), the `model_defaults.prompt_dictionary` of its
//! `model_config.yaml` (the converted `prompt.dictionary`, see `models::nemo`).

use ot_engine_config::LiveStreamingSet;
use ot_engine_live::asr::LanguageCover;
use ot_engine_live::asr::locales::Locales;
use ot_engine_live::asr::streaming::StreamingLanguages;

/// The locale tags of Nemotron 3.5 ASR Streaming that transcribe out of the box, in the card's
/// order: transcription-ready, then broad-coverage.
const NEMOTRON_35_LOCALES: [&str; 32] = [
    "en-US", "en-GB", "es-US", "es-ES", "fr-FR", "fr-CA", "it-IT", "pt-BR", "pt-PT", "nl-NL",
    "de-DE", "tr-TR", "ru-RU", "ar-AR", "hi-IN", "ja-JP", "ko-KR", "vi-VN", "uk-UA", "pl-PL",
    "sv-SE", "cs-CZ", "nb-NO", "da-DK", "bg-BG", "fi-FI", "hr-HR", "sk-SK", "zh-CN", "hu-HU",
    "ro-RO", "et-EE",
];

/// A bare language and the tag it opens in, where that is not its first tag above.
const NEMOTRON_35_ALIASES: [(&str, &str); 2] = [("pt", "pt-PT"), ("no", "nb-NO")];

/// The languages `set` transcribes.
#[must_use]
pub fn languages(set: LiveStreamingSet) -> StreamingLanguages {
    match set {
        LiveStreamingSet::NemotronEn => StreamingLanguages::Single(LanguageCover::only(["en"])),
        LiveStreamingSet::Nemotron35 => StreamingLanguages::Prompted(Locales::new(
            NEMOTRON_35_LOCALES,
            NEMOTRON_35_ALIASES,
            true,
        )),
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::models::nemo;

    #[test]
    fn every_locale_is_a_prompt_of_the_converted_model_and_a_bare_one_opens_as_the_model_says() {
        let prompts = nemo::prompt_dictionary("nemotron-3.5-asr-streaming-0.6b");
        for tag in NEMOTRON_35_LOCALES {
            assert!(prompts.contains_key(tag), "{tag}");
        }
        assert!(prompts.contains_key("auto"));
        let StreamingLanguages::Prompted(locales) = languages(LiveStreamingSet::Nemotron35) else {
            panic!("the multilingual set is prompted")
        };
        // Wherever the model's table names a bare language it serves, it opens in the same prompt
        // here; `no` excepted, whose prompt is not on the card.
        for (name, index) in &prompts {
            if !name.contains('-')
                && !["auto", "no"].contains(&name.as_str())
                && let Some(tag) = locales.prompt(name)
            {
                assert_eq!(prompts[tag], *index, "{name} opens in {tag}");
            }
        }
        assert_eq!(locales.prompt("no"), Some("nb-NO"));
        assert_eq!(locales.prompt("auto"), Some("auto"));
    }

    #[test]
    fn the_english_set_serves_english_only_and_the_multilingual_one_its_locales_and_auto() {
        let en = languages(LiveStreamingSet::NemotronEn);
        let StreamingLanguages::Single(cover) = &en else {
            panic!("the English set opens without a prompt")
        };
        assert!(cover.covers("en-GB") && !cover.covers("de") && !cover.covers("auto"));
        let StreamingLanguages::Prompted(locales) = languages(LiveStreamingSet::Nemotron35) else {
            panic!("the multilingual set is prompted")
        };
        let cover = locales.cover();
        for language in ["de", "ja", "zh", "nb", "no", "et", "pt-BR", "auto"] {
            assert!(cover.covers(language), "{language}");
        }
        for language in ["af", "sw", "ka"] {
            assert!(!cover.covers(language), "{language} is not on the card");
        }
        // The card's adaptation-ready locales need fine-tuning before they transcribe.
        for language in ["el", "lt", "lv", "mt", "sl", "he", "th", "nn", "nn-NO"] {
            assert!(
                !cover.covers(language),
                "{language} is adaptation-ready only"
            );
        }
    }
}
