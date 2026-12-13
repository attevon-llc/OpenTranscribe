//! The packed records a check and an admission move across PCIe: the lane's buffers a copy
//! needs, laid end to end as 32-bit words, so each crosses in one copy through a page-locked
//! [`super::staging::Staging`] buffer instead of one pageable copy per buffer.
//!
//! | Record | Words, in order | When |
//! |---|---|---|
//! | [`StateRecord`] | `flags[R]`, `pos[R]`, `gstate[G][8]` | every check |
//! | [`GroupRecord`] | `tok[W][T]`, `hist[W][T]`, `score[W]`, `len[W]`, `nsp[1]`, `fin_score[F]`, `fin_len[F]`, `fin_hist[F][T]` of one group | a finished window |
//! | [`UploadRecord`] | `tok[W][T]`, `hist[W][T]`, `pos[W]`, `plen[W]`, `flags[W]`, `score[W]`, `len[W]`, `nsp[W]`, `xslot[1]`, `fin_len[F]`, `ctl[16]`, `gstate[8]` of one group | an admission write |
//!
//! The device side copies each buffer's range into (or out of) the record's place in a device
//! scratch buffer, device to device, and the record crosses once. This module is the layout and
//! the host side of the packing, so it is checked without a card.

use std::ops::Range;

use super::staging::Word;
use crate::lane::device::{GroupReadback, LaneMirror};
use crate::lane::host::LaneArrays;
use crate::lane::state::{LaneShape, ctl, gstate};

/// Consecutive ranges of `lens`.
fn ranges<const N: usize>(lens: [usize; N]) -> [Range<usize>; N] {
    let mut at = 0;
    lens.map(|n| {
        let r = at..at + n;
        at += n;
        r
    })
}

fn unpack<T: Word>(words: &[u32], out: &mut Vec<T>) {
    out.clear();
    out.extend(words.iter().map(|w| T::from_word(*w)));
}

fn pack<T: Word>(values: &[T], out: &mut [u32]) {
    for (o, v) in out.iter_mut().zip(values) {
        *o = v.to_word();
    }
}

/// `flags`, `pos`, `gstate` of the whole lane.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct StateRecord {
    /// Where each buffer sits in the record.
    pub flags: Range<usize>,
    /// As `flags`.
    pub pos: Range<usize>,
    /// As `flags`.
    pub gstate: Range<usize>,
}

impl StateRecord {
    /// The record of a lane of `shape`.
    #[must_use]
    pub fn of(shape: &LaneShape) -> Self {
        let [flags, pos, gstate] =
            ranges([shape.rows(), shape.rows(), shape.groups * gstate::WORDS]);
        Self { flags, pos, gstate }
    }

    /// Words of the record.
    #[must_use]
    pub fn len(&self) -> usize {
        self.gstate.end
    }

    /// Whether the record is empty (a lane without rows).
    #[must_use]
    pub fn is_empty(&self) -> bool {
        self.len() == 0
    }

    /// The lane state the record holds, into `mirror`.
    pub fn unpack(&self, words: &[u32], mirror: &mut LaneMirror) {
        unpack(&words[self.flags.clone()], &mut mirror.flags);
        unpack(&words[self.pos.clone()], &mut mirror.pos);
        mirror.gstate = words[self.gstate.clone()]
            .chunks_exact(gstate::WORDS)
            .map(|c| {
                let mut record = [0; gstate::WORDS];
                record.copy_from_slice(c);
                record
            })
            .collect();
    }
}

/// One finished group's rows and finished candidates.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct GroupRecord {
    /// Where each buffer's group range sits in the record.
    pub tok: Range<usize>,
    /// As `tok`.
    pub hist: Range<usize>,
    /// As `tok`.
    pub score: Range<usize>,
    /// As `tok`.
    pub len: Range<usize>,
    /// As `tok`: the first row's alone.
    pub nsp: Range<usize>,
    /// As `tok`.
    pub fin_score: Range<usize>,
    /// As `tok`.
    pub fin_len: Range<usize>,
    /// As `tok`.
    pub fin_hist: Range<usize>,
}

impl GroupRecord {
    /// The record of a group of a lane of `shape`.
    #[must_use]
    pub fn of(shape: &LaneShape) -> Self {
        let (w, t, f) = (shape.width, shape.positions, shape.finished_slots());
        let [tok, hist, score, len, nsp, fin_score, fin_len, fin_hist] =
            ranges([w * t, w * t, w, w, 1, f, f, f * t]);
        Self {
            tok,
            hist,
            score,
            len,
            nsp,
            fin_score,
            fin_len,
            fin_hist,
        }
    }

    /// Words of the record.
    #[must_use]
    pub fn len(&self) -> usize {
        self.fin_hist.end
    }

    /// Whether the record is empty (never for a lane with rows).
    #[must_use]
    pub fn is_empty(&self) -> bool {
        self.len() == 0
    }

