//! The token attributes this crate computes, with spaCy's attribute ids (`spacy/attrs.pyx`).
//!
//! An attribute id is the attribute name's symbol id, so `Attr::Orth.id()` is
//! `string_id("ORTH")` = 65; `Doc::to_array` (`spacy/tokens/doc.pyx`) returns, per token, the
//! value `Token.get_struct_attr` gives (`spacy/tokens/token.pxd:36-60`): a string id for the
//! string attributes, 0 or 1 for the flags.

/// A token attribute the tokenizer stage produces.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
pub enum Attr {
    /// `IS_PUNCT`: every character is in a Unicode punctuation category.
    IsPunct,
    /// `IS_SPACE`: the text is all whitespace.
    IsSpace,
    /// `LIKE_NUM`: the English `like_num` getter.
    LikeNum,
    /// `IS_STOP`: the lowercased text is an English stop word.
    IsStop,
    /// `ORTH`: the verbatim text.
    Orth,
    /// `LOWER`: `str.lower()` of the text.
    Lower,
    /// `NORM`: the token's norm (a tokenizer exception's NORM, else the lexeme's).
    Norm,
    /// `SHAPE`: `word_shape` of the text.
    Shape,
    /// `PREFIX`: the first character.
    Prefix,
    /// `SUFFIX`: the last three characters.
    Suffix,
    /// `SPACY`: whether one space follows the token.
    Spacy,
}

impl Attr {
    /// Every attribute, in the order the oracle digests them (`dump_tokens.py DIGEST_ATTRS`).
    pub const ALL: [Self; 11] = [
        Self::Orth,
        Self::Lower,
        Self::Norm,
        Self::Prefix,
        Self::Suffix,
        Self::Shape,
        Self::IsSpace,
        Self::Spacy,
        Self::IsPunct,
        Self::IsStop,
        Self::LikeNum,
    ];

    /// spaCy's attribute id (its symbol id).
    #[cfg(test)]
    pub(crate) const fn id(self) -> u64 {
        match self {
            Self::IsPunct => 5,
            Self::IsSpace => 6,
            Self::LikeNum => 10,
            Self::IsStop => 12,
            Self::Orth => 65,
            Self::Lower => 66,
            Self::Norm => 67,
            Self::Shape => 68,
            Self::Prefix => 69,
            Self::Suffix => 70,
            Self::Spacy => 81,
        }
    }

    /// spaCy's attribute name, e.g. `"NORM"`.
    pub const fn name(self) -> &'static str {
        match self {
            Self::IsPunct => "IS_PUNCT",
            Self::IsSpace => "IS_SPACE",
            Self::LikeNum => "LIKE_NUM",
            Self::IsStop => "IS_STOP",
            Self::Orth => "ORTH",
            Self::Lower => "LOWER",
            Self::Norm => "NORM",
            Self::Shape => "SHAPE",
            Self::Prefix => "PREFIX",
            Self::Suffix => "SUFFIX",
            Self::Spacy => "SPACY",
        }
    }

    /// The attribute with spaCy's `name`, if this crate computes it.
    pub fn from_name(name: &str) -> Option<Self> {
        Self::ALL.into_iter().find(|a| a.name() == name)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::strings::symbol_id;

    #[test]
    fn ids_are_the_symbol_ids_of_the_names() {
        for attr in Attr::ALL {
            assert_eq!(symbol_id(attr.name()), Some(attr.id()), "{attr:?}");
            assert_eq!(Attr::from_name(attr.name()), Some(attr));
        }
    }
}
