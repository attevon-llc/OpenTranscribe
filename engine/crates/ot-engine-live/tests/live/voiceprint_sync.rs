//! The sync: load, share, events, validation, failure, against a fake API.

use std::sync::Arc;

use ot_engine_core::metrics::EngineMetrics;
use ot_engine_live::protocol::VoiceprintState;
use ot_engine_live::voiceprint::source::{ModelPin, ProfileError};
use ot_engine_live::voiceprint::store::IndexStore;
use ot_engine_live::voiceprint::sync::{Change, IndexSync, SyncError, parse_change};

use super::voiceprint_common::{Call, FakeControl, row, rows, settings, unit, uuid};

const OWNER: &str = "ownerhmac";

fn setup(profiles: u128) -> (Arc<IndexSync>, Arc<IndexStore>, Arc<FakeControl>) {
    let metrics = Arc::new(EngineMetrics::default());
    let store = IndexStore::new(settings().store, Arc::clone(&metrics));
    let control = Arc::new(FakeControl::new(&format!("{OWNER}:-"), rows(profiles)));
    let sync = IndexSync::new(
        Arc::clone(&store),
        Arc::clone(&control) as _,
        settings(),
        metrics,
    );
    (sync, store, control)
}

fn upsert(profile: u128) -> Change {
    Change::Upsert {
        profile: uuid(profile),
        owner: Some(OWNER.to_owned()),
        org: None,
    }
}

#[tokio::test]
async fn a_scope_streamed_in_chunks_becomes_one_index() {
    let (sync, _store, control) = setup(25);
    control.chunk_rows(10);
    let a = sync.attach(OWNER, "tok").await.unwrap();
    let index = a.entry.read();
    assert_eq!(index.len(), 25);
    assert_eq!(index.scope_key(), format!("{OWNER}:-"));
    assert_eq!(index.bands(), super::voiceprint_common::bands());
    assert_eq!(control.calls(), [Call::Centroids(vec![])]);
}

#[tokio::test]
async fn a_second_session_of_the_owner_shares_the_index_after_a_one_profile_check() {
    let (sync, _store, control) = setup(5);
    let first = sync.attach(OWNER, "t1").await.unwrap();
    let second = sync.attach(OWNER, "t2").await.unwrap();
    assert!(Arc::ptr_eq(&first.entry, &second.entry));
    let calls = control.calls();
    assert_eq!(calls.len(), 2);
    assert!(matches!(&calls[1], Call::Centroids(only) if only.len() == 1));
}

#[tokio::test]
async fn a_scope_that_changed_since_is_loaded_again_for_the_next_session() {
    let (sync, _store, control) = setup(5);
    let first = sync.attach(OWNER, "t1").await.unwrap();
    control.set_rows(2, rows(3));
    let second = sync.attach(OWNER, "t2").await.unwrap();
    assert!(
        Arc::ptr_eq(&first.entry, &second.entry),
        "one entry per scope"
    );
    assert_eq!(second.entry.read().len(), 3);
    assert_eq!(second.entry.read().scope_version(), [2; 16]);
}

#[tokio::test]
async fn rows_of_another_model_revision_are_refused_and_no_index_is_created() {
    let (sync, store, control) = setup(5);
    control.set_model(ModelPin {
        model_revision: "rev2".to_owned(),
        ..super::voiceprint_common::pin()
    });
    let err = sync.attach(OWNER, "t").await.unwrap_err();
    assert!(matches!(err, SyncError::Index(_)), "{err:?}");
    assert!(store.entries().is_empty());
}

#[tokio::test]
async fn voiceprints_not_allowed_is_answered_once_and_not_retried() {
    let (sync, store, control) = setup(5);
    control.set_allowed(false);
    let err = sync.attach(OWNER, "t").await.unwrap_err();
    assert_eq!(err, SyncError::Profile(ProfileError::NotAllowed));
    assert_eq!(control.calls().len(), 1);
    assert!(store.entries().is_empty());
}

#[tokio::test]
async fn a_read_the_api_cannot_serve_is_retried_then_loads() {
    let (sync, _store, control) = setup(5);
    control.fail_next(1);
    let a = sync.attach(OWNER, "t").await.unwrap();
    assert_eq!(a.entry.read().len(), 5);
    assert_eq!(control.calls().len(), 2);
}

#[tokio::test]
async fn a_read_that_keeps_failing_is_unavailable_never_an_empty_index() {
    let (sync, store, control) = setup(5);
    control.fail_next(10);
    let err = sync.attach(OWNER, "t").await.unwrap_err();
    assert!(matches!(
        err,
        SyncError::Profile(ProfileError::Unavailable(_))
    ));
    assert!(store.entries().is_empty());
}

#[tokio::test]
async fn a_stream_cut_before_its_last_chunk_is_not_an_index() {
    let (sync, store, control) = setup(5);
    control.drop_last_chunk(true);
    let err = sync.attach(OWNER, "t").await.unwrap_err();
    assert!(matches!(
        err,
        SyncError::Profile(ProfileError::Unavailable(_))
    ));
    assert!(store.entries().is_empty());
}

