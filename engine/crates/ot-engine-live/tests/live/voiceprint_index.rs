//! The host index: parity with the batch matcher and the GPU oracle, deletion, normalisation.

use ot_engine_gpu::topk::topk_reference;
use ot_engine_live::voiceprint::index::{
    IndexError, QueryError, RowRejected, UnitQuery, VoiceprintIndex, check_model,
};
use ot_engine_live::voiceprint::source::{DIM, ModelPin, ProfileChunk};

use super::voiceprint_common::{bands, pin, row, rows, unit, uuid};

fn index_of(count: u128) -> VoiceprintIndex {
    let mut index = VoiceprintIndex::new("o:-".to_owned(), vec![1; 16], bands(), 1000);
    assert_eq!(index.upsert_all(&rows(count)), Ok(0));
    index
}

fn query(seed: u64) -> UnitQuery {
    UnitQuery::from_sum(&unit(seed)).unwrap()
}

#[test]
fn a_deleted_row_never_matches_even_asked_for_with_its_own_vector() {
    let mut index = index_of(5);
    let own = unit(102);
    let before = index.lookup(&[UnitQuery::from_sum(&own).unwrap()]);
    assert_eq!(before[0].first.map(|h| h.profile), Some(uuid(2)));

    assert!(index.remove(&uuid(2)));

    let after = index.lookup(&[UnitQuery::from_sum(&own).unwrap()]);
    for hit in [after[0].first, after[0].second].into_iter().flatten() {
        assert_ne!(hit.profile, uuid(2));
    }
    assert!(!index.is_live(&uuid(2)));
}

#[test]
fn scores_are_raw_cosine_and_the_query_is_normalised() {
    let index = index_of(8);
    let q = unit(104);
    let scaled: Vec<f32> = q.iter().map(|x| x * 7.3).collect();
    let (a, b) = (
        index.lookup(&[UnitQuery::from_sum(&q).unwrap()]),
        index.lookup(&[UnitQuery::from_sum(&scaled).unwrap()]),
    );
    let (a, b) = (a[0].first.unwrap(), b[0].first.unwrap());
    assert_eq!(a.profile, uuid(4));
    assert_eq!(a.profile, b.profile);
    assert!(
        (a.score - 1.0).abs() < 1e-4,
        "own vector scores {}",
        a.score
    );
    assert!((a.score - b.score).abs() < 1e-5);
}

#[test]
fn a_query_that_cannot_be_normalised_is_refused() {
    assert_eq!(UnitQuery::from_sum(&[1.0; 3]), Err(QueryError::Length(3)));
    assert_eq!(
        UnitQuery::from_sum(&[0.0; DIM]),
        Err(QueryError::NoDirection)
    );
    let mut nan = unit(1);
    nan[7] = f32::NAN;
    assert_eq!(UnitQuery::from_sum(&nan), Err(QueryError::NotFinite));
}

#[test]
fn the_golden_cases_of_the_batch_matcher_agree_with_the_live_index() {
    let golden: serde_json::Value =
        serde_json::from_str(include_str!("../fixtures/voiceprint/voiceprint.json")).unwrap();
    let vec_of = |v: &serde_json::Value| -> Vec<f32> {
        v.as_array()
            .unwrap()
            .iter()
            .map(|x| x.as_f64().unwrap() as f32)
            .collect()
    };
    let mut index = VoiceprintIndex::new("o:-".to_owned(), vec![1; 16], bands(), 1000);
    for (n, p) in golden["profiles"].as_array().unwrap().iter().enumerate() {
        let raw = vec_of(p);
        let norm = raw.iter().map(|x| x * x).sum::<f32>().sqrt();
        let unit: Vec<f32> = raw.iter().map(|x| x / norm).collect();
        index.upsert(&row(n as u128, 1, &unit)).unwrap();
    }
    for case in golden["cases"].as_array().unwrap() {
        let q = UnitQuery::from_sum(&vec_of(&case["query"])).unwrap();
        let got = index.lookup(&[q]).remove(0);
        let want = case["top"].as_array().unwrap();
        for (hit, w) in [got.first, got.second].into_iter().zip(want) {
            let hit = hit.unwrap();
            assert_eq!(
                hit.profile,
                uuid(w["profile"].as_u64().unwrap().into()),
                "{}",
                case["name"]
            );
            let cosine = w["cosine"].as_f64().unwrap() as f32;
            assert!(
                (hit.score - cosine).abs() < 1e-5,
                "{}: {} against {}",
                case["name"],
                hit.score,
                cosine
            );
        }
    }
}

