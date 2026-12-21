//! Contract v1 of `ot-engine`: the prost messages and tonic services generated from
//! `engine/proto/ot_engine/v1/engine.proto`, plus the contract version and the feature names
//! this contract defines; and KServe's Open Inference Protocol v2 (`inference`), generated from
//! the vendored `engine/proto/kserve/grpc_predict_v2.proto`.
//!
//! The proto is the specification (its header holds the versioning rules and the error model).
//! This crate has no logic; `ot-engine-server` is the only crate that depends on it.

#![forbid(unsafe_code)]

/// Generated code for package `ot_engine.v1`.
pub mod v1 {
    #![expect(
        clippy::allow_attributes,
        clippy::allow_attributes_without_reason,
        clippy::derive_partial_eq_without_eq,
        clippy::missing_errors_doc,
        clippy::too_many_lines,
        unused_qualifications,
        reason = "prost and tonic emit allow attributes, undocumented `Result`-returning client \
                  methods, a long server dispatch `call`, fully qualified `std` paths and, for a \
                  message that only repeats an `Eq` message, a `PartialEq` derive without `Eq` \
                  (prost-build derives `Eq` for messages of `Copy` scalars only) in generated code"
    )]
    include!(concat!(env!("OUT_DIR"), "/ot_engine.v1.rs"));
}

/// Generated code for KServe's Open Inference Protocol v2 (package `inference`):
/// <https://github.com/kserve/kserve/blob/master/docs/predict-api/v2/required_api.md>.
pub mod inference {
    #![expect(
        clippy::allow_attributes,
        clippy::allow_attributes_without_reason,
        clippy::derive_partial_eq_without_eq,
        clippy::enum_variant_names,
        clippy::missing_errors_doc,
        clippy::too_many_lines,
        missing_docs,
        unused_qualifications,
        reason = "the same generated-code shapes as `v1`; the vendored standard leaves its empty \
                  request messages and nested tensor messages undocumented and names every \
                  `InferParameter` choice `*_param`, and it is not ours to edit"
    )]
    include!(concat!(env!("OUT_DIR"), "/inference.rs"));
}

/// The contract version this build speaks, `(major, minor)`. Clients refuse another major.
pub const CONTRACT_VERSION: (u32, u32) = (1, 6);

/// Every feature name contract v1 defines. An engine advertises the subset it serves in
/// `CapacityResponse.features`; a request lists the ones its populated fields need in
/// `required_features` (the field-to-feature table is `backend/app/engine_client/contract.py`,
/// whose tests check it against this list).
pub const FEATURES: &[&str] = &[
    "admin.capacity",
    // ListModelSets, InstallModelSet, CancelModelInstall, UninstallModelSet and
    // SetModelPrecision: model sets installed, removed and served at a chosen precision from the
    // API.
    "admin.models",
    "embed.gender",
    "embed.quality",
    "embed.windows",
    "jobs.align",
    "jobs.asr",
    // `AsrOptions.whisper_model`: the Whisper model a job routed by language runs when the route
    // settles on Whisper.
    "jobs.asr.whisper_model",
    // `AsrOptions.deployment_choice`: the job runs the deployment's chosen model, which the card
    // then keeps loaded when idle.
    "jobs.asr.deployment_choice",
    "jobs.assembly",
    "jobs.assembly.assigned",
    "jobs.catalog_profile",
    "jobs.diarize",
    "jobs.external_transcript",
    "jobs.forget",
    "jobs.gender",
    "jobs.holdings",
    // A live ASR engine kind this engine can open sessions on (slots configured and the engine
    // loaded); the API offers only advertised kinds.
    "live.nvidia_streaming",
    // Beside `live.nvidia_streaming` while it serves the multilingual model set: the API lists
    // that set's languages for it instead of English alone.
    "live.nvidia_streaming.multilingual",
    // Beside `live.nvidia_streaming` while it serves the English model set, alone or with the
    // multilingual one (which then serves the other languages).
    "live.nvidia_streaming.english",
    "live.parakeet",
    "live.whisper",
    "media.align",
    "media.audio_export",
    "media.audio_export.flac",
    "media.probe",
    "media.redact",
    "media.rendition",
    "media.stitch",
    "media.subtitle_mux",
    "media.thumbnail",
    "media.wav",
    "media.waveform",
    "playback.v1",
    "result.chunked",
    "result.waveform",
    "speakers.cluster",
    "text.classify",
    "text.embed",
    "text.lexical",
    "text.ner",
    "text.pii",
    "text.rerank",
    "text.sentences",
];
