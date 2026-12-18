//! The class order of a transition system, read from a component's `moves` file.
//!
//! `TransitionSystem.from_bytes` (`transition_system.pyx`) reads a msgpack map whose `moves`
//! entry is JSON `{action: {label: freq}}` and rebuilds the classes with `initialize_actions`:
//! actions in sorted key order; within one action, labels sorted by `(freq, label)` descending;
//! labels with a negative frequency are held back and added after all others, sorted the same
//! way, to every action that listed them. `add_action` skips an (action, label) pair already
//! present. The class index of every move is its position in that order, which is what the
//! model's output layer scores.

use crate::thinc_bytes::{as_map, get};
use crate::{Error, Result};

/// One move class: the action number of the transition system and its label.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct MoveClass {
    /// The action number (`SHIFT`, `REDUCE`, ... or `BEGIN`, `IN`, ...).
    pub action: u8,
    /// The label string; empty for unlabelled moves.
    pub label: String,
}

/// Reads the classes in spaCy's order. `accept` filters pairs the way a transition system's
/// `add_action` override does (the NER drops labelled `OUT` and every `MISSING`).
///
/// # Errors
/// [`Error::Config`] when the file is not the layout above.
pub(crate) fn read_moves(
    bytes: &[u8],
    accept: impl Fn(u8, &str) -> bool,
) -> Result<Vec<MoveClass>> {
    let mut reader = bytes;
    let root =
        rmpv::decode::read_value(&mut reader).map_err(|e| Error::Config(format!("moves: {e}")))?;
    let map = as_map(&root, "moves").map_err(|e| Error::Config(e.to_string()))?;
    let json = get(map, "moves")
        .and_then(rmpv::Value::as_str)
        .ok_or_else(|| Error::Config("moves entry missing".into()))?;
    let labels: serde_json::Map<String, serde_json::Value> =
        serde_json::from_str(json).map_err(|e| Error::Config(format!("moves JSON: {e}")))?;
    let mut actions: Vec<(&String, &serde_json::Value)> = labels.iter().collect();
    actions.sort_by(|a, b| a.0.cmp(b.0));

    let mut classes: Vec<MoveClass> = Vec::new();
    let mut held: Vec<(i64, String)> = Vec::new();
    let mut held_actions: Vec<(String, Vec<u8>)> = Vec::new();
    let add = |classes: &mut Vec<MoveClass>, action: u8, label: &str| {
        if accept(action, label)
            && !classes
                .iter()
                .any(|c| c.action == action && c.label == label)
        {
            classes.push(MoveClass {
                action,
                label: label.to_owned(),
            });
        }
    };
    for (key, freqs) in actions {
        let action: u8 = key
            .parse()
            .map_err(|_| Error::Config(format!("moves action {key} is not a number")))?;
        let mut sorted = freqs
            .as_object()
            .ok_or_else(|| Error::Config("moves labels are not a map".into()))?
            .iter()
            .map(|(label, freq)| {
                freq.as_i64()
                    .map(|f| (f, label.clone()))
                    .ok_or_else(|| Error::Config(format!("frequency of {label} is not an int")))
            })
            .collect::<Result<Vec<_>>>()?;
        sorted.sort();
        sorted.reverse();
        for (freq, label) in sorted {
            if freq < 0 {
                match held_actions.iter_mut().find(|(l, _)| *l == label) {
                    Some((_, list)) => list.push(action),
                    None => held_actions.push((label.clone(), vec![action])),
                }
                held.push((freq, label));
            } else {
                add(&mut classes, action, &label);
            }
        }
    }
    held.sort();
    held.reverse();
    for (_, label) in held {
        if let Some((_, list)) = held_actions.iter().find(|(l, _)| *l == label) {
            for action in list.clone() {
                add(&mut classes, action, &label);
            }
        }
    }
    Ok(classes)
}
