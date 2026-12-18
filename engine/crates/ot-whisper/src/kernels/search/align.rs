//! `AlignKernels`: the alignment matrix of each replayed window, `walign_norm` then
//! `walign_post` (row 25; section 5.9). Host reference:
//! [`crate::reference::align::post`].
//!
//! The items' records live on the device, written by the caller from `encode_items`
//! through its pinned staging; the launcher is given the same records on the host to check that
//! every read and write stays inside the buffers. Each item's matrix is packed at its offset in
//! `out`, so one copy of `Σ (text + 1) × frames` FP16 values brings every window's matrix home.

use cudakit::cudarc::driver::{
    CudaFunction, CudaStream, CudaView, CudaViewMut, LaunchConfig, PushKernelArg,
};
use cudakit::{Error, check_len, element_count};

use super::step::THREADS;
use crate::kernels::launch::u32_of;
use crate::kernels::{WhisperKernels, WhisperRuntime};
use crate::reference::align::{AlignItem, AlignPost, MEDIAN_WIDTHS};

const NORM: &str = "walign_norm";
const POST: &str = "walign_post";

/// The `walign` entry points the host looks up.
pub(crate) const ENTRIES: &[&str] = &[NORM, POST];

/// Words of an item record (kernel `walign::item::WORDS`): tokens, first row, frames, output
/// offset.
pub const ITEM_WORDS: usize = 4;

/// The capture buffer's geometry: `align` is `[items][positions][heads][pitch]` FP16.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(crate) struct AlignGeometry {
    /// Replay rows `A`, one item each.
    pub items: usize,
    /// Alignment heads captured.
    pub heads: usize,
    /// Positions per row `T`, at most 448.
    pub positions: usize,
    /// Elements from one captured frame row to the next (1,504 in the lane arena for 1,500
    /// frames, so rows stay 16-byte aligned).
    pub pitch: usize,
}

/// One alignment launch: the capture's geometry and its items, on the device and on the host.
#[derive(Debug, Clone, Copy)]
pub(crate) struct AlignBatch<'a> {
    /// The capture buffer's geometry.
    pub geo: AlignGeometry,
    /// [`encode_items`] of `placed`, on the device.
    pub items: &'a CudaView<'a, i32>,
    /// The same items on the host, to check the launch against.
    pub placed: &'a [PlacedItem],
    /// The model's post-processing: without the normalisation `walign_norm` is not launched.
    pub post: AlignPost,
}

/// One item placed in the output.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(crate) struct PlacedItem {
    /// The replayed window.
    pub item: AlignItem,
    /// Where its `[rows][frames]` matrix starts in `out`, in elements.
    pub offset: usize,
}

/// Places `items` back to back; returns them and the output length.
#[must_use]
pub(crate) fn pack(items: &[AlignItem]) -> (Vec<PlacedItem>, usize) {
    let mut offset = 0;
    let placed = items
        .iter()
        .map(|item| {
            let placed = PlacedItem {
                item: *item,
                offset,
            };
            offset += item.rows() * item.frames;
            placed
        })
        .collect();
    (placed, offset)
}

/// The device records of `items`, [`ITEM_WORDS`] `i32` each.
///
/// # Errors
///
/// [`Error::DimensionOverflow`] for a value past `i32::MAX`.
pub(crate) fn encode_items(items: &[PlacedItem]) -> Result<Vec<i32>, Error> {
    let word = |value: usize| {
        i32::try_from(value).map_err(|_| Error::DimensionOverflow {
            context: "align item",
            value,
        })
    };
    items
        .iter()
        .flat_map(|p| [p.item.tokens, p.item.first, p.item.frames, p.offset])
        .map(word)
        .collect()
}

/// The loaded `walign` area.
#[derive(Debug)]
pub(crate) struct AlignKernels {
    norm: CudaFunction,
    post: CudaFunction,
}

impl AlignKernels {
    /// Loads the `walign` area.
    ///
    /// # Errors
    ///
    /// cudakit's error when the area is not compiled in or not built for this device.
    pub(crate) fn load(runtime: &WhisperRuntime) -> Result<Self, Error> {
        let kernels = runtime.load_embedded(WhisperKernels::Align)?;
        Ok(Self {
            norm: kernels.function(NORM)?,
            post: kernels.function(POST)?,
        })
    }