#[test]
fn the_selection_equals_the_gpu_reference_on_random_data() {
    let count = 300_u128;
    let index = index_of(count);
    let queries: Vec<UnitQuery> = (0..12).map(|s| query(5_000 + s)).collect();
    let profiles: Vec<Vec<f32>> = (0..count).map(|n| unit(n as u64 + 100)).collect();
    let mut scores = Vec::new();
    for s in 0..12_u64 {
        let q = unit(5_000 + s);
        for p in &profiles {
            scores.push(q.iter().zip(p).map(|(a, b)| a * b).sum::<f32>());
        }
    }
    let oracle = topk_reference(&scores, 12, count as usize, 2).unwrap();
    for (r, got) in index.lookup(&queries).iter().enumerate() {
        for (s, hit) in [got.first, got.second].into_iter().enumerate() {
            let hit = hit.unwrap();
            assert_eq!(hit.profile, uuid(u128::from(oracle.ids[r * 2 + s])));
            assert!((hit.score - oracle.scores[r * 2 + s]).abs() < 1e-5);
        }
    }
}

#[test]
fn equal_scores_go_to_the_lower_row_as_the_reference_does() {
    let mut index = VoiceprintIndex::new("o:-".to_owned(), vec![1; 16], bands(), 10);
    let v = unit(9);
    index.upsert(&row(0, 1, &v)).unwrap();
    index.upsert(&row(1, 1, &v)).unwrap();
    let top = index.lookup(&[UnitQuery::from_sum(&v).unwrap()]).remove(0);
    assert_eq!(top.first.unwrap().profile, uuid(0));
    assert_eq!(top.second.unwrap().profile, uuid(1));
}

#[test]
fn an_upsert_replaces_in_place_and_a_new_profile_finds_its_row() {
    let mut index = index_of(4);
    index.upsert(&row(1, 2, &unit(777))).unwrap();
    assert_eq!(index.len(), 4);
    assert_eq!(index.version_of(&uuid(1)), Some(2));
    let found = index.lookup(&[query(777)]).remove(0);
    assert_eq!(found.first.unwrap().profile, uuid(1));

    index.remove(&uuid(0));
    index.upsert(&row(9, 1, &unit(900))).unwrap();
    assert_eq!(index.len(), 4);
    assert_eq!(
        index.lookup(&[query(900)])[0].first.unwrap().profile,
        uuid(9)
    );
}

#[test]
fn compaction_keeps_every_live_row_and_drops_the_free_ones() {
    let mut index = index_of(100);
    for n in 0..30 {
        assert!(index.remove(&uuid(n)));
    }
    assert_eq!(index.len(), 70);
    for n in 30..100_u128 {
        let top = index
            .lookup(&[query(n as u64 + 100)])
            .remove(0)
            .first
            .unwrap();
        assert_eq!(top.profile, uuid(n));
        assert!((top.score - 1.0).abs() < 1e-4);
    }
}

#[test]
fn a_row_that_breaks_the_contract_is_skipped_not_loaded() {
    let mut index = VoiceprintIndex::new("o:-".to_owned(), vec![1; 16], bands(), 10);
    let mut loud = unit(1);
    loud.iter_mut().for_each(|x| *x *= 2.0);
    let mut nan = unit(2);
    nan[0] = f32::NAN;
    let batch = [
        row(0, 1, &unit(3)),
        row(1, 1, &loud),
        row(2, 1, &nan),
        row(3, 1, &unit(4)[..10]),
    ];
    assert_eq!(index.upsert_all(&batch), Ok(3));
    assert_eq!(index.len(), 1);
    assert_eq!(
        index.upsert(&batch[1]),
        Err(IndexError::Row(RowRejected::NotNormalised))
    );
}

#[test]
fn an_index_holds_no_more_than_its_cap() {
    let mut index = VoiceprintIndex::new("o:-".to_owned(), vec![1; 16], bands(), 2);
    assert_eq!(index.upsert_all(&rows(2)), Ok(0));
    assert_eq!(index.upsert(&row(5, 1, &unit(9))), Err(IndexError::Full(2)));
}

#[test]
fn rows_of_another_embedding_space_are_refused() {
    let chunk = |model: ModelPin| ProfileChunk {
        scope_key: "o:-".to_owned(),
        scope_version: vec![1; 16],
        model,
        bands: Some(bands()),
        rows: Vec::new(),
        not_visible: Vec::new(),
        last: true,
    };
    assert_eq!(check_model(&pin(), &chunk(pin())), Ok(()));
    let other = ModelPin {
        model_revision: "rev2".to_owned(),
        ..pin()
    };
    assert!(matches!(
        check_model(&pin(), &chunk(other)),
        Err(IndexError::ModelMismatch { .. })
    ));
}
