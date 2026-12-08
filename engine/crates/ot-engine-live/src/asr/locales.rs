//! [`Locales`]: the language prompts of a multilingual streaming model, and which one a session's
//! language opens its stream in.
//!
//! Nemotron 3.5 ASR Streaming is conditioned on a language prompt per stream: one of the locale
//! tags its card lists (`de-DE`, `pt-BR`), or `auto` for the model to identify the language (and
//! tag it, a special token scriptrs leaves out of the transcript). scriptrs opens a stream in one
//! of the tags of the model's prompt table (`StreamingModel::open_stream_in`). A session names a
//! BCP-47 language, often a bare primary subtag (`de`), so the engine resolves it here:
//!
//! 1. `auto` is `auto`, when the model identifies languages;
//! 2. a listed tag is itself, compared without case (`pt-br` is `pt-BR`);
//! 3. otherwise its primary subtag decides: the tag the model names for it (an alias, such as `pt`
//!    for `pt-PT`), else the first listed tag with that primary (`de-AT` opens in `de-DE`).
//!
//! The engine's [`LanguageCover`] is the same set of primaries, so every language the engine
//! says it serves resolves to a prompt.
//!
//! Docs: <https://docs.rs/scriptrs/0.5.1/scriptrs/struct.StreamingModel.html#method.open_stream_in>,
//! <https://huggingface.co/nvidia/nemotron-3.5-asr-streaming-0.6b> ("Supported Languages"),
//! <https://www.rfc-editor.org/rfc/rfc5646#section-2.1> (subtags; case carries no meaning).

use super::LanguageCover;

/// The prompts of a multilingual streaming model.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Locales {
    /// The locale tags served, as the model's prompt table spells them, in preference order.
    tags: Vec<String>,
    /// A primary subtag and the tag it opens in, where that is not the first listed tag with it.
    aliases: Vec<(String, String)>,
    /// Whether `auto` (the model identifies the language) is served.
    auto: bool,
}

fn primary(language: &str) -> String {
    language
        .split('-')
        .next()
        .unwrap_or(language)
        .to_ascii_lowercase()
}

impl Locales {
    /// `tags` in preference order, each `alias` a primary subtag and the tag it opens in, and
    /// whether `auto` is served. An alias whose tag is not listed is ignored.
    #[must_use]
    pub fn new<'a>(
        tags: impl IntoIterator<Item = &'a str>,
        aliases: impl IntoIterator<Item = (&'a str, &'a str)>,
        auto: bool,
    ) -> Self {
        let tags: Vec<String> = tags.into_iter().map(str::to_owned).collect();
        let aliases = aliases
            .into_iter()
            .filter(|(_, tag)| tags.iter().any(|t| t == tag))
            .map(|(p, tag)| (p.to_ascii_lowercase(), tag.to_owned()))
            .collect();
        Self {
            tags,
            aliases,
            auto,
        }
    }

    /// The prompt tag a session in `language` opens its stream in; `None` when the model does
    /// not serve the language.
    #[must_use]
    pub fn prompt(&self, language: &str) -> Option<&str> {
        if language == "auto" {
            return self.auto.then_some("auto");
        }
        if let Some(tag) = self.tags.iter().find(|t| t.eq_ignore_ascii_case(language)) {
            return Some(tag);
        }
        let primary = primary(language);
        self.aliases
            .iter()
            .find(|(p, _)| *p == primary)
            .map(|(_, tag)| tag.as_str())
            .or_else(|| {
                self.tags
                    .iter()
                    .find(|t| self::primary(t) == primary)
                    .map(String::as_str)
            })
    }

    /// The languages served: every primary subtag that resolves, and `auto` when served.
    #[must_use]
    pub fn cover(&self) -> LanguageCover {
        let mut codes: Vec<String> = self
            .tags
            .iter()
            .map(|t| primary(t))
            .chain(self.aliases.iter().map(|(p, _)| p.clone()))
            .collect();
        codes.sort_unstable();
        codes.dedup();
        LanguageCover {
            codes: Some(codes),
            auto: self.auto,
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn locales() -> Locales {
        Locales::new(
            [
                "en-US", "en-GB", "pt-BR", "pt-PT", "de-DE", "nb-NO", "nn-NO",
            ],
            [("pt", "pt-PT"), ("no", "nb-NO"), ("xx", "xx-XX")],
            true,
        )
    }

    #[test]
    fn a_listed_tag_opens_in_itself_whatever_its_case() {
        let l = locales();
        assert_eq!(l.prompt("en-GB"), Some("en-GB"));
        assert_eq!(l.prompt("pt-br"), Some("pt-BR"));
        assert_eq!(l.prompt("NN-no"), Some("nn-NO"));
    }

    #[test]
    fn a_bare_or_unlisted_language_opens_in_its_alias_or_first_tag() {
        let l = locales();
        assert_eq!(l.prompt("en"), Some("en-US"));
        assert_eq!(l.prompt("en-AU"), Some("en-US"));
        assert_eq!(l.prompt("pt"), Some("pt-PT"), "the model's own alias");
        assert_eq!(l.prompt("de-AT"), Some("de-DE"));
        assert_eq!(l.prompt("no"), Some("nb-NO"));
        assert_eq!(l.prompt("ja"), None);
        assert_eq!(
            l.prompt("xx"),
            None,
            "an alias of an unlisted tag is ignored"
        );
    }

    #[test]
    fn auto_is_served_only_by_a_model_that_identifies_languages() {
        assert_eq!(locales().prompt("auto"), Some("auto"));
        let fixed = Locales::new(["en-US"], [], false);
        assert_eq!(fixed.prompt("auto"), None);
        assert!(!fixed.cover().covers("auto"));
    }

    #[test]
    fn every_language_the_cover_serves_resolves_to_a_prompt() {
        let l = locales();
        let cover = l.cover();
        for language in [
            "en", "en-US", "en-NZ", "pt", "pt-AO", "de", "nb", "nn", "no", "auto", "ja", "xx",
        ] {
            assert_eq!(
                cover.covers(language),
                l.prompt(language).is_some(),
                "{language}"
            );
        }
    }
}
