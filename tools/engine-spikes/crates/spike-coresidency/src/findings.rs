//! What reading the sources settled, recorded in every result so the numbers and the code they
//! came from travel together. Versions: speakrs 0.8.1, scriptrs 0.5.1, cudakit 0.3.0,
//! cudakit-cudarc 0.19.10 (the cudarc fork cudakit builds on).

use serde::Serialize;

/// One finding and where it was read.
#[derive(Debug, Clone, Copy, Serialize)]
pub struct Finding {
    /// The claim.
    pub claim: &'static str,
    /// File and line the claim rests on.
    pub evidence: &'static str,
}

/// The source-reading findings of S5.
pub const FINDINGS: &[Finding] = &[
    Finding {
        claim: "Every cudakit Gpu in a process retains the device's primary context, so speakrs \
                and scriptrs, which both build on cudakit, share one CUDA context per card",
        evidence: "cudakit-cudarc-0.19.10/src/driver/safe/core.rs:74-77 (CudaContext::new calls \
                   primary_ctx::retain); cudakit-0.3.0/src/gpu.rs Gpu::open (CudaContext::new)",
    },
    Finding {
        claim: "Both engines open CUDA ordinal 0 only, so the card is chosen with \
                CUDA_VISIBLE_DEVICES, never by an engine option",
        evidence: "scriptrs-0.5.1/src/cuda/model.rs:231 and streaming.rs:146 \
                   (CudaRuntime::open(0, ..)); speakrs-0.8.1/src/inference/segmentation/cuda.rs:171 \
                   and inference/embedding/cuda.rs:649 (CudaRuntime::new(0))",
    },
    Finding {
        claim: "cudakit exposes no stream priority: each Gpu creates one default-priority stream \
                with CudaContext::new_stream. Priorities exist one level down, in the re-exported \
                cudarc (CudaContext::new_stream_with_priority, result::stream::get_priority_range), \
                so a consumer-owned stream can be prioritised but an engine's own stream cannot",
        evidence: "cudakit-0.3.0/src/gpu.rs (new_stream; no `priority` anywhere in cudakit \
                   src); cudakit-cudarc-0.19.10/src/driver/safe/core.rs:726-770",
    },
    Finding {
        claim: "CTranslate2 uses the CUDA runtime API, which also binds the primary context, so \
                it should share the context with the cudakit engines; the shared cuBLAS/cuBLASLt \
                files are what can differ, hence the /proc/self/maps snapshots",
        evidence: "CUDA Driver API, 'Primary Context' (cuDevicePrimaryCtxRetain); \
                   CTranslate2 docs, 'Environment variables' for its allocator settings",
    },
    Finding {
        claim: "scriptrs' LongFormTranscriptionPipeline is not Sync (its feature extractor keeps a \
                RefCell workspace): one pipeline can move to one worker thread but not be shared, \
                so many concurrent clients need its TranscriptionScheduler or a pipeline per \
                thread. speakrs' OwnedDiarizationPipeline takes &mut self, with the same \
                consequence",
        evidence: "compiler error E0277 on sharing the pipeline across threads; \
                   scriptrs-0.5.1/src/frontend.rs:14 (ParakeetFeatureExtractor); \
                   speakrs-0.8.1/src/pipeline.rs run(&mut self)",
    },
];

#[cfg(test)]
mod tests {
    use super::FINDINGS;

    #[test]
    fn every_finding_cites_a_source() {
        assert!(!FINDINGS.is_empty());
        for finding in FINDINGS {
            assert!(!finding.claim.is_empty() && !finding.evidence.is_empty());
        }
    }
}
