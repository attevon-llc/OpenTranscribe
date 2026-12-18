//! The lane's device state: every buffer the step and search kernels read and
//! write, allocated once so a captured graph keeps its addresses, and the copies a check and an
//! admission make.
//!
//! Admission writes a group through the host image of `crate::lane::host::LaneArrays`, the
//! same code the host reference lane admits with, then uploads that group's rows alone: no step
//! runs between a check and an admission, so the other rows on the device are what they were
//! (scriptrs `DecodeLane::admit`, `src/cuda/decoder.rs:1040-1110` at `fdc42fd`).
//!
//! Every copy is one packed record ([`super::record`]) through a page-locked buffer
//! ([`super::staging`]): the buffers it covers are gathered into (or scattered from) the device
//! scratch `pack` by device-to-device copies, and the record crosses PCIe once. A check reads one
//! record, a finished window one, an admission writes one per group.

use std::ops::Range;
use std::sync::Arc;

use cudakit::cudarc::driver::{CudaSlice, CudaStream, DeviceRepr, ValidAsZeroBits};
use cudakit::element_count;

use super::DeviceError;
use super::record::{GroupRecord, StateRecord, UploadRecord};
use super::staging::{Staging, Way, Word, words, words_mut};
use crate::kernels::search::MAX_CANDIDATES;
use crate::lane::device::{GroupReadback, LaneMirror};
use crate::lane::host::LaneArrays;
use crate::lane::state::{LaneShape, ctl, gstate};

/// Every lane buffer on the device (the capture buffer `align` and the alignment passes'
/// buffers belong to [`super::align::DeviceAligner`] and are not allocated here).
#[derive(Debug)]
pub(crate) struct LaneBuffers {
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
    /// The device side of a packed record: [`pack_words`] words.
    pack: CudaSlice<u32>,
    /// Page-locked: where a check's state and a finished group land.
    down: Staging<u32>,
    /// Page-locked, write-combined: an admitted group's record.
    up: Staging<u32>,
}

/// Words of the device scratch a packed record passes through: the largest of the three.
#[must_use]
pub(crate) fn pack_words(shape: &LaneShape) -> usize {
    StateRecord::of(shape)
        .len()
        .max(GroupRecord::of(shape).len())
        .max(UploadRecord::of(shape).len())
}

/// Copies `src` into words `at` of `pack`, device to device.
fn gather<T: Word>(
    stream: &Arc<CudaStream>,
    src: &CudaSlice<T>,
    from: Range<usize>,
    pack: &mut CudaSlice<u32>,
    at: &Range<usize>,
) -> Result<(), DeviceError> {
    let view = src.slice(from);
    let bits = words(&view)?;
    stream.memcpy_dtod(&bits, &mut pack.slice_mut(at.clone()))?;
    Ok(())
}

/// Copies words `at` of `pack` into `dst[to]`, device to device.
fn scatter<T: Word>(
    stream: &Arc<CudaStream>,
    pack: &CudaSlice<u32>,
    at: &Range<usize>,
    dst: &mut CudaSlice<T>,
    to: Range<usize>,
) -> Result<(), DeviceError> {
    let mut view = dst.slice_mut(to);
    let mut bits = words_mut(&mut view)?;
    stream.memcpy_dtod(&pack.slice(at.clone()), &mut bits)?;
    Ok(())
}

fn zeros<T: DeviceRepr + ValidAsZeroBits>(
    stream: &Arc<CudaStream>,
    context: &'static str,
    shape: &[usize],
) -> Result<CudaSlice<T>, DeviceError> {
    Ok(stream.alloc_zeros(element_count(context, shape)?.max(1))?)
}

