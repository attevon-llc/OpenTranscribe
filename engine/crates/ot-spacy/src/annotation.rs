//! The per-token annotations the pipeline components write (`TokenC` fields in
//! `spacy/structs.pxd`): tag, POS, morphology, lemma, head, dependency label, sentence start.

/// One token's annotations.
#[derive(Debug, Clone, Default, PartialEq, Eq)]
pub struct Annotation {
    /// `Token.tag_` (`""` when unset).
    pub tag: String,
    /// `Token.pos_` (`""` when unset).
    pub pos: String,
    /// The morphological analysis key string (normalized, `_` for the empty analysis); `None`
    /// when never set (`Token.has_morph()` is false). See `crate::morphology::display`.
    pub morph: Option<String>,
    /// `Token.lemma_`; `None` until the attribute ruler or the lemmatizer sets it.
    pub lemma: Option<String>,
    /// Absolute index of the head (`Token.head.i`).
    pub head: usize,
    /// `Token.dep_` (`""` when unset).
    pub dep: String,
    /// `TokenC.sent_start`: 1 starts a sentence, -1 does not, 0 unknown.
    pub sent_start: i8,
}

impl Annotation {
    /// `str(token.morph)`.
    pub(crate) fn morph_str(&self) -> &str {
        crate::morphology::display(self.morph.as_deref())
    }

    /// `token.lemma_` (`""` when unset).
    pub fn lemma_str(&self) -> &str {
        self.lemma.as_deref().unwrap_or("")
    }
}