#[tokio::test]
async fn a_delete_event_is_applied_without_any_call_to_the_api() {
    let (sync, _store, control) = setup(5);
    let a = sync.attach(OWNER, "t").await.unwrap();
    let calls = control.calls().len();

    sync.apply_slow(&Change::Delete { profile: uuid(3) }, None)
        .await;

    assert!(!a.entry.read().is_live(&uuid(3)));
    assert_eq!(control.calls().len(), calls);
}

#[tokio::test]
async fn an_upsert_adds_the_row_and_one_the_api_calls_not_visible_removes_it() {
    let (sync, _store, control) = setup(3);
    let a = sync.attach(OWNER, "t").await.unwrap();
    let mut all = rows(3);
    all.push(row(7, 5, &unit(777)));
    control.set_rows(2, all);

    sync.apply_slow(&upsert(7), None).await;
    assert!(a.entry.read().is_live(&uuid(7)));
    assert_eq!(a.entry.read().version_of(&uuid(7)), Some(5));
    assert_eq!(
        control.calls().last(),
        Some(&Call::Centroids(vec![uuid(7)]))
    );

    control.set_rows(3, rows(3));
    sync.apply_slow(&upsert(7), None).await;
    assert!(!a.entry.read().is_live(&uuid(7)));
    assert!(a.entry.read().is_live(&uuid(1)));
}

#[tokio::test]
async fn an_upsert_for_another_owner_makes_no_call() {
    let (sync, _store, control) = setup(3);
    let _a = sync.attach(OWNER, "t").await.unwrap();
    let calls = control.calls().len();
    let other = Change::Upsert {
        profile: uuid(7),
        owner: Some("someone-else".to_owned()),
        org: None,
    };
    sync.apply_slow(&other, None).await;
    assert_eq!(control.calls().len(), calls);
}

#[tokio::test]
async fn a_scope_change_validates_and_reloads_a_stale_index_pausing_matching_meanwhile() {
    let (sync, _store, control) = setup(5);
    let a = sync.attach(OWNER, "t").await.unwrap();
    control.set_rows(2, rows(2));

    sync.apply_slow(
        &Change::ScopeChanged {
            owner: Some(OWNER.to_owned()),
            org: None,
        },
        None,
    )
    .await;

    assert_eq!(a.entry.read().len(), 2);
    assert_eq!(a.entry.status().state, VoiceprintState::Ready);
    assert!(matches!(control.calls()[1], Call::Validate(_)));
}

#[tokio::test]
async fn a_scope_change_naming_nobody_validates_every_index() {
    let (sync, _store, control) = setup(3);
    let _a = sync.attach(OWNER, "t").await.unwrap();
    sync.apply_slow(
        &Change::ScopeChanged {
            owner: None,
            org: None,
        },
        None,
    )
    .await;
    assert!(matches!(control.calls()[1], Call::Validate(_)));
}

#[tokio::test]
async fn voiceprints_no_longer_allowed_drops_the_index_and_tells_its_sessions() {
    let (sync, store, control) = setup(3);
    let a = sync.attach(OWNER, "t").await.unwrap();
    control.set_allowed(false);
    sync.revalidate_all().await;
    assert_eq!(a.entry.status().state, VoiceprintState::Off);
    assert!(store.entries().is_empty());
}

#[tokio::test]
async fn a_lost_subscription_pauses_matching_until_the_index_is_validated_again() {
    let (sync, store, _control) = setup(3);
    let a = sync.attach(OWNER, "t").await.unwrap();

    store.mark_unverified();
    assert_eq!(a.entry.status().state, VoiceprintState::Paused);

    sync.revalidate_all().await;
    assert_eq!(a.entry.status().state, VoiceprintState::Ready);
}

#[tokio::test]
async fn an_index_with_no_session_is_not_validated_it_waits_for_the_next_start() {
    let (sync, _store, control) = setup(3);
    drop(sync.attach(OWNER, "t").await.unwrap());
    let calls = control.calls().len();
    sync.revalidate_all().await;
    assert_eq!(control.calls().len(), calls);
}

#[test]
fn the_wire_events_parse_and_anything_else_is_ignored() {
    let id = uuid(1);
    let delete = format!(
        r#"{{"v":1,"op":"delete","profile_uuid":"{id}","owner":null,"org":null,"published_unix_us":5}}"#
    );
    assert_eq!(
        parse_change(delete.as_bytes()),
        Some((Change::Delete { profile: id }, Some(5)))
    );
    let upsert = format!(
        r#"{{"v":1,"op":"upsert","profile_uuid":"{id}","owner":"o","org":"g","published_unix_us":6}}"#
    );
    assert_eq!(
        parse_change(upsert.as_bytes()),
        Some((
            Change::Upsert {
                profile: id,
                owner: Some("o".into()),
                org: Some("g".into())
            },
            Some(6)
        ))
    );
    let scope = br#"{"v":1,"op":"scope_changed","profile_uuid":null,"owner":null,"org":null,"published_unix_us":7}"#;
    assert_eq!(
        parse_change(scope),
        Some((
            Change::ScopeChanged {
                owner: None,
                org: None
            },
            Some(7)
        ))
    );
    assert_eq!(parse_change(br#"{"v":2,"op":"delete"}"#), None);
    assert_eq!(
        parse_change(br#"{"v":1,"op":"delete","profile_uuid":"nope"}"#),
        None
    );
    assert_eq!(parse_change(b"not json"), None);
}
