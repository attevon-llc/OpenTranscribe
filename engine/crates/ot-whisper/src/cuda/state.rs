//! The lane's device state (plan section 5.0): every buffer the step and search kernels read and
//! write, allocated once so a captured graph keeps its addresses, and the copies a check and an
//! admission make.
//!
//! Admission writes a group through the host image of [`crate::lane::host::LaneArrays`], the
//! same code the host reference lane admits with, then uploads that group's rows alone: no step
//! runs between a check and an admission, so the other rows on the device are what they were
//! (scriptrs `DecodeLane::admit`, `src/cuda/decoder.rs:1040-1110` at `fdc42fd`).

use std::ops::Range;
use std::sync::Arc;

use cudakit::cudarc::driver::{CudaSlice, CudaStream, DeviceRepr, ValidAsZeroBits};
use cudakit::element_count;

use super::DeviceError;
use crate::kernels::search::MAX_CANDIDATES;
use crate::lane::device::{GroupReadback, LaneMirror};
use crate::lane::host::LaneArrays;
use crate::lane::state::{LaneShape, ctl, gstate};

/// Every lane buffer of plan section 5.0 on the device (the capture buffers `align` and `tprob`
/// belong to LN-C4's replay and are not allocated here).
#[derive(Debug)]
pub struct LaneBuffers {
    /// The geometry.
    pub shape: LaneShape,
    /// `[R][T]`.
    pub tok: CudaSlice<i32>,
    /// `[R][T]`.
    pub hist: CudaSlice<i32>,
    /// `[R]`.
    pub pos: CudaSlice<i32>,
    /// `[R]`.
    pub plen: CudaSlice<i32>,
    /// `[R]`.
    pub flags: CudaSlice<u32>,
    /// `[G]`.
    pub xslot: CudaSlice<i32>,
    /// `[R]`.
    pub score: CudaSlice<f32>,
    /// `[R]`.
    pub len: CudaSlice<i32>,
    /// `[R]`.
    pub nsp: CudaSlice<f32>,
    /// `[G][F]`.
    pub fin_score: CudaSlice<f32>,
    /// `[G][F]`.
    pub fin_len: CudaSlice<i32>,
    /// `[G][F][T]`.
    pub fin_hist: CudaSlice<i32>,
    /// `[G][ctl::WORDS]`.
    pub ctl: CudaSlice<u32>,
    /// `[G][gstate::WORDS]`.
    pub gstate: CudaSlice<u32>,
    /// `[layers][R][T][d]` FP16.
    pub kc: CudaSlice<u16>,
    /// As `kc`.
    pub vc: CudaSlice<u16>,
    /// `[R][MAX_CANDIDATES]`: the beam step's candidate scores (workspace).
    pub cand_score: CudaSlice<f32>,
    /// `[R][MAX_CANDIDATES]`: the beam step's candidate tokens (workspace).
    pub cand_token: CudaSlice<u32>,
}

fn zeros<T: DeviceRepr + ValidAsZeroBits>(
    stream: &Arc<CudaStream>,
    context: &'static str,
    shape: &[usize],
) -> Result<CudaSlice<T>, DeviceError> {
    Ok(stream.alloc_zeros(element_count(context, shape)?.max(1))?)
}

fn put<T: DeviceRepr>(
    stream: &Arc<CudaStream>,
    host: &[T],
    device: &mut CudaSlice<T>,
    range: Range<usize>,
) -> Result<(), DeviceError> {
    stream.memcpy_htod(&host[range.clone()], &mut device.slice_mut(range))?;
    Ok(())
}

fn get<T: DeviceRepr + Default + Clone>(
    stream: &Arc<CudaStream>,
    device: &CudaSlice<T>,
    range: Range<usize>,
    host: &mut Vec<T>,
) -> Result<(), DeviceError> {
    host.clear();
    host.resize(range.len(), T::default());
    stream.memcpy_dtoh(&device.slice(range), host.as_mut_slice())?;
    Ok(())
}

impl LaneBuffers {
    /// The buffers of a lane of `shape`, every row cleared (flags 0: no kernel touches a row).
    ///
    /// # Errors
    ///
    /// cudakit's `DimensionOverflow` for a size that overflows; the driver's allocation error.
    pub fn new(stream: &Arc<CudaStream>, shape: LaneShape) -> Result<Self, DeviceError> {
        let (r, g, t, f) = (
            shape.rows(),
            shape.groups,
            shape.positions,
            shape.finished_slots(),
        );
        let cache = [shape.layers, r, t, shape.d_model];
        Ok(Self {
            shape,
            tok: zeros(stream, "tok", &[r, t])?,
            hist: zeros(stream, "hist", &[r, t])?,
            pos: zeros(stream, "pos", &[r])?,
            plen: zeros(stream, "plen", &[r])?,
            flags: zeros(stream, "flags", &[r])?,
            xslot: zeros(stream, "xslot", &[g])?,
            score: zeros(stream, "score", &[r])?,
            len: zeros(stream, "len", &[r])?,
            nsp: zeros(stream, "nsp", &[r])?,
            fin_score: zeros(stream, "fin_score", &[g, f])?,
            fin_len: zeros(stream, "fin_len", &[g, f])?,
            fin_hist: zeros(stream, "fin_hist", &[g, f, t])?,
            ctl: zeros(stream, "ctl", &[g, ctl::WORDS])?,
            gstate: zeros(stream, "gstate", &[g, gstate::WORDS])?,
            kc: zeros(stream, "kc", &cache)?,
            vc: zeros(stream, "vc", &cache)?,
            cand_score: zeros(stream, "cand_score", &[r, MAX_CANDIDATES])?,
            cand_token: zeros(stream, "cand_token", &[r, MAX_CANDIDATES])?,
        })
    }

