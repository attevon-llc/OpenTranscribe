//! The one memory map of the crate: a finished f32 spool, read-only.

#![expect(
    unsafe_code,
    reason = "memmap2 maps a file with an unsafe constructor; the safety argument is in `map_f32`"
)]

use std::io;
use std::ops::Deref;
use std::sync::Arc;

use memmap2::{Advice, Mmap, MmapOptions};

use super::{PcmFormat, Shared};

/// A read-only view of a whole f32 recording. Derefs to `&[f32]`.
pub struct F32Map {
    map: Option<Mmap>,
    // Keeps the file (and its budget) alive as long as the mapping.
    _shared: Arc<Shared>,
}

impl std::fmt::Debug for F32Map {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("F32Map")
            .field("mapped", &self.map.is_some())
            .finish_non_exhaustive()
    }
}

pub(super) fn map_f32(shared: &Arc<Shared>) -> io::Result<F32Map> {
    if shared.format != PcmFormat::F32 {
        return Err(io::Error::new(
            io::ErrorKind::InvalidInput,
            "map_f32 needs an f32 spool",
        ));
    }
    let len = usize::try_from(shared.len() * PcmFormat::F32.bytes_per_sample())
        .map_err(io::Error::other)?;
    if len == 0 {
        return Ok(F32Map {
            map: None,
            _shared: Arc::clone(shared),
        });
    }
    // SAFETY: the file is private to this process (anonymous O_TMPFILE, mode 0600, no name), is
    // only ever extended while a writer exists and never truncated, and a `PcmSpool` exists only
    // after the writer finished, so no byte of the mapped range changes or disappears while the
    // mapping lives. This is the memmap2 contract (no concurrent truncation or modification).
    let map = unsafe { MmapOptions::new().len(len).map(&shared.file)? };
    map.advise(Advice::Sequential)?;
    // `Mmap` is page-aligned, so the cast below cannot fail on alignment; check once so that
    // `Deref` never has to.
    bytemuck::try_cast_slice::<u8, f32>(&map).map_err(|e| io::Error::other(e.to_string()))?;
    Ok(F32Map {
        map: Some(map),
        _shared: Arc::clone(shared),
    })
}

impl Deref for F32Map {
    type Target = [f32];

    fn deref(&self) -> &[f32] {
        self.map
            .as_deref()
            .and_then(|bytes| bytemuck::try_cast_slice(bytes).ok())
            .unwrap_or_default()
    }
}
