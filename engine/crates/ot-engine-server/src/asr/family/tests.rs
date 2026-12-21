//! One case per row of the routing table, and the S9-shaped rule: a language Parakeet lacks
//! never reaches it, whichever way it is asked for.

use ot_engine_asr::{Descriptors, LanguageScore, ModelDescriptor, Task};

use super::*;

type Res = Result<(), Box<dyn std::error::Error>>;

struct Set {
    turbo: ModelDescriptor,
    v3: ModelDescriptor,
    v2: ModelDescriptor,
}

fn set() -> Result<Set, Box<dyn std::error::Error>> {
    let d = Descriptors::embedded()?;
    Ok(Set {
        turbo: d.by_engine_id("whisper-large-v3-turbo")?.clone(),
        v3: d.by_engine_id("parakeet-tdt-0_6b-v3")?.clone(),
        v2: d.by_engine_id("parakeet-tdt-0_6b-v2")?.clone(),
    })
}

fn want(asked: Asked) -> Want {
    Want {
        asked,
        model: String::new(),
        whisper: String::new(),
        reroute: true,
        language: None,
        task: Task::Transcribe,
        hotwords: false,
    }
}

fn score(code: &str, probability: f32) -> LanguageScore {
    LanguageScore {
        code: code.to_owned(),
        probability,
    }
}

const MIN: f32 = 0.5;

/// The Whisper slot biases decoding with hotwords and neither Parakeet model does.
const BOOST: Boost<'static> = Boost {
    whisper: true,
    parakeet: &[false, false],
};

/// The route of `w` over a Whisper turbo plus both Parakeet models, the audio identified as
/// `lid` when the request alone did not settle it.
fn route(w: &Want, lid: &LanguageScore) -> Result<Choice, EngineError> {
    let s = set().map_err(|e| EngineError::Internal(e.to_string()))?;
    let loaded = [&s.v3, &s.v2];
    match first(w, &s.turbo, &loaded, BOOST)? {
        First::Done(c) => Ok(c),
        First::Probe(p) => after_probe(&p, lid, loaded[p.parakeet()], MIN),
    }
}

fn expect(c: Result<Choice, EngineError>, target: Target, reason: &str) {
    match c {
        Ok(c) => assert_eq!((c.target, c.reason.as_str()), (target, reason)),
        Err(e) => panic!("expected {target:?} {reason}, got {e:?}"),
    }
}

#[test]
fn row_1_whisper_asked_is_the_users_choice() {
    let w = Want {
        language: Some("ja".into()),
        ..want(Asked::Whisper)
    };
    expect(route(&w, &score("en", 0.9)), Target::Whisper, USER_CHOICE);
}

#[test]
fn row_2_auto_translate_is_whisper() {
    let w = Want {
        task: Task::Translate,
        ..want(Asked::Auto)
    };
    // The synthetic turbo cannot translate: the refusal is Whisper's, not a Parakeet route.
    let refused = route(&w, &score("en", 0.9));
    assert!(
        matches!(refused, Err(EngineError::InvalidArgument(_))),
        "{refused:?}"
    );
}

#[test]
fn row_3_auto_with_a_language_parakeet_lacks_is_whisper_without_a_probe() {
    let w = Want {
        language: Some("ja".into()),
        ..want(Asked::Auto)
    };
    expect(
        route(&w, &score("en", 0.99)),
        Target::Whisper,
        AUTO_LANGUAGE_NOT_SUPPORTED,
    );
}

#[test]
fn row_4_auto_with_a_confident_parakeet_language_runs_parakeet() {
    for language in [None, Some("de".to_owned())] {
        let w = Want {
            language,
            ..want(Asked::Auto)
        };
        expect(
            route(&w, &score("de", 0.8)),
            Target::Parakeet(0),
            AUTO_SPEED,
        );
    }
}

#[test]
fn row_5_parakeet_asked_with_a_confident_parakeet_language_is_the_users_choice() {
    expect(
        route(&want(Asked::Parakeet), &score("fr", 0.7)),
        Target::Parakeet(0),
        USER_CHOICE,
    );
}

#[test]
fn row_6_a_confident_foreign_language_goes_to_whisper_or_is_refused() {
    for asked in [Asked::Auto, Asked::Parakeet] {
        let c = route(&want(asked), &score("ja", 0.95)).expect("rerouted");
        assert_eq!(
            (c.target, c.reason.as_str(), c.redetect),
            (Target::Whisper, LID_UNSUPPORTED_LANGUAGE, true)
        );
        let fail = Want {
            reroute: false,
            ..want(asked)
        };
        let refused = route(&fail, &score("ja", 0.95));
        assert!(
            matches!(refused, Err(EngineError::InvalidArgument(_))),
            "{refused:?}"
        );
    }
}

