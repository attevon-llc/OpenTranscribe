//! The model components of `en_core_web_sm` 3.8.0 in pipeline order:
//! `tok2vec` → `tagger` → `parser` (+ `deprojectivize`) → `ner`. The attribute ruler and the
//! lemmatizer, which sit between the parser and the NER, set POS, morphology and lemmas only and
//! touch nothing the NER reads (it reads its own tok2vec, IS_SPACE and the parser's sentence
//! starts), so they live in `ot-spacy` (RF-S3) and run on this crate's output.

use std::path::Path;

use ndarray::Array2;

use crate::arc_eager::{ArcEager, Parse};
use crate::greedy::{Step, parse};
use crate::ner::Biluo;
use crate::nonproj::Tree;
use crate::parser_model::ParserModel;
use crate::state::{State, StateToken};
use crate::tagger::Tagger;
use crate::tok2vec::Tok2Vec;
use crate::{Error, Result, TokenFeatures};

/// An entity span over tokens.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Entity {
    /// First token.
    pub start: usize,
    /// One past the last token.
    pub end: usize,
    /// Label, e.g. `ORG`.
    pub label: String,
}

/// What the model components annotate on one document.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct NnDoc {
    /// Fine-grained tag of every token (`Token.tag_`).
    pub tags: Vec<String>,
    /// The parser's output before `deprojectivize`.
    pub projective: Parse,
    /// Absolute head of every token (`Token.head.i`).
    pub heads: Vec<usize>,
    /// Dependency label of every token (`Token.dep_`).
    pub deps: Vec<String>,
    /// `TokenC.sent_start` after the parse (1 starts a sentence, -1 does not).
    pub sent_starts: Vec<i8>,
    /// Entities, in document order.
    pub ents: Vec<Entity>,
}

/// Every step the parser and the NER took, for the oracle comparison and the margin report.
#[derive(Clone, Debug, Default)]
pub struct Trace {
    /// The shared tok2vec output.
    pub tok2vec: Option<Array2<f32>>,
    /// Tagger logits.
    pub tagger_scores: Option<Array2<f32>>,
    /// Parser steps.
    pub parser: Vec<Step>,
    /// NER steps.
    pub ner: Vec<Step>,
}

/// The four model components, loaded from the package directory.
#[derive(Clone, Debug)]
pub struct NnPipeline {
    tok2vec: Tok2Vec,
    tagger: Tagger,
    parser: ParserModel,
    parser_moves: ArcEager,
    ner: ParserModel,
    ner_moves: Biluo,
}

fn read(path: &Path) -> Result<Vec<u8>> {
    std::fs::read(path).map_err(|source| Error::Io {
        path: path.to_owned(),
        source,
    })
}

impl NnPipeline {
    /// Loads `tok2vec/model`, `tagger/{cfg,model}`, `parser/{model,moves}` and
    /// `ner/{model,moves}` from an unpacked `en_core_web_sm-3.8.0` directory.
    ///
    /// # Errors
    /// [`Error::Io`] for a missing file; [`Error::Structure`] or [`Error::Config`] when a file
    /// is not the shape `en_core_web_sm` 3.8.0 ships.
    pub fn load_dir(dir: &Path) -> Result<Self> {
        Self::load_with(|rel| read(&dir.join(rel)))
    }

    /// Loads the same files through `read`, which returns the bytes of a path relative to the
    /// package root (a directory, or a wheel already read into memory by `ot-spacy`).
    ///
    /// # Errors
    /// The error `read` returns; [`Error::Structure`] or [`Error::Config`] when a file is not
    /// the shape `en_core_web_sm` 3.8.0 ships.
    pub fn load_with(read: impl Fn(&str) -> Result<Vec<u8>>) -> Result<Self> {
        let tok2vec = Tok2Vec::from_model(&crate::thinc_bytes::ThincModel::from_bytes(&read(
            "tok2vec/model",
        )?)?)?;
        let tagger = Tagger::from_files(&read("tagger/model")?, &read("tagger/cfg")?)?;
        let parser = ParserModel::from_bytes(&read("parser/model")?)?;
        let parser_moves = ArcEager::from_moves(&read("parser/moves")?)?;
        let ner = ParserModel::from_bytes(&read("ner/model")?)?;
        let ner_moves = Biluo::from_moves(&read("ner/moves")?)?;
        let checks = [
            ("parser", parser.n_classes(), parser_moves.moves().len()),
            ("ner", ner.n_classes(), ner_moves.moves().len()),
        ];
        for (name, scored, moves) in checks {
            if scored != moves {
                return Err(Error::Structure(format!(
                    "{name} scores {scored} classes for {moves} moves"
                )));
            }
        }
        if ner.tok2vec().is_none() || parser.tok2vec().is_some() {
            return Err(Error::Structure(
                "expected a shared parser tok2vec and an own NER one".into(),
            ));
        }
        Ok(Self {
            tok2vec,
            tagger,
            parser,
            parser_moves,
            ner,
            ner_moves,
        })
    }

