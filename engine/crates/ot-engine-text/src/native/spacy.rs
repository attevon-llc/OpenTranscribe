//! spaCy `en_core_web_sm` on `ot-spacy`, loaded once and shared by `Text.Ner` and
//! `Text.DetectPii`, on a bounded CPU pool.
//!
//! [`CpuPool`] caps the threads every spaCy call of the process runs on at `text.cpu_threads`:
//! a call takes as many of the free permits as it has texts (at least one, waiting for it), runs
//! `Language::pipe` on that many threads and gives them back. Concurrent calls share the pool
//! instead of each starting its own threads, so PII and NER never take more cores than the
//! operator gave them, beside ASR and diarization.

use std::path::Path;
use std::sync::{Arc, Condvar, Mutex, PoisonError};

use ot_engine_core::{Class, EngineError};
use ot_spacy::{Document, Language};

use crate::backend::{ModelInfo, NerOptions, SpanNer, TextSpan};

/// A counting semaphore of CPU threads.
#[derive(Debug)]
pub struct CpuPool {
    free: Mutex<usize>,
    returned: Condvar,
    size: usize,
}

/// Threads taken from a [`CpuPool`]; dropping gives them back.
#[derive(Debug)]
pub struct Threads<'p> {
    pool: &'p CpuPool,
    n: usize,
}

impl Threads<'_> {
    /// How many.
    #[must_use]
    pub fn count(&self) -> usize {
        self.n
    }
}

impl Drop for Threads<'_> {
    fn drop(&mut self) {
        *self
            .pool
            .free
            .lock()
            .unwrap_or_else(PoisonError::into_inner) += self.n;
        self.pool.returned.notify_all();
    }
}

impl CpuPool {
    /// A pool of `size` threads (at least one).
    #[must_use]
    pub fn new(size: usize) -> Self {
        let size = size.max(1);
        Self {
            free: Mutex::new(size),
            returned: Condvar::new(),
            size,
        }
    }

    /// The pool's size.
    #[must_use]
    pub fn size(&self) -> usize {
        self.size
    }

    /// Up to `want` threads (at least one), blocking until one is free.
    pub fn take(&self, want: usize) -> Threads<'_> {
        let mut free = self.free.lock().unwrap_or_else(PoisonError::into_inner);
        while *free == 0 {
            free = self
                .returned
                .wait(free)
                .unwrap_or_else(PoisonError::into_inner);
        }
        let n = want.clamp(1, *free);
        *free -= n;
        Threads { pool: self, n }
    }
}

/// `en_core_web_sm` and the pool it runs on.
pub struct SpacyNlp {
    language: Language,
    pool: Arc<CpuPool>,
    info: ModelInfo,
}

impl std::fmt::Debug for SpacyNlp {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("SpacyNlp")
            .field("info", &self.info)
            .finish_non_exhaustive()
    }
}

/// A spaCy failure as the status a client sees: a text spaCy refuses (over `max_length`) is
/// the client's; anything else is the engine's.
fn status(e: &ot_spacy::Error) -> EngineError {
    match e {
        ot_spacy::Error::TooLong { .. } => {
            EngineError::InvalidArgument(ot_engine_core::UserMessage(e.to_string()))
        }
        _ => EngineError::Internal(format!("spaCy: {e}")),
    }
}

impl SpacyNlp {
    /// The pipeline of `package` (the wheel or an unpacked package directory), answering as
    /// `info`, on `pool`.
    ///
    /// # Errors
    ///
    /// `ot_spacy`'s error when the package does not load.
    pub fn load(
        package: &Path,
        info: ModelInfo,
        pool: Arc<CpuPool>,
    ) -> Result<Self, ot_spacy::Error> {
        Ok(Self {
            language: Language::load(package)?,
            pool,
            info,
        })
    }

    /// The loaded pipeline.
    #[must_use]
    pub fn language(&self) -> &Language {
        &self.language
    }

    /// The model id and revision replies report.
    #[must_use]
    pub fn info(&self) -> &ModelInfo {
        &self.info
    }

    /// `nlp.pipe(texts)` on threads of the pool, in input order. Blocking.
    ///
    /// # Errors
    ///
    /// The first text spaCy refuses or fails on.
    pub fn pipe(&self, texts: &[String]) -> Result<Vec<Document>, EngineError> {
        let threads = self.pool.take(texts.len());
        self.language
            .pipe(texts, threads.count())
            .into_iter()
            .map(|d| d.map_err(|e| status(&e)))
            .collect()
    }
}

/// `Text.Ner` on spaCy's entity recognizer: the entities whose label is asked for. spaCy's NER
/// gives no confidence, so every entity scores 1.0 and a threshold up to 1.0 keeps them all;
/// `flat_ner` always holds (spaCy's entities never overlap) and `multi_label` never applies.
#[derive(Debug, Clone)]
pub struct SpacyNer(pub Arc<SpacyNlp>);

impl SpanNer for SpacyNer {
    fn model(&self) -> &ModelInfo {
        self.0.info()
    }

    fn ner(
        &self,
        _class: Class,
        texts: &[String],
        options: &NerOptions,
    ) -> Result<Vec<Vec<TextSpan>>, EngineError> {
        let wanted = |label: &str| options.labels.iter().any(|l| l.eq_ignore_ascii_case(label));
        let recognizer = &self.0.info().id;
        self.0
            .pipe(texts)?
            .into_iter()
            .map(|doc| {
                doc.ents
                    .into_iter()
                    .filter(|e| wanted(&e.label) && options.threshold <= 1.0)
                    .map(|e| {
                        Ok(TextSpan {
                            start: span_u32(e.start_char)?,
                            end: span_u32(e.end_char)?,
                            entity: e.label,
                            score: 1.0,
                            recognizer: recognizer.clone(),
                        })
                    })
                    .collect()
            })
            .collect()
    }
}

/// A code point offset as the contract's `u32` (a text is at most 2,000 code points).
pub(crate) fn span_u32(offset: usize) -> Result<u32, EngineError> {
    u32::try_from(offset).map_err(|_| EngineError::Internal(format!("offset {offset} overflows")))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn the_pool_never_hands_out_more_threads_than_it_has() {
        let pool = CpuPool::new(3);
        let a = pool.take(2);
        assert_eq!(a.count(), 2);
        let b = pool.take(5);
        assert_eq!(b.count(), 1);
        drop(a);
        let c = pool.take(8);
        assert_eq!(c.count(), 2);
        drop((b, c));
        assert_eq!(pool.take(0).count(), 1);
    }

    #[test]
    fn a_caller_waits_for_a_free_thread() {
        let pool = Arc::new(CpuPool::new(1));
        let held = pool.take(1);
        let p = Arc::clone(&pool);
        let waiter = std::thread::spawn(move || p.take(1).count());
        std::thread::sleep(std::time::Duration::from_millis(50));
        assert!(!waiter.is_finished());
        drop(held);
        assert_eq!(waiter.join().ok(), Some(1));
    }
}