impl LaneBuffers {
    /// The buffers of a lane of `shape`, every row cleared (flags 0: no kernel touches a row).
    ///
    /// # Errors
    ///
    /// cudakit's `DimensionOverflow` for a size that overflows; the driver's allocation error.
    pub(crate) fn new(stream: &Arc<CudaStream>, shape: LaneShape) -> Result<Self, DeviceError> {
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
            pack: zeros(stream, "pack", &[pack_words(&shape)])?,
            down: Staging::new(
                stream,
                StateRecord::of(&shape)
                    .len()
                    .max(GroupRecord::of(&shape).len()),
                Way::Download,
            )?,
            up: Staging::new(stream, UploadRecord::of(&shape).len(), Way::Upload)?,
        })
    }

    /// Bytes [`Self::upload_group`] copies to the device: the group's token and history rows,
    /// its per-row words, slot, finished lengths and records.
    #[must_use]
    pub(crate) fn upload_group_bytes(&self) -> u64 {
        (UploadRecord::of(&self.shape).len() * 4) as u64
    }

    /// Bytes [`Self::read_state`] copies to the host.
    #[must_use]
    pub(crate) fn read_state_bytes(&self) -> u64 {
        (StateRecord::of(&self.shape).len() * 4) as u64
    }

    /// Bytes [`Self::read_group`] copies to the host.
    #[must_use]
    pub(crate) fn read_group_bytes(&self) -> u64 {
        (GroupRecord::of(&self.shape).len() * 4) as u64
    }

    /// Uploads group `g`'s rows, counters and records from the host image `a`: one record
    /// through the upload staging, scattered on the device.
    ///
    /// # Errors
    ///
    /// The driver's error when a copy fails.
    pub(crate) fn upload_group(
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
        let record = UploadRecord::of(&self.shape);
        record.pack(a, g, self.up.write()?);
        self.up
            .upload(stream, 0, &mut self.pack.slice_mut(..record.len()))?;
        let rows = g * w..(g + 1) * w;
        let cells = rows.start * t..rows.end * t;
        let pack = &self.pack;
        scatter(stream, pack, &record.tok, &mut self.tok, cells.clone())?;
        scatter(stream, pack, &record.hist, &mut self.hist, cells)?;
        scatter(stream, pack, &record.pos, &mut self.pos, rows.clone())?;
        scatter(stream, pack, &record.plen, &mut self.plen, rows.clone())?;
        scatter(stream, pack, &record.flags, &mut self.flags, rows.clone())?;
        scatter(stream, pack, &record.score, &mut self.score, rows.clone())?;
        scatter(stream, pack, &record.len, &mut self.len, rows.clone())?;
        scatter(stream, pack, &record.nsp, &mut self.nsp, rows)?;
        scatter(stream, pack, &record.xslot, &mut self.xslot, g..g + 1)?;
        scatter(
            stream,
            pack,
            &record.fin_len,
            &mut self.fin_len,
            g * f..(g + 1) * f,
        )?;
        let words = |n: usize| g * n..(g + 1) * n;
        scatter(stream, pack, &record.ctl, &mut self.ctl, words(ctl::WORDS))?;
        scatter(
            stream,
            pack,
            &record.gstate,
            &mut self.gstate,
            words(gstate::WORDS),
        )?;
        Ok(())
    }

    /// Reads every row's flags and position and every group's counters into `mirror`; waits for
    /// the device.
    ///
    /// # Errors
    ///
    /// The driver's error when a copy fails.
    pub(crate) fn read_state(
        &mut self,
        stream: &Arc<CudaStream>,
        mirror: &mut LaneMirror,
    ) -> Result<(), DeviceError> {
        let (r, g) = (self.shape.rows(), self.shape.groups);
        let record = StateRecord::of(&self.shape);
        gather(stream, &self.flags, 0..r, &mut self.pack, &record.flags)?;
        gather(stream, &self.pos, 0..r, &mut self.pack, &record.pos)?;
        gather(
            stream,
            &self.gstate,
            0..g * gstate::WORDS,
            &mut self.pack,
            &record.gstate,
        )?;
        self.down
            .download(stream, &self.pack.slice(..record.len()))?;
        record.unpack(&self.down.read()?[..record.len()], mirror);
        Ok(())
    }

    /// Reads finished group `g` into `out`; waits for the device.
    ///
    /// # Errors
    ///
    /// [`DeviceError::Shape`] for a group outside the lane; the driver's error when a copy fails.
    pub(crate) fn read_group(
        &mut self,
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
        let record = GroupRecord::of(&self.shape);
        let rows = g * w..(g + 1) * w;
        let cells = rows.start * t..rows.end * t;
        let pack = &mut self.pack;
        gather(stream, &self.tok, cells.clone(), pack, &record.tok)?;
        gather(stream, &self.hist, cells, pack, &record.hist)?;
        gather(stream, &self.score, rows.clone(), pack, &record.score)?;
        gather(stream, &self.len, rows.clone(), pack, &record.len)?;
        gather(
            stream,
            &self.nsp,
            rows.start..rows.start + 1,
            pack,
            &record.nsp,
        )?;
        let fin = g * f..(g + 1) * f;
        gather(
            stream,
            &self.fin_score,
            fin.clone(),
            pack,
            &record.fin_score,
        )?;
        gather(stream, &self.fin_len, fin, pack, &record.fin_len)?;
        gather(
            stream,
            &self.fin_hist,
            g * f * t..(g + 1) * f * t,
            pack,
            &record.fin_hist,
        )?;
        self.down
            .download(stream, &self.pack.slice(..record.len()))?;
        record.unpack(&self.down.read()?[..record.len()], out);
        Ok(())
    }
}
