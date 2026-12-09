"""Names vulture must treat as used, each with the reason it stays.

Vulture matches by NAME, so every entry below is a name that production code never calls but
that is kept on purpose. Every block of entries sits under a comment carrying a tag
(``[extension-seam]``, ``[test-observation]``, ``[framework-dispatch]`` or ``[operator-entrypoint]``) plus a written
reason; ``check_vulture.py`` fails on a block without both. Delete an entry when its name gains a production caller, or when the
function goes.

The usual ``vulture --make-whitelist`` shape is a bare ``_.name`` expression statement. That
trips ruff (F821 undefined ``_``, B018 useless expression) and this repo does not suppress
findings, so the same attribute loads are collected into one tuple instead. Vulture counts
an attribute load as a use of the name either way.
"""

from types import SimpleNamespace
from typing import Any

_: Any = SimpleNamespace()

WHITELIST = (
    # [test-observation] Stage 4's citation builder is the documented caller (document digests have no timestamp,
    # so None selects a file-level citation); the provenance tests pin both arms of the contract.
    _.provenance_timespan,
    # [test-observation] The embedding-window tests assert real digest sizing through it (integration and digest
    # unit tests); removing it would remove those assertions, not just the helper.
    # [test-observation] Its test pins that failure text is sanitised before it is stored and notified, through
    # the real retry-policy path (#959); the only coverage of that outer-exception shape.
    _._handle_outer_exception,
    # [test-observation] Reader half of the infra-requeue budget; the orphaned-delivery live test uses it to prove
    # a user-cancelled run spends none of the budget.
    # [test-observation] Observation point for the cancellation scope; the cooperative-cancel tests use it to
    # prove the scope neither leaks across threads nor outlives its context manager.
    # [test-observation] Read-only view of the poisoned-CUDA-context flag; the poisoned-exit tests assert it.
    # [test-observation] State accessors the VRAM and host-memory admission tests use to observe reservations
    # against the real singleton.
    # [framework-dispatch] Used only inside a quoted cast("CursorResult[Any]", ...) annotation on the same module,
    # which vulture does not read as a use; ruff would flag removing the import.
    _.CursorResult,
    # [test-observation] Re-export kept for the PKI suite, which imports this name from app.auth.pki_auth
    # (tests/pki_auth/ and test_proxy_header_auth.py assert it is header_trust.ip_in_networks).
    _._is_pki_trusted_proxy,
    # [framework-dispatch] http.server.BaseHTTPRequestHandler dispatches do_GET, do_POST and log_message by name
    # (the mock LLM and mock ASR servers); nothing calls them directly.
    _.do_GET,
    _.do_POST,
    _.log_message,
    # [framework-dispatch] torch.nn.Module.__call__ dispatches forward by name (the ONNX export spike module).
    _.forward,
    # [framework-dispatch] PEP 562 module-level __getattr__: the interpreter calls it on a missing attribute of
    # app.services.opensearch_service, never a visible call site.
    _.__getattr__,
    # [framework-dispatch] Called by the v456 migration (backend/alembic/versions/v456_unique_object_keys.py), which
    # this guard does not scan; the runner never imports it by name.
    _.clear_regenerable_duplicates,
    # [framework-dispatch] The Locust load test (scripts/perf/load/): Locust discovers every User subclass and the
    # LoadTestShape subclass in the locustfile's namespace, instantiates them by class, and
    # calls on_start/on_stop around each simulated user; nothing calls them by name.
    _.ProfileShape,
    _.on_start,
    _.on_stop,
    # [extension-seam] Plug-in registration points: the cloud edition (a separate repository that pins this core) calls them at startup, so no call site exists in this tree. Each is exercised by tests.
    _.set_capability_resolver,
    _.set_allowed_models_resolver,
    _.set_chat_limits_resolver,
    _.set_redaction_floor_resolver,
    _.set_retention_resolver,
    _.set_upload_limits_resolver,
    _.set_privacy_ceiling_resolver,
    _.set_document_provider,
    _.register_verifier,
    _.register_before_message,
    _.register_before_dispatch,
    _.register_transcription_complete,
    _.register_voiceprint_consent_hook,
    _.register_erasure_store,
    _.register_protected_table,
    # [extension-seam] Counterparts of the registration points above (unregister/clear), part of the same cloud-edition contract; tests use them to restore the default seam state.
    _.unregister_verifier,
    _.clear_hooks,
    _.clear_voiceprint_consent_hooks,
    # [extension-seam] Backends are loaded from dotted-path strings in _TRANSCRIBER_REGISTRY / the diarizer registry (importlib), so the class names never appear at a call site; warmup is the backend Protocol method the engine contract defines (issue #366 adds a fourth transcriber here).
    _.get_transcriber_backend,
    _.CloudBackend,
    _.FasterWhisperBackend,
    _.WhisperxBackend,
    _.NativeBackend,
    _.PyAnnoteBackend,
    _.warmup,
    # [extension-seam] Abstract provider capability flags (ASR and diarization ABCs). Every provider and every test stub must implement them, and the provider catalog mirrors the same facts; nothing calls them yet.
    _.supports_vocabulary,
    # [extension-seam] Documented builder API in api/README.md and the unit tests, and test_no_exception_echo_in_response.py enumerates the ErrorHandler builder names, so removing one changes what that guard checks.
    _.handle_not_found,
    _.database_error,
    _.file_processing_error,
    _.not_found_error,
    _.unauthorized_error,
    # [extension-seam] Mechanism built for the BM25 no-stem preset (#506); adoption by the router layer is a documented, measurement-gated decision (services/chat/language.py module docstring).
    _.resolve_text_field_preset_for_locale,
    # [extension-seam] Restore-default counterparts of set_capability_resolver / set_privacy_ceiling_resolver; both are listed in tests/fixtures/extension_surface.txt, so an out-of-tree extension may call them and they are not test-only.
    _.reset_capability_resolver,
    _.reset_privacy_ceiling_resolver,
    # [test-observation] Retained pending a decision, not because they are right as they are: a test asserts the invariant through each, and no production path was found that does the same job differently (reviewed in L04b).
    _.assert_real_timings,
    _.needs_rehash_for_fips_v3,
    _.generic_guard_tables,
    _.trigger_arguments,
    _.find_missing_pieces,
    _.ChatWarningCode,
    # [extension-seam] Vector-space layer of #978 phase 2: built, unit-tested and (for the SQL) query-plan-tested here, but the callers are later steps of the same plan (the search phase 2 design notes): SM-B routing calls resolve_tenant_space, space_by_key, pick_url and mismatched_spaces; SM-C tenant moves call insert_space, update_space, tenant_count, ensure_organization_row, assign_pending and flip; SM-E admin UI and API call language_mix, set_allowed_models, effective_allow_list and select_model. Delete each entry as its caller lands.
    _.resolve_tenant_space,
    _.space_by_key,
    _.pick_url,
    _.mismatched_spaces,
    _.insert_space,
    _.update_space,
    _.tenant_count,
    _.ensure_organization_row,
    _.assign_pending,
    _.flip,
    _.language_mix,
    _.set_allowed_models,
    _.effective_allow_list,
    _.select_model,
    # [extension-seam] Restore-default and register halves of the privacy settings bounds seam (#1132, CLOUD_SEAM_VERSION 15); both are listed in tests/fixtures/extension_surface.txt, so an out-of-tree extension calls them and they are not test-only.
    _.set_privacy_settings_bounds_resolver,
    _.reset_privacy_settings_bounds_resolver,
    # [extension-seam] Privacy-rights repository layer of #1132 Wave A (lane L1): built, unit-tested and query-plan-tested (tests/unit/test_privacy_rights_query_plans.py) here, but the callers are the Wave B lanes of the same plan (docs/design/1132_privacy_controls_plan.md section 11): L2 profile lifecycle and retention calls set_profile_consent, set_profile_restricted, subject_uuid_of_profile, stale_profiles_batch, profile_ids_linked_speakers, expired_closed_batch, delete_batch, due_expiry_batch, mark_expired, stale_running_batch; L3 consent calls insert_record, set_profile_consent, latest_for_profile, records_for_profile_page, records_for_file_page, profiles_by_state_page, consent_counts_for_owner; L2 retention also calls expired_records_batch, delete_expired_records; L4 requests and exports call insert_request, get_request, requests_page, requests_for_subject_page, overdue_page, insert_or_get_active, get_for_owner, page_for_owner, mark_running, mark_ready, mark_failed, clamp_limit. Delete each entry as its caller lands.
    _.insert_record,
    _.set_profile_consent,
    _.latest_for_profile,
    _.records_for_profile_page,
    _.records_for_file_page,
    _.profiles_by_state_page,
    _.consent_counts_for_owner,
    _.expired_records_batch,
    _.delete_expired_records,
    _.set_profile_restricted,
    _.subject_uuid_of_profile,
    _.stale_profiles_batch,
    _.profile_ids_linked_speakers,
    _.insert_request,
    _.get_request,
    _.requests_page,
    _.requests_for_subject_page,
    _.overdue_page,
    _.expired_closed_batch,
    _.delete_batch,
    _.insert_or_get_active,
    _.get_for_owner,
    _.page_for_owner,
    _.mark_running,
    _.mark_ready,
    _.mark_failed,
    _.mark_expired,
    _.due_expiry_batch,
    _.stale_running_batch,
    _.clamp_limit,
    # [extension-seam] The consent notice reference and its check (#1132, lane L3): built and unit-tested with the notices; the callers are the consent routes and the upload consent of the next commit of the same lane. Delete both entries when they land.
    _.NoticeRefIn,
    _.require_current,
    # [operator-entrypoint] Run by a person or a script, never imported by app code: generate_encryption_key is the command the security docs and the entropy error message tell an operator to run; export_word_reference is the in-container reference exporter (issue #193); survey_speaker_id_coverage is the measurement instrument services/search/CLAUDE.md names.
    _.generate_encryption_key,
    _.export_word_reference,
    _.survey_speaker_id_coverage,
    # [operator-entrypoint] Offline benchmark/maintenance script helpers whose logic is pinned by a unit test but whose only caller is a script entry point that vulture does not follow.
    _.pick_cap,
    _.declared_component_license,
    _.UserRow,
    # [extension-seam] The read side of the persisted stage records (issue #1171, the v0.8.0 engine foundation design notes): a file's stages in start order, keyset-paged, with the realtime factor computed in SQL. Its query-plan test pins the index; the admin waterfall route and view that call it are the part of #1171 the plan lets slip. Delete this entry when the route lands.
    _.stage_waterfall_page,
    # [framework-dispatch] The fake GLiNER model of scripts/pii_oracle/gliner_fake.py: Presidio's
    # GLiNERRecognizer calls self.gliner.predict_entities by name, never this module.
    _.predict_entities,
    # [framework-dispatch] The scripted stand-ins of scripts/live_goldens/: the reference code under test
    # calls ts_words and segments_end_ts (whisper_streaming's ASRBase) and reset_states (silero's model
    # contract) by name, so no caller of ours exists to find.
    _.ts_words,
    _.segments_end_ts,
    _.reset_states,
    # [framework-dispatch] grpc.aio calls these by name: the generated LiveControlServiceServicer
    # routes each RPC to the method of the same name, and the server invokes the interceptor.
    _.Heartbeat,
    _.SessionEnded,
    _.GetProfileCentroids,
    _.ValidateIndexVersion,
    _.intercept_service,
    # [extension-seam] Called by whoever ends a live session administratively (plan 3.3); the engine closes the socket with 4004 on its `live_control` message. Delete this entry when the caller lands.
    _.publish_live_session_revocation,
    # [framework-dispatch] SQLAlchemy calls an ``@validates("prompt_text")`` method on every assignment of the
    # attribute (including the constructor's); nothing of ours calls it by name.
    _._stamp_text_digest,
    # [extension-seam] The Python half of the segmented-archive key contract: the engine writes the keys (Rust twin), the API only parses and lists them, but the cross-language golden test pins this builder.
    _.segment_key,
    # [test-observation] backend/tests/docker_ops.py loads scripts/lib/compose_labels.py with importlib and
    # calls ``module.blank_label_args`` (no static import for vulture to see); its other caller,
    # scripts/release/image_parity.py, was retired when the release gate began running the built legs.
    _.blank_label_args,
)