#[test]
fn row_6_an_explicit_language_the_audio_contradicts_is_treated_the_same() {
    let w = Want {
        language: Some("en".into()),
        ..want(Asked::Parakeet)
    };
    let c = route(&w, &score("zh", 0.9)).expect("rerouted");
    assert_eq!(
        (c.target, c.reason.as_str()),
        (Target::Whisper, LID_UNSUPPORTED_LANGUAGE)
    );
}

#[test]
fn row_7_auto_and_an_unsure_language_is_whisper() {
    expect(
        route(&want(Asked::Auto), &score("de", 0.3)),
        Target::Whisper,
        LID_LOW_CONFIDENCE,
    );
}

#[test]
fn row_8_parakeet_asked_and_an_unsure_language_reroutes_or_stays() {
    expect(
        route(&want(Asked::Parakeet), &score("de", 0.3)),
        Target::Whisper,
        LID_LOW_CONFIDENCE,
    );
    let fail = Want {
        reroute: false,
        ..want(Asked::Parakeet)
    };
    expect(
        route(&fail, &score("de", 0.3)),
        Target::Parakeet(0),
        USER_CHOICE,
    );
}

#[test]
fn row_9_parakeet_asked_for_what_it_cannot_do_is_not_probed() {
    for w in [
        Want {
            task: Task::Translate,
            ..want(Asked::Parakeet)
        },
        Want {
            language: Some("ko".into()),
            ..want(Asked::Parakeet)
        },
    ] {
        // A probe that would say "German, sure" must not be consulted.
        expect(
            route(&w, &score("de", 1.0)),
            Target::Whisper,
            LID_UNSUPPORTED_LANGUAGE,
        );
        let fail = Want {
            reroute: false,
            ..w
        };
        let refused = route(&fail, &score("de", 1.0));
        assert!(
            matches!(refused, Err(EngineError::InvalidArgument(_))),
            "{refused:?}"
        );
    }
}

#[test]
fn a_named_model_picks_that_parakeet_and_its_own_language_set() {
    let v2 = Want {
        model: "parakeet-tdt-0_6b-v2".into(),
        ..want(Asked::Parakeet)
    };
    expect(
        route(&v2, &score("en", 0.9)),
        Target::Parakeet(1),
        USER_CHOICE,
    );
    // v2 is English only: German, however sure, is not its language.
    let c = route(&v2, &score("de", 0.9)).expect("rerouted");
    assert_eq!(
        (c.target, c.reason.as_str()),
        (Target::Whisper, LID_UNSUPPORTED_LANGUAGE)
    );
    let german = Want {
        language: Some("de".into()),
        ..v2
    };
    expect(
        route(&german, &score("de", 0.9)),
        Target::Whisper,
        LID_UNSUPPORTED_LANGUAGE,
    );
}

#[test]
fn no_parakeet_loaded_is_whisper_for_auto_and_refused_for_parakeet() -> Res {
    let s = set()?;
    let auto = first(&want(Asked::Auto), &s.turbo, &[], BOOST)?;
    assert_eq!(
        auto,
        First::Done(choice(Target::Whisper, PARAKEET_NOT_SERVED))
    );
    let ask = first(&want(Asked::Parakeet), &s.turbo, &[], BOOST)?;
    assert!(
        matches!(&ask, First::Done(c) if c.reason.ends_with("ran whisper-large-v3-turbo")),
        "{ask:?}"
    );
    let fail = Want {
        reroute: false,
        ..want(Asked::Parakeet)
    };
    assert!(matches!(
        first(&fail, &s.turbo, &[], BOOST),
        Err(EngineError::FailedPrecondition(_))
    ));
    Ok(())
}

#[test]
fn another_whisper_model_or_a_family_mismatch_is_not_served_or_invalid() -> Res {
    let s = set()?;
    let loaded = [&s.v3];
    let other = Want {
        model: "whisper-large-v3".into(),
        ..want(Asked::Whisper)
    };
    assert!(matches!(
        first(&other, &s.turbo, &loaded, BOOST)?,
        First::Done(c) if c.target == Target::Whisper && c.reason.contains("ran whisper-large-v3-turbo")
    ));
    let fail = Want {
        reroute: false,
        ..other
    };
    assert!(matches!(
        first(&fail, &s.turbo, &loaded, BOOST),
        Err(EngineError::FailedPrecondition(_))
    ));
    let mismatch = Want {
        model: "parakeet-tdt-0_6b-v3".into(),
        ..want(Asked::Whisper)
    };
    assert!(matches!(
        first(&mismatch, &s.turbo, &loaded, BOOST),
        Err(EngineError::InvalidArgument(_))
    ));
    Ok(())
}