    /// The group the record holds, into `out`.
    pub fn unpack(&self, words: &[u32], out: &mut GroupReadback) {
        unpack(&words[self.tok.clone()], &mut out.tok);
        unpack(&words[self.hist.clone()], &mut out.hist);
        unpack(&words[self.score.clone()], &mut out.score);
        unpack(&words[self.len.clone()], &mut out.len);
        out.nsp = f32::from_word(words[self.nsp.start]);
        unpack(&words[self.fin_score.clone()], &mut out.fin_score);
        unpack(&words[self.fin_len.clone()], &mut out.fin_len);
        unpack(&words[self.fin_hist.clone()], &mut out.fin_hist);
    }
}

/// One group's admission: its rows, counters and records.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct UploadRecord {
    /// Where each buffer's group range sits in the record.
    pub tok: Range<usize>,
    /// As `tok`.
    pub hist: Range<usize>,
    /// As `tok`.
    pub pos: Range<usize>,
    /// As `tok`.
    pub plen: Range<usize>,
    /// As `tok`.
    pub flags: Range<usize>,
    /// As `tok`.
    pub score: Range<usize>,
    /// As `tok`.
    pub len: Range<usize>,
    /// As `tok`.
    pub nsp: Range<usize>,
    /// As `tok`.
    pub xslot: Range<usize>,
    /// As `tok`.
    pub fin_len: Range<usize>,
    /// As `tok`.
    pub ctl: Range<usize>,
    /// As `tok`.
    pub gstate: Range<usize>,
}

impl UploadRecord {
    /// The record of a group of a lane of `shape`.
    #[must_use]
    pub fn of(shape: &LaneShape) -> Self {
        let (w, t, f) = (shape.width, shape.positions, shape.finished_slots());
        let [
            tok,
            hist,
            pos,
            plen,
            flags,
            score,
            len,
            nsp,
            xslot,
            fin_len,
            ctl,
            gstate,
        ] = ranges([
            w * t,
            w * t,
            w,
            w,
            w,
            w,
            w,
            w,
            1,
            f,
            ctl::WORDS,
            gstate::WORDS,
        ]);
        Self {
            tok,
            hist,
            pos,
            plen,
            flags,
            score,
            len,
            nsp,
            xslot,
            fin_len,
            ctl,
            gstate,
        }
    }

    /// Words of the record.
    #[must_use]
    pub fn len(&self) -> usize {
        self.gstate.end
    }

    /// Whether the record is empty (never for a lane with rows).
    #[must_use]
    pub fn is_empty(&self) -> bool {
        self.len() == 0
    }