    /// Post-processes the captured attention `align` in place (it is overwritten by its
    /// z-normalised form when the model normalises) and writes each item's matrix into `out`.
    ///
    /// # Errors
    ///
    /// [`Error::BufferLength`] or [`Error::Unsupported`] for a buffer or item that does not fit
    /// `geo`; a launch error.
    pub(crate) fn post(
        &self,
        stream: &CudaStream,
        align: &mut CudaViewMut<'_, u16>,
        batch: &AlignBatch<'_>,
        out: &mut CudaViewMut<'_, u16>,
    ) -> Result<(), Error> {
        let AlignBatch {
            geo,
            items,
            placed,
            post,
        } = *batch;
        let refuse = |reason: &str| {
            Err(Error::Unsupported {
                context: "alignment post-processing",
                reason: reason.to_owned(),
            })
        };
        if geo.heads == 0 || geo.positions == 0 || geo.positions > super::MAX_POSITIONS {
            return refuse("heads must be positive and positions in 1..=448");
        }
        if !MEDIAN_WIDTHS.contains(&post.median_width) {
            return refuse("the median filter runs widths 3 and 7");
        }
        check_len(
            "align capture",
            element_count("align", &[geo.items, geo.positions, geo.heads, geo.pitch])?,
            align.len(),
        )?;
        check_len(
            "align items",
            element_count("items", &[geo.items, ITEM_WORDS])?,
            items.len(),
        )?;
        check_len("align placed items", geo.items, placed.len())?;
        let mut max_rows = 0;
        for p in placed {
            let AlignItem {
                tokens,
                first,
                frames,
            } = p.item;
            if tokens > geo.positions || first >= tokens.max(1) || frames > geo.pitch {
                return refuse(
                    "an item has more tokens than positions, no row to keep, or frames past the pitch",
                );
            }
            if p.offset + p.item.rows() * frames > out.len() {
                return refuse("an item's matrix lies past the end of `out`");
            }
            max_rows = max_rows.max(p.item.rows());
        }
        let (heads, positions, pitch) = (
            u32_of("align heads", geo.heads)?,
            u32_of("align positions", geo.positions)?,
            u32_of("align pitch", geo.pitch)?,
        );
        let item_blocks = u32_of("align items", geo.items)?.max(1);
        let grid = |x: u32| LaunchConfig {
            grid_dim: (x.max(1), item_blocks, 1),
            block_dim: (THREADS, 1, 1),
            shared_mem_bytes: 0,
        };
        let (align_len, items_len, out_len) =
            (align.len() as u64, items.len() as u64, out.len() as u64);
        if post.normalise {
            let mut launch = stream.launch_builder(&self.norm);
            launch
                .arg(&mut *align)
                .arg(&align_len)
                .arg(items)
                .arg(&items_len);
            launch.arg(&heads).arg(&positions).arg(&pitch);
            // SAFETY: `walign_norm(align: DisjointSlice<u16>, items: &[i32], heads, positions,
            // pitch: u32)`; the capture is `items × positions × heads × pitch`, every record
            // keeps its tokens and frames inside it (checked above), grid `(heads, items)`.
            unsafe { launch.launch(grid(heads)) }?;
        }
        let width = u32_of("align median width", post.median_width)?;
        let align = align.as_view();
        let mut launch = stream.launch_builder(&self.post);
        launch
            .arg(&align)
            .arg(&align_len)
            .arg(items)
            .arg(&items_len)
            .arg(&mut *out)
            .arg(&out_len);
        launch.arg(&heads).arg(&positions).arg(&pitch).arg(&width);
        // SAFETY: `walign_post(align: &[u16], items: &[i32], out: DisjointSlice<u16>, heads,
        // positions, pitch, width: u32)`; every item's matrix lies inside `out` (checked above),
        // grid `(max rows, items)`.
        unsafe { launch.launch(grid(u32_of("align rows", max_rows)?)) }?;
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn items_pack_back_to_back_and_encode_four_words_each() {
        let a = AlignItem {
            tokens: 10,
            first: 3,
            frames: 1500,
        };
        let b = AlignItem {
            tokens: 6,
            first: 4,
            frames: 700,
        };
        let (placed, len) = pack(&[a, b]);
        assert_eq!(placed[1].offset, 6 * 1500);
        assert_eq!(len, 6 * 1500 + 700);
        assert_eq!(
            encode_items(&placed).unwrap(),
            [10, 3, 1500, 0, 6, 4, 700, 9000]
        );
    }
}