    /// The shared tok2vec.
    #[must_use]
    pub fn tok2vec(&self) -> &Tok2Vec {
        &self.tok2vec
    }

    /// The tagger.
    #[must_use]
    pub fn tagger(&self) -> &Tagger {
        &self.tagger
    }

    /// The parser model and its moves.
    #[must_use]
    pub fn parser(&self) -> (&ParserModel, &ArcEager) {
        (&self.parser, &self.parser_moves)
    }

    /// The NER model and its moves.
    #[must_use]
    pub fn ner(&self) -> (&ParserModel, &Biluo) {
        (&self.ner, &self.ner_moves)
    }

    /// Annotates one document.
    #[must_use]
    pub fn run(&self, tokens: &[TokenFeatures]) -> NnDoc {
        self.run_traced(tokens, None)
    }

    /// Annotates one document, recording every step when `trace` is given.
    #[must_use]
    pub fn run_traced(&self, tokens: &[TokenFeatures], mut trace: Option<&mut Trace>) -> NnDoc {
        let n = tokens.len();
        let tokvecs = self.tok2vec.forward(tokens);
        let tags = self
            .tagger
            .predict(tokvecs.view())
            .into_iter()
            .map(|c| self.tagger.labels()[c].clone())
            .collect();

        // spaCy's Doc marks only the first token as a sentence start before the parser.
        let mut state_tokens: Vec<StateToken> = tokens
            .iter()
            .map(|t| StateToken {
                is_space: t.is_space,
                ..StateToken::default()
            })
            .collect();
        if let Some(first) = state_tokens.first_mut() {
            first.sent_start = 1;
        }
        let pre = self
            .parser
            .precompute(self.parser.token_vectors(tokvecs.view()).view());
        let mut state = State::new(&state_tokens);
        parse(
            &self.parser,
            &pre,
            &self.parser_moves,
            &mut state,
            trace.as_deref_mut().map(|t| &mut t.parser),
        );
        let projective = self.parser_moves.annotations(&state);
        let mut tree = Tree::new(projective.heads.clone(), projective.deps.clone());
        let is_space: Vec<bool> = tokens.iter().map(|t| t.is_space).collect();
        tree.deprojectivize(&is_space);

        for (token, &start) in state_tokens.iter_mut().zip(&tree.sent_start) {
            token.sent_start = start;
        }
        let ner_t2v = self
            .ner
            .tok2vec()
            .map_or_else(|| Array2::zeros((n, 0)), |t2v| t2v.forward(tokens));
        let pre = self
            .ner
            .precompute(self.ner.token_vectors(ner_t2v.view()).view());
        let mut state = State::new(&state_tokens);
        parse(
            &self.ner,
            &pre,
            &self.ner_moves,
            &mut state,
            trace.as_deref_mut().map(|t| &mut t.ner),
        );
        let ents = self
            .ner_moves
            .entities(&state)
            .into_iter()
            .map(|(start, end, label)| Entity {
                start,
                end,
                label: self
                    .ner_moves
                    .labels()
                    .get(label)
                    .cloned()
                    .unwrap_or_default(),
            })
            .collect();

        if let Some(t) = trace {
            t.tagger_scores = Some(self.tagger.scores(tokvecs.view()));
            t.tok2vec = Some(tokvecs);
        }
        NnDoc {
            tags,
            projective,
            heads: tree.heads,
            deps: tree.deps,
            sent_starts: tree.sent_start,
            ents,
        }
    }
}
