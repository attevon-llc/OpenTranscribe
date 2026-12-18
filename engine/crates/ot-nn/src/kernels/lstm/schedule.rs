//! How the batch tiles of one LSTM layer are launched: pure arithmetic over the device's
//! cooperative capacity, so the choice is tested without a GPU.

use cudakit::Error;

use super::{TILE_ROWS, UNITS};

/// Tile heights to try, smallest first: a smaller tile is less shared memory per block, so more
/// blocks fit an SM, and gives each SM more independent items to switch between while one tile
/// waits for the exchange (speakrs's `Schedule::TILE_HEIGHTS`, with 4 added for GLiNER's few
/// items at width 384). All even, as the kernel's product requires.
pub(crate) const TILE_HEIGHTS: [usize; 4] = [4, 8, 16, TILE_ROWS];

/// Where a block reads its 16 rows of `W_hh` from.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum WeightsIn {
    /// Staged in shared memory once per launch: the fast path, while a direction's
    /// `16 · hidden²` bytes fit the device's shared memory.
    Shared,
    /// Read from global memory (L2) every step: any width, slower per step.
    Global,
}

impl WeightsIn {
    /// Preferred first.
    pub(crate) const ORDER: [Self; 2] = [Self::Shared, Self::Global];
}

/// Dynamic shared memory of one block: its `16 × hidden` recurrent weights when staged, the
/// `tile_rows × hidden` hidden tile and the `tile_rows × 16` recurrent sums, FP32.
#[must_use]
pub(crate) const fn shared_bytes(hidden: usize, tile_rows: usize, weights: WeightsIn) -> usize {
    let staged = match weights {
        WeightsIn::Shared => 4 * UNITS * hidden,
        WeightsIn::Global => 0,
    };
    4 * (staged + tile_rows * hidden + 4 * UNITS * tile_rows)
}

/// The launches of one layer.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Schedule {
    /// Items per tile.
    pub tile_rows: usize,
    /// Tiles covering the batch.
    pub tiles: usize,
    /// Tiles per cooperative launch of one direction.
    pub tiles_per_launch: usize,
    /// Both directions' grids fit the device together, so the reverse one runs on a side stream.
    pub concurrent: bool,
    /// Where the blocks keep `W_hh`.
    pub weights: WeightsIn,
    /// Dynamic shared memory per block, `shared_bytes`.
    pub shared_bytes: usize,
    /// The hidden width the schedule was made for.
    pub hidden: usize,
}

impl Schedule {
    /// Picks, for the first placement in `placements` that fits ([`WeightsIn::ORDER`] by
    /// default), the smallest tile height whose blocks for both directions fit together, else the
    /// height needing the fewest sequential launches per direction.
    ///
    /// `max_shared` is the dynamic shared memory a block may use; `capacity(bytes)` returns the
    /// blocks one cooperative grid keeps resident and the joint budget of grids running at once
    /// (`None` when unknown, which forbids running the directions together).
    ///
    /// # Errors
    ///
    /// [`Error::Unsupported`] for a width that is not a positive multiple of [`UNITS`], or when
    /// no placement and height fit one tile's `hidden / UNITS` blocks; `capacity`'s error.
    pub(crate) fn plan(
        (batch, hidden): (usize, usize),
        placements: &[WeightsIn],
        max_shared: usize,
        mut capacity: impl FnMut(usize) -> Result<(usize, Option<usize>), Error>,
    ) -> Result<Self, Error> {
        if hidden == 0 || !hidden.is_multiple_of(UNITS) {
            return Err(Error::Unsupported {
                context: "nlstm hidden width",
                reason: format!("{hidden} is not a positive multiple of {UNITS}"),
            });
        }
        for weights in placements {
            if let Some(schedule) =
                Self::plan_placement(batch, hidden, *weights, max_shared, &mut capacity)?
            {
                return Ok(schedule);
            }
        }
        Err(Error::Unsupported {
            context: "nlstm schedule",
            reason: format!(
                "hidden {hidden} needs {} co-resident blocks of {} or more bytes of shared memory \
                 ({max_shared} allowed per block); the device holds fewer",
                hidden / UNITS,
                shared_bytes(hidden, TILE_HEIGHTS[0], WeightsIn::Global)
            ),
        })
    }

    /// [`Self::plan`] for one placement; `None` when no height fits.
    fn plan_placement(
        batch: usize,
        hidden: usize,
        weights: WeightsIn,
        max_shared: usize,
        capacity: &mut impl FnMut(usize) -> Result<(usize, Option<usize>), Error>,
    ) -> Result<Option<Self>, Error> {
        let groups = hidden / UNITS;
        let mut fallback: Option<(usize, Self)> = None;
        for tile_rows in TILE_HEIGHTS {
            let bytes = shared_bytes(hidden, tile_rows, weights);
            if bytes > max_shared {
                continue;
            }
            let (single, joint) = capacity(bytes)?;
            let tiles = batch.div_ceil(tile_rows);
            let schedule = Self {
                tile_rows,
                tiles,
                tiles_per_launch: tiles.max(1),
                concurrent: true,
                weights,
                shared_bytes: bytes,
                hidden,
            };
            if tiles * 2 * groups <= joint.unwrap_or(0).min(single) {
                return Ok(Some(schedule));
            }
            if groups > single {
                continue;
            }
            let per_launch = single / groups;
            let launches = tiles.div_ceil(per_launch);
            if fallback.as_ref().is_none_or(|(best, _)| launches < *best) {
                fallback = Some((
                    launches,
                    Self {
                        tiles_per_launch: per_launch.min(tiles.max(1)),
                        concurrent: false,
                        ..schedule
                    },
                ));
            }
        }
        Ok(fallback.map(|(_, schedule)| schedule))
    }