    /// Packs group `g` of the host image `a` into `out` (at least [`Self::len`] words).
    pub fn pack(&self, a: &LaneArrays, g: usize, out: &mut [u32]) {
        let (w, t, f) = (a.shape.width, a.shape.positions, a.shape.finished_slots());
        let rows = g * w..(g + 1) * w;
        let cells = rows.start * t..rows.end * t;
        pack(&a.tok[cells.clone()], &mut out[self.tok.clone()]);
        pack(&a.hist[cells], &mut out[self.hist.clone()]);
        pack(&a.pos[rows.clone()], &mut out[self.pos.clone()]);
        pack(&a.plen[rows.clone()], &mut out[self.plen.clone()]);
        pack(&a.flags[rows.clone()], &mut out[self.flags.clone()]);
        pack(&a.score[rows.clone()], &mut out[self.score.clone()]);
        pack(&a.len[rows.clone()], &mut out[self.len.clone()]);
        pack(&a.nsp[rows], &mut out[self.nsp.clone()]);
        pack(&a.xslot[g..=g], &mut out[self.xslot.clone()]);
        pack(
            &a.fin_len[g * f..(g + 1) * f],
            &mut out[self.fin_len.clone()],
        );
        pack(&a.ctl[g], &mut out[self.ctl.clone()]);
        pack(&a.gstate[g], &mut out[self.gstate.clone()]);
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn shape() -> LaneShape {
        LaneShape {
            groups: 3,
            width: 2,
            positions: 5,
            layers: 1,
            d_model: 1,
            capture_heads: 0,
            frames: 0,
            decode_capture: false,
            patience: 1.0,
        }
    }

    /// A host image whose every value differs, negative and fractional ones included.
    fn image() -> LaneArrays {
        let mut a = LaneArrays::new(shape());
        let mut n = 0_i32;
        let mut next = || {
            n += 1;
            n
        };
        for v in a.tok.iter_mut().chain(&mut a.hist).chain(&mut a.pos) {
            *v = -next();
        }
        for v in a.plen.iter_mut().chain(&mut a.len).chain(&mut a.fin_len) {
            *v = next();
        }
        for v in a.fin_hist.iter_mut().chain(&mut a.xslot) {
            *v = next();
        }
        for v in a.flags.iter_mut() {
            *v = next().unsigned_abs();
        }
        for v in a.score.iter_mut().chain(&mut a.nsp).chain(&mut a.fin_score) {
            *v = -0.5 - f32::from(i16::try_from(next()).unwrap_or(0));
        }
        for record in &mut a.gstate {
            for v in record.iter_mut() {
                *v = next().unsigned_abs();
            }
        }
        for record in &mut a.ctl {
            for v in record.iter_mut() {
                *v = next().unsigned_abs();
            }
        }
        a
    }

    /// The lane buffers laid out as the device holds them, as words, by name.
    fn device_words(a: &LaneArrays, name: &str) -> Vec<u32> {
        fn w<T: Word>(v: &[T]) -> Vec<u32> {
            v.iter().map(|x| x.to_word()).collect()
        }
        match name {
            "flags" => w(&a.flags),
            "pos" => w(&a.pos),
            "gstate" => a.gstate.iter().flatten().copied().collect(),
            "tok" => w(&a.tok),
            "hist" => w(&a.hist),
            "score" => w(&a.score),
            "len" => w(&a.len),
            "nsp" => w(&a.nsp),
            "fin_score" => w(&a.fin_score),
            "fin_len" => w(&a.fin_len),
            "fin_hist" => w(&a.fin_hist),
            other => panic!("{other}"),
        }
    }

    #[test]
    fn a_state_record_reads_back_what_three_copies_did() {
        let (a, shape) = (image(), shape());
        let record = StateRecord::of(&shape);
        let mut words = vec![0; record.len()];
        for (range, name) in [
            (&record.flags, "flags"),
            (&record.pos, "pos"),
            (&record.gstate, "gstate"),
        ] {
            words[range.clone()].copy_from_slice(&device_words(&a, name));
        }
        let mut mirror = LaneMirror::default();
        record.unpack(&words, &mut mirror);
        assert_eq!(mirror.flags, a.flags);
        assert_eq!(mirror.pos, a.pos);
        assert_eq!(mirror.gstate, a.gstate);
        assert_eq!(record.len(), 2 * 6 + 3 * gstate::WORDS);
    }

    #[test]
    fn a_group_record_reads_back_what_eight_copies_did() {
        let (a, shape) = (image(), shape());
        let (w, t, f) = (shape.width, shape.positions, shape.finished_slots());
        let record = GroupRecord::of(&shape);
        let g = 1;
        let rows = g * w..(g + 1) * w;
        let mut words = vec![0; record.len()];
        let sources = [
            (&record.tok, "tok", rows.start * t..rows.end * t),
            (&record.hist, "hist", rows.start * t..rows.end * t),
            (&record.score, "score", rows.clone()),
            (&record.len, "len", rows.clone()),
            (&record.nsp, "nsp", rows.start..rows.start + 1),
            (&record.fin_score, "fin_score", g * f..(g + 1) * f),
            (&record.fin_len, "fin_len", g * f..(g + 1) * f),
            (&record.fin_hist, "fin_hist", g * f * t..(g + 1) * f * t),
        ];
        for (at, name, from) in sources {
            words[at.clone()].copy_from_slice(&device_words(&a, name)[from]);
        }
        let mut out = GroupReadback::default();
        record.unpack(&words, &mut out);
        assert_eq!(out.tok, a.tok[rows.start * t..rows.end * t]);
        assert_eq!(out.hist, a.hist[rows.start * t..rows.end * t]);
        assert_eq!(out.score, a.score[rows.clone()]);
        assert_eq!(out.len, a.len[rows.clone()]);
        assert_eq!(out.nsp.to_bits(), a.nsp[rows.start].to_bits());
        assert_eq!(out.fin_score, a.fin_score[g * f..(g + 1) * f]);
        assert_eq!(out.fin_len, a.fin_len[g * f..(g + 1) * f]);
        assert_eq!(out.fin_hist, a.fin_hist[g * f * t..(g + 1) * f * t]);
    }

    #[test]
    fn an_upload_record_carries_one_group_s_rows_and_records() {
        let (a, shape) = (image(), shape());
        let (w, t, f) = (shape.width, shape.positions, shape.finished_slots());
        let record = UploadRecord::of(&shape);
        let g = 2;
        let mut words = vec![0; record.len()];
        record.pack(&a, g, &mut words);
        let rows = g * w..(g + 1) * w;
        let back = |r: &Range<usize>| words[r.clone()].to_vec();
        let i32s = |v: &[i32]| v.iter().map(|x| x.to_word()).collect::<Vec<_>>();
        assert_eq!(
            back(&record.tok),
            i32s(&a.tok[rows.start * t..rows.end * t])
        );
        assert_eq!(back(&record.pos), i32s(&a.pos[rows.clone()]));
        assert_eq!(back(&record.xslot), i32s(&a.xslot[g..=g]));
        assert_eq!(back(&record.fin_len), i32s(&a.fin_len[g * f..(g + 1) * f]));
        assert_eq!(back(&record.ctl), a.ctl[g].to_vec());
        assert_eq!(back(&record.gstate), a.gstate[g].to_vec());
        assert_eq!(
            back(&record.score),
            a.score[rows]
                .iter()
                .map(|x| x.to_bits())
                .collect::<Vec<_>>()
        );
    }
}
