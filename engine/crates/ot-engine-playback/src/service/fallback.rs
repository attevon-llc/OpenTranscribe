//! The GPU-to-CPU fallback of a playback session: a job on the card that fails is re-run on the
//! CPU pipeline instead of failing the session ([`crate::pipeline`] chooses the pipeline once; this
//! is its mid-job counterpart).

use std::path::PathBuf;
use std::sync::Arc;
use std::sync::atomic::Ordering;

use ot_engine_audio::ffmpeg::args::PlaybackPipeline;

use super::{Playback, PlaybackError, lock, rendition_key, shared_files};
use crate::job::RenditionFiles;
use crate::pipeline::Fallback;
use crate::playlist::SegmentPlan;

impl Playback {
    /// Runs `sid`'s job at segment `n` and waits for the file `pick` names in the session's
    /// rendition. A job on the card that fails (an NVDEC refusal, an NVENC session that dies, a
    /// child that cannot start) is re-run once on the CPU pipeline, so the viewer gets the
    /// segment instead of an error ([`Playback::fall_back`]).
    pub(super) async fn produce(
        &self,
        sid: &str,
        n: u32,
        plan: &SegmentPlan,
        pick: fn(&RenditionFiles, u32) -> PathBuf,
    ) -> Result<PathBuf, PlaybackError> {
        let mut fell_back = false;
        loop {
            let files = self.files_of(sid)?;
            let path = pick(&files, n);
            let attempt = async {
                self.ensure_job(sid, n, plan.clone()).await?;
                self.wait_for(sid, &files, &path).await
            }
            .await;
            let Err(PlaybackError::Failed(why)) = &attempt else {
                return attempt;
            };
            let old = if fell_back {
                None
            } else {
                self.fall_back(sid, why)
            };
            let Some(old) = old else {
                return attempt;
            };
            self.discard(&old).await;
            fell_back = true;
        }
    }

    /// Moves `sid` from its card pipeline to the CPU pipeline after a job on the card failed, and
    /// returns the files of the rendition it left (`None`: it was not on the card). The session
    /// keeps its identity but not its pipeline; the file's other sessions decode on the CPU too,
    /// since the same source would fail again. Counted as a [`Fallback::GpuJobFailed`].
    pub(super) fn fall_back(&self, sid: &str, why: &str) -> Option<Arc<RenditionFiles>> {
        let mut table = lock(&self.table);
        let s = table.sessions.get(sid)?;
        if !s.rendition.pipeline.uses_gpu() {
            return None;
        }
        let file = s.file.clone();
        let mut rendition = s.rendition;
        rendition.pipeline = PlaybackPipeline::Cpu;
        let dir = self
            .cache
            .rendition_dir(&file, &rendition_key(&file, &rendition));
        let files = shared_files(&table, &file, &dir)
            .unwrap_or_else(|| Arc::new(RenditionFiles::new(file.clone(), dir)));
        if let Some(state) = table.files.get(&file) {
            state.gpu_failed.store(true, Ordering::Relaxed);
        }
        tracing::warn!(
            file = file.as_str(),
            why,
            "playback: a job on the card failed; the session re-runs on the CPU"
        );
        self.metrics.gpu_fallback(Fallback::GpuJobFailed);
        let s = table.sessions.get_mut(sid)?;
        s.rendition = rendition;
        s.job = None;
        s.lease = None;
        Some(std::mem::replace(&mut s.files, files))
    }

    /// Deletes what a failed card job left of a rendition, so its output is never served: the
    /// cache key of a pipeline is its own directory, and that one is gone.
    pub(super) async fn discard(&self, files: &RenditionFiles) {
        if let Err(e) = self.cache.remove_rendition(&files.file, &files.dir).await {
            tracing::warn!(error = %e, "playback: could not delete a failed rendition");
        }
        if let Ok(mut init) = files.init.lock() {
            *init = None;
        }
        files.written.send_modify(|g| *g += 1);
    }
}