    /// Bytes [`Self::upload_group`] copies to the device: the group's token and history rows,
    /// its per-row words, slot, finished lengths and records.
    #[must_use]
    pub fn upload_group_bytes(&self) -> u64 {
        let (w, t, f) = (
            self.shape.width,
            self.shape.positions,
            self.shape.finished_slots(),
        );
        ((2 * w * t + 6 * w + 1 + f + ctl::WORDS + gstate::WORDS) * 4) as u64
    }

    /// Bytes [`Self::read_state`] copies to the host.
    #[must_use]
    pub fn read_state_bytes(&self) -> u64 {
        ((2 * self.shape.rows() + self.shape.groups * gstate::WORDS) * 4) as u64
    }

    /// Bytes [`Self::read_group`] copies to the host.
    #[must_use]
    pub fn read_group_bytes(&self) -> u64 {
        let (w, t, f) = (
            self.shape.width,
            self.shape.positions,
            self.shape.finished_slots(),
        );
        ((2 * w * t + 2 * w + 1 + 2 * f + f * t) * 4) as u64
    }

    /// Uploads group `g`'s rows, counters and records from the host image `a`.
    ///
    /// # Errors
    ///
    /// The driver's error when a copy fails.
    pub fn upload_group(
        &mut self,
        stream: &Arc<CudaStream>,
        a: &LaneArrays,
        g: usize,
    ) -> Result<(), DeviceError> {
        let (w, t, f) = (
            self.shape.width,
            self.shape.positions,
            self.shape.finished_slots(),
        );
        let rows = g * w..(g + 1) * w;
        let cells = rows.start * t..rows.end * t;
        put(stream, &a.tok, &mut self.tok, cells.clone())?;
        put(stream, &a.hist, &mut self.hist, cells)?;
        put(stream, &a.pos, &mut self.pos, rows.clone())?;
        put(stream, &a.plen, &mut self.plen, rows.clone())?;
        put(stream, &a.flags, &mut self.flags, rows.clone())?;
        put(stream, &a.score, &mut self.score, rows.clone())?;
        put(stream, &a.len, &mut self.len, rows.clone())?;
        put(stream, &a.nsp, &mut self.nsp, rows)?;
        put(stream, &a.xslot, &mut self.xslot, g..g + 1)?;
        put(stream, &a.fin_len, &mut self.fin_len, g * f..(g + 1) * f)?;
        let words = |n: usize| g * n..(g + 1) * n;
        stream.memcpy_htod(&a.ctl[g][..], &mut self.ctl.slice_mut(words(ctl::WORDS)))?;
        stream.memcpy_htod(
            &a.gstate[g][..],
            &mut self.gstate.slice_mut(words(gstate::WORDS)),
        )?;
        Ok(())
    }

    /// Reads every row's flags and position and every group's counters into `mirror`; waits for
    /// the device.
    ///
    /// # Errors
    ///
    /// The driver's error when a copy fails.
    pub fn read_state(
        &self,
        stream: &Arc<CudaStream>,
        mirror: &mut LaneMirror,
    ) -> Result<(), DeviceError> {
        let (r, g) = (self.shape.rows(), self.shape.groups);
        get(stream, &self.flags, 0..r, &mut mirror.flags)?;
        get(stream, &self.pos, 0..r, &mut mirror.pos)?;
        let mut words = Vec::new();
        get(stream, &self.gstate, 0..g * gstate::WORDS, &mut words)?;
        stream.synchronize()?;
        mirror.gstate = words
            .chunks_exact(gstate::WORDS)
            .map(|c| {
                let mut record = [0; gstate::WORDS];
                record.copy_from_slice(c);
                record
            })
            .collect();
        Ok(())
    }

    /// Reads finished group `g` into `out`; waits for the device.
    ///
    /// # Errors
    ///
    /// [`DeviceError::Shape`] for a group outside the lane; the driver's error when a copy fails.
    pub fn read_group(
        &self,
        stream: &Arc<CudaStream>,
        g: usize,
        out: &mut GroupReadback,
    ) -> Result<(), DeviceError> {
        let (w, t, f) = (
            self.shape.width,
            self.shape.positions,
            self.shape.finished_slots(),
        );
        if g >= self.shape.groups {
            return Err(DeviceError::Shape(format!("group {g} outside the lane")));
        }
        let rows = g * w..(g + 1) * w;
        get(
            stream,
            &self.tok,
            rows.start * t..rows.end * t,
            &mut out.tok,
        )?;
        get(
            stream,
            &self.hist,
            rows.start * t..rows.end * t,
            &mut out.hist,
        )?;
        get(stream, &self.score, rows.clone(), &mut out.score)?;
        get(stream, &self.len, rows.clone(), &mut out.len)?;
        let mut nsp = Vec::new();
        get(stream, &self.nsp, rows.start..rows.start + 1, &mut nsp)?;
        get(
            stream,
            &self.fin_score,
            g * f..(g + 1) * f,
            &mut out.fin_score,
        )?;
        get(stream, &self.fin_len, g * f..(g + 1) * f, &mut out.fin_len)?;
        get(
            stream,
            &self.fin_hist,
            g * f * t..(g + 1) * f * t,
            &mut out.fin_hist,
        )?;
        stream.synchronize()?;
        out.nsp = nsp.first().copied().unwrap_or(0.0);
        Ok(())
    }
}