    /// `(first tile, tiles)` of each launch of one direction.
    pub(crate) fn launches(&self) -> impl Iterator<Item = (usize, usize)> {
        let (tiles, step) = (self.tiles, self.tiles_per_launch.max(1));
        (0..tiles)
            .step_by(step)
            .map(move |first| (first, step.min(tiles - first)))
    }

    /// The exchange words one direction's launches need: two step parities of
    /// `[tile_rows, hidden]` per tile.
    #[must_use]
    pub(crate) const fn state_words(&self) -> usize {
        2 * self.tiles * self.tile_rows * self.hidden
    }
}

#[cfg(test)]
mod tests {
    use super::{Schedule, WeightsIn, shared_bytes};

    // An RTX 3080 Ti at hidden 384: 80 SMs, 99 KB of opt-in shared memory per block and 100 KB
    // per SM (1 KB reserved per block), so 3 blocks per SM at 4 rows and 2 at 8.
    fn ampere(bytes: usize) -> Result<(usize, Option<usize>), cudakit::Error> {
        let per_sm = (102_400 / (bytes + 1024)).min(16);
        Ok((per_sm * 80, Some(per_sm * 80)))
    }

    #[test]
    fn the_gliner_width_runs_both_directions_together_for_a_few_items() {
        let schedule = Schedule::plan((4, 384), &WeightsIn::ORDER, 101_376, ampere).unwrap();
        assert_eq!(
            (schedule.tile_rows, schedule.tiles, schedule.concurrent),
            (4, 1, true)
        );
        assert_eq!(schedule.weights, WeightsIn::Shared);
        assert_eq!(
            schedule.shared_bytes,
            shared_bytes(384, 4, WeightsIn::Shared)
        );
        assert_eq!(schedule.state_words(), 2 * 4 * 384);
        assert_eq!(schedule.launches().collect::<Vec<_>>(), [(0, 1)]);
    }

    #[test]
    fn a_larger_batch_runs_the_directions_one_after_the_other() {
        // 8 items: two 4-row tiles need 2 x 2 x 96 blocks, more than 240.
        let schedule = Schedule::plan((8, 384), &WeightsIn::ORDER, 101_376, ampere).unwrap();
        assert!(!schedule.concurrent);
        assert_eq!((schedule.tile_rows, schedule.tiles_per_launch), (4, 2));
        // 100 items: 4-row tiles would take 13 launches of two tiles; 16-row tiles (2 blocks per
        // SM, one tile per launch) take 7, and 32-row tiles hold 80 blocks, fewer than 96.
        let schedule = Schedule::plan((100, 384), &WeightsIn::ORDER, 101_376, ampere).unwrap();
        assert_eq!((schedule.tile_rows, schedule.tiles), (16, 7));
        let launches: Vec<_> = schedule.launches().collect();
        assert_eq!(launches.len(), 7);
        assert_eq!(launches.last(), Some(&(6, 1)));
        assert_eq!(launches.iter().map(|(_, n)| n).sum::<usize>(), 7);
    }

    #[test]
    fn an_unknown_joint_budget_never_runs_the_directions_together() {
        let schedule = Schedule::plan((1, 384), &WeightsIn::ORDER, 101_376, |b| {
            Ok((ampere(b)?.0, None))
        })
        .unwrap();
        assert!(!schedule.concurrent);
    }

    #[test]
    fn a_width_whose_weights_outgrow_shared_memory_reads_them_from_global_memory() {
        // Hidden 768: one 4-row tile staged is 61,696 bytes, 1 block per SM, 80 < 192 blocks.
        let schedule = Schedule::plan((2, 768), &WeightsIn::ORDER, 101_376, ampere).unwrap();
        assert_eq!(schedule.weights, WeightsIn::Global);
        assert_eq!(
            schedule.shared_bytes,
            shared_bytes(768, 4, WeightsIn::Global)
        );
        // A caller may also ask for the global placement at a width that fits.
        let forced = Schedule::plan((2, 384), &[WeightsIn::Global], 101_376, ampere).unwrap();
        assert_eq!(forced.weights, WeightsIn::Global);
    }

    #[test]
    fn widths_the_kernel_cannot_split_or_hold_are_refused() {
        let all = &WeightsIn::ORDER;
        assert!(Schedule::plan((1, 382), all, 101_376, ampere).is_err());
        assert!(Schedule::plan((1, 0), all, 101_376, ampere).is_err());
        // More shared memory than the device allows for even the smallest staged tile.
        assert!(Schedule::plan((1, 2048), &[WeightsIn::Shared], 101_376, ampere).is_err());
        // Fewer co-resident blocks than one tile needs.
        assert!(Schedule::plan((1, 384), all, 101_376, |_| Ok((90, Some(90)))).is_err());
    }
}
