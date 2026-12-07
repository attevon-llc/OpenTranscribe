//! A fake card for the pipeline tests: leases that the test refuses at will, counted while held.

use std::sync::Arc;
use std::sync::Mutex;
use std::sync::atomic::{AtomicUsize, Ordering};

use ot_engine_playback::backend::{GpuLease, GpuLeases, GpuUse, Refusal};

/// Leases of a fake card.
#[derive(Default)]
pub(crate) struct FakeLeases {
    /// What an encoding lease answers instead of a lease (`None`: granted).
    encode: Mutex<Option<Refusal>>,
    /// What a decode-only lease answers instead of a lease.
    decode: Mutex<Option<Refusal>>,
    /// Encoding leases held now.
    encoding: Arc<AtomicUsize>,
    /// Decode-only leases held now.
    decoding: Arc<AtomicUsize>,
}

struct Held(Arc<AtomicUsize>);

impl Drop for Held {
    fn drop(&mut self) {
        self.0.fetch_sub(1, Ordering::SeqCst);
    }
}

impl FakeLeases {
    /// Makes encoding leases answer `refusal`.
    pub(crate) fn refuse_encode(&self, refusal: Option<Refusal>) {
        *self
            .encode
            .lock()
            .unwrap_or_else(std::sync::PoisonError::into_inner) = refusal;
    }

    /// Makes decode-only leases answer `refusal`.
    pub(crate) fn refuse_decode(&self, refusal: Option<Refusal>) {
        *self
            .decode
            .lock()
            .unwrap_or_else(std::sync::PoisonError::into_inner) = refusal;
    }

    /// Leases held now, encoding and decode-only.
    pub(crate) fn held(&self) -> (usize, usize) {
        (
            self.encoding.load(Ordering::SeqCst),
            self.decoding.load(Ordering::SeqCst),
        )
    }
}

impl GpuLeases for FakeLeases {
    fn acquire(&self, use_: GpuUse) -> Result<GpuLease, Refusal> {
        let (refusal, count) = match use_ {
            GpuUse::Encode => (&self.encode, &self.encoding),
            GpuUse::Decode => (&self.decode, &self.decoding),
        };
        if let Some(r) = *refusal
            .lock()
            .unwrap_or_else(std::sync::PoisonError::into_inner)
        {
            return Err(r);
        }
        count.fetch_add(1, Ordering::SeqCst);
        Ok(Box::new(Held(Arc::clone(count))))
    }
}
