//! Token walks through the history table (see [`super::state`]).

use std::ops::Range;

/// The tokens at `positions` of a hypothesis whose history row is `hist`: position `j` is
/// `tok[(hist[j] - base) * t + j]`. `tok` holds rows `base..` of the lane, `t` positions each.
///
/// Returns `None` when an entry names a row outside `tok` or a token is negative, which only a
/// corrupt state gives.
#[must_use]
pub(crate) fn walk(
    tok: &[i32],
    t: usize,
    base: usize,
    hist: &[i32],
    positions: Range<usize>,
) -> Option<Vec<u32>> {
    positions
        .map(|j| {
            let row = usize::try_from(*hist.get(j)?).ok()?.checked_sub(base)?;
            u32::try_from(*tok.get(row * t + j)?).ok()
        })
        .collect()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_walk_follows_each_position_to_the_row_that_holds_it() {
        // Two rows of four positions, rows 6 and 7 of the lane. Row 7's hypothesis took
        // positions 0..2 from row 6 and position 2 from itself.
        let tok = [10, 11, 12, 13, 20, 21, 22, 23];
        let hist = [6, 6, 7, -1];
        assert_eq!(walk(&tok, 4, 6, &hist, 0..3), Some(vec![10, 11, 22]));
        assert_eq!(walk(&tok, 4, 6, &hist, 1..1), Some(vec![]));
        assert_eq!(walk(&tok, 4, 6, &hist, 2..4), None);
        assert_eq!(walk(&tok, 4, 7, &hist, 0..1), None);
    }
}
