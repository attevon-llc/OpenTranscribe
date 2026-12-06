//! The transition systems on their own: the oracle's move sequences, replayed through the Rust
//! state machines with no model, must give spaCy's valid-move sets at every step and spaCy's
//! annotations at the end. A numeric difference can therefore never hide a state-machine bug.

use ot_spacy_nn::arc_eager::ArcEager;
use ot_spacy_nn::greedy::TransitionSystem;
use ot_spacy_nn::ner::Biluo;
use ot_spacy_nn::nonproj::Tree;
use ot_spacy_nn::state::{State, StateToken};

use crate::common::{GoldenStep, TestResult, fixtures, goldens};

fn moves(component: &str) -> TestResult<Vec<u8>> {
    Ok(std::fs::read(
        fixtures().join("package").join(component).join("moves"),
    )?)
}

/// Replays the steps, checking the valid set before each one.
fn replay<T: TransitionSystem>(
    id: &str,
    system: &T,
    state: &mut State<'_>,
    steps: &[GoldenStep],
) -> TestResult {
    let mut valid = vec![false; system.n_moves()];
    for (i, step) in steps.iter().enumerate() {
        if state.is_final() {
            return Err(format!("{id}: state final before step {i}").into());
        }
        system.set_valid(state, &mut valid);
        let ours: Vec<usize> = (0..valid.len()).filter(|&c| valid[c]).collect();
        if ours != step.valid {
            return Err(format!(
                "{id}: valid moves at step {i}: {ours:?} != {:?}",
                step.valid
            )
            .into());
        }
        system.apply(state, step.action);
    }
    if !state.is_final() {
        return Err(format!("{id}: state not final after the oracle's steps").into());
    }
    Ok(())
}

#[test]
fn parser_replay_matches_spacy() -> TestResult {
    let system = ArcEager::from_moves(&moves("parser")?)?;
    assert_eq!(system.moves().len(), 106);
    for doc in goldens()? {
        let mut tokens: Vec<StateToken> = doc
            .is_space()
            .into_iter()
            .map(|is_space| StateToken {
                is_space,
                ..StateToken::default()
            })
            .collect();
        tokens[0].sent_start = 1;
        let mut state = State::new(&tokens);
        replay(&doc.id, &system, &mut state, &doc.parser_steps)?;
        let parse = system.annotations(&state);
        assert_eq!(parse.heads, doc.parse_projective.heads, "{}: heads", doc.id);
        assert_eq!(parse.deps, doc.parse_projective.deps, "{}: deps", doc.id);
        let mut tree = Tree::new(parse.heads, parse.deps);
        tree.deprojectivize(&doc.is_space());
        assert_eq!(
            tree.heads, doc.heads,
            "{}: heads after deprojectivize",
            doc.id
        );
        assert_eq!(tree.deps, doc.deps, "{}: deps after deprojectivize", doc.id);
        assert_eq!(
            tree.sent_start, doc.sent_starts,
            "{}: sentence starts",
            doc.id
        );
    }
    Ok(())
}

#[test]
fn the_goldens_exercise_deprojectivize_and_whitespace() -> TestResult {
    let docs = goldens()?;
    let lifted = docs
        .iter()
        .filter(|d| d.parse_projective.deps.iter().any(|l| l.contains("||")))
        .count();
    let spaces = docs.iter().filter(|d| d.is_space().contains(&true)).count();
    assert!(lifted >= 5, "only {lifted} goldens need deprojectivize");
    assert!(spaces >= 3, "only {spaces} goldens hold whitespace tokens");
    Ok(())
}

#[test]
fn ner_replay_matches_spacy() -> TestResult {
    let system = Biluo::from_moves(&moves("ner")?)?;
    assert_eq!(system.moves().len(), 74);
    for doc in goldens()? {
        let tokens: Vec<StateToken> = doc
            .is_space()
            .into_iter()
            .zip(&doc.sent_starts)
            .map(|(is_space, &sent_start)| StateToken {
                is_space,
                sent_start,
                ..StateToken::default()
            })
            .collect();
        let mut state = State::new(&tokens);
        replay(&doc.id, &system, &mut state, &doc.ner_steps)?;
        let ents: Vec<(usize, usize, String)> = system
            .entities(&state)
            .into_iter()
            .map(|(s, e, l)| (s, e, system.labels()[l].clone()))
            .collect();
        assert_eq!(ents, doc.ents, "{}: entities", doc.id);
    }
    Ok(())
}