#[test]
fn row_10_most_verify_probes_against_parakeet_reroute() -> Res {
    let s = set()?;
    let probes = |a: &str, b: &str, c: &str| [score(a, 0.9), score(b, 0.9), score(c, 0.9)];
    assert!(contradicts(&s.v3, &probes("ja", "ja", "en"), MIN));
    assert!(contradicts(&s.v3, &probes("ja", "zh", "ja"), MIN));
    assert!(
        !contradicts(&s.v3, &probes("ja", "en", "de"), MIN),
        "one of three"
    );
    assert!(
        !contradicts(&s.v3, &[score("ja", 0.2), score("ja", 0.3)], MIN),
        "unsure"
    );
    assert!(!contradicts(&s.v3, &[], MIN));
    Ok(())
}

#[test]
fn row_2b_auto_with_a_vocabulary_goes_to_whisper_when_parakeet_cannot_boost() {
    let w = Want {
        hotwords: true,
        ..want(Asked::Auto)
    };
    // Whatever the audio is, Parakeet would drop the vocabulary: no probe, and not Parakeet.
    expect(
        route(&w, &score("en", 0.99)),
        Target::Whisper,
        AUTO_VOCABULARY,
    );
    let german = Want {
        language: Some("de".into()),
        ..w
    };
    expect(
        route(&german, &score("de", 0.99)),
        Target::Whisper,
        AUTO_VOCABULARY,
    );
}

#[test]
fn a_vocabulary_does_not_move_a_job_that_names_parakeet() {
    let by_family = Want {
        hotwords: true,
        ..want(Asked::Parakeet)
    };
    expect(
        route(&by_family, &score("en", 0.9)),
        Target::Parakeet(0),
        USER_CHOICE,
    );
    let by_model = Want {
        model: "parakeet-tdt-0_6b-v2".into(),
        hotwords: true,
        ..want(Asked::Auto)
    };
    expect(
        route(&by_model, &score("en", 0.9)),
        Target::Parakeet(1),
        AUTO_SPEED,
    );
}

#[test]
fn a_vocabulary_without_a_boosting_whisper_or_a_non_boosting_parakeet_keeps_the_table() -> Res {
    let s = set()?;
    let loaded = [&s.v3];
    let w = Want {
        hotwords: true,
        ..want(Asked::Auto)
    };
    // Nothing better to move to: Whisper drops it too.
    let no_whisper_boost = Boost {
        whisper: false,
        parakeet: &[false],
    };
    assert!(matches!(
        first(&w, &s.turbo, &loaded, no_whisper_boost)?,
        First::Probe(_)
    ));
    // A Parakeet that does boost has no reason to move.
    let parakeet_boosts = Boost {
        whisper: true,
        parakeet: &[true],
    };
    assert!(matches!(
        first(&w, &s.turbo, &loaded, parakeet_boosts)?,
        First::Probe(_)
    ));
    // No vocabulary, no change.
    assert!(matches!(
        first(&want(Asked::Auto), &s.turbo, &loaded, BOOST)?,
        First::Probe(_)
    ));
    Ok(())
}

#[test]
fn the_vocabulary_is_unapplied_only_where_the_model_cannot_boost() {
    assert!(!vocabulary_dropped(false, false));
    assert!(!vocabulary_dropped(true, true));
    assert!(!vocabulary_dropped(false, true));
    assert!(vocabulary_dropped(true, false));
}

#[test]
fn the_deployments_whisper_is_chosen_only_where_no_model_is_named() -> Res {
    let s = set()?;
    let named = |whisper: &str, model: &str| Want {
        whisper: whisper.into(),
        model: model.into(),
        ..want(Asked::Auto)
    };
    // An on-demand model the engine serves (index 2 of its on-demand list) runs the Whisper leg.
    assert_eq!(
        whisper_choice(&named("whisper-small", ""), &s.turbo, Some(2))?,
        Some(2)
    );
    // The slot's own model, no name, or a request that names its model keep the slot.
    for w in [
        named("whisper-large-v3-turbo", ""),
        named("", ""),
        named("whisper-small", "parakeet-tdt-0_6b-v3"),
    ] {
        assert_eq!(whisper_choice(&w, &s.turbo, Some(2))?, None, "{w:?}");
    }
    // A chosen model that is not served fails, even where the request allows a reroute.
    let missing = named("whisper-medium", "");
    assert!(missing.reroute);
    assert!(matches!(
        whisper_choice(&missing, &s.turbo, None),
        Err(EngineError::FailedPrecondition(_))
    ));
    Ok(())
}
