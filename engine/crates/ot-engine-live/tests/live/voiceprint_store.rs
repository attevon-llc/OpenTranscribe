//! The store: bounded memory, LRU of idle indexes, a deletion that overtakes a fetch.

use std::sync::Arc;

use ot_engine_core::metrics::EngineMetrics;
use ot_engine_live::protocol::VoiceprintState;
use ot_engine_live::voiceprint::index::{UnitQuery, VoiceprintIndex};
use ot_engine_live::voiceprint::store::{IndexStore, StoreError, StoreLimits};

use super::voiceprint_common::{bands, rows, unit, uuid};

fn index(owner: &str, profiles: u128) -> VoiceprintIndex {
    let mut index = VoiceprintIndex::new(format!("{owner}:-"), vec![1; 16], bands(), 1000);
    assert_eq!(index.upsert_all(&rows(profiles)), Ok(0));
    index
}

fn store(cap_bytes: usize) -> Arc<IndexStore> {
    IndexStore::new(
        StoreLimits {
            cap_bytes,
            ..StoreLimits::default()
        },
        Arc::new(EngineMetrics::default()),
    )
}

/// Room for two indexes of ten profiles and not three.
fn two_fit() -> usize {
    let one = index("a", 10).bytes();
    one * 2 + one / 2
}

#[test]
fn the_least_recently_used_index_without_a_session_is_evicted() {
    let store = store(two_fit());
    drop(store.publish(index("a", 10), 0, "ta").unwrap());
    drop(store.publish(index("b", 10), 0, "tb").unwrap());
    // `a` is used again, so `b` is the least recently used.
    assert!(store.find_for_owner("a").is_some());

    let (_c, _lease) = store.publish(index("c", 10), 0, "tc").unwrap();

    assert!(store.find_for_owner("a").is_some());
    assert!(store.find_for_owner("b").is_none(), "b was not evicted");
    assert!(store.find_for_owner("c").is_some());
}

#[test]
fn an_index_with_an_open_session_is_never_evicted_and_a_new_one_finds_no_room() {
    let store = store(two_fit());
    let (_a, _la) = store.publish(index("a", 10), 0, "ta").unwrap();
    let (_b, _lb) = store.publish(index("b", 10), 0, "tb").unwrap();

    let refused = store.publish(index("c", 10), 0, "tc").unwrap_err();

    assert_eq!(refused, StoreError::NoRoom);
    assert!(store.find_for_owner("a").is_some() && store.find_for_owner("b").is_some());
    assert!(store.find_for_owner("c").is_none());
}

#[test]
fn ending_the_session_makes_its_index_evictable_again() {
    let store = store(two_fit());
    let (_a, la) = store.publish(index("a", 10), 0, "ta").unwrap();
    let (_b, _lb) = store.publish(index("b", 10), 0, "tb").unwrap();
    drop(la);
    assert!(store.publish(index("c", 10), 0, "tc").is_ok());
    assert!(store.find_for_owner("a").is_none());
}

#[test]
fn an_evicted_index_tells_whoever_still_holds_it_that_it_is_gone() {
    let store = store(two_fit());
    let (a, la) = store.publish(index("a", 10), 0, "ta").unwrap();
    drop(la);
    drop(store.publish(index("b", 10), 0, "tb").unwrap());
    drop(store.publish(index("c", 10), 0, "tc").unwrap());
    assert_eq!(a.status().state, VoiceprintState::Off);
}

#[test]
fn the_number_of_indexes_is_bounded_too() {
    let store = IndexStore::new(
        StoreLimits {
            max_indexes: 2,
            ..StoreLimits::default()
        },
        Arc::new(EngineMetrics::default()),
    );
    drop(store.publish(index("a", 1), 0, "ta").unwrap());
    drop(store.publish(index("b", 1), 0, "tb").unwrap());
    drop(store.publish(index("c", 1), 0, "tc").unwrap());
    let held = store.entries().len();
    assert_eq!(held, 2);
}

#[test]
fn a_profile_deleted_while_its_rows_were_in_flight_is_not_put_back() {
    let store = store(usize::MAX / 2);
    let seq = store.delete_seq();
    // The rows were fetched at `seq`; the profile is deleted before they are applied.
    store.apply_delete(&uuid(2));
    let (entry, _lease) = store.publish(index("a", 5), seq, "ta").unwrap();
    let held = entry.read();
    assert!(!held.is_live(&uuid(2)));
    assert!(held.is_live(&uuid(1)));
    let q = UnitQuery::from_sum(&unit(102)).unwrap();
    let top = held.lookup(&[q]).remove(0);
    for hit in [top.first, top.second].into_iter().flatten() {
        assert_ne!(hit.profile, uuid(2));
    }
}

#[test]
fn a_delete_reaches_every_index_and_wakes_its_sessions() {
    let store = store(usize::MAX / 2);
    let (a, _la) = store.publish(index("a", 5), 0, "ta").unwrap();
    let (b, _lb) = store.publish(index("b", 5), 0, "tb").unwrap();
    let (epoch_a, epoch_b) = (a.status().epoch, b.status().epoch);

    store.apply_delete(&uuid(3));

    assert!(!a.read().is_live(&uuid(3)) && !b.read().is_live(&uuid(3)));
    assert!(a.status().epoch > epoch_a && b.status().epoch > epoch_b);
    assert_eq!(a.status().profiles, 4);
}

#[test]
fn a_fetch_older_than_the_delete_log_is_refused_not_applied() {
    let store = IndexStore::new(
        StoreLimits {
            delete_log: 2,
            ..StoreLimits::default()
        },
        Arc::new(EngineMetrics::default()),
    );
    let seq = store.delete_seq();
    for n in 0..5 {
        store.apply_delete(&uuid(n));
    }
    assert_eq!(store.deleted_since(seq), None);
    assert_eq!(
        store.publish(index("a", 5), seq, "ta").unwrap_err(),
        StoreError::DeletesLost
    );
    assert!(store.deleted_since(store.delete_seq()).is_some());
}
