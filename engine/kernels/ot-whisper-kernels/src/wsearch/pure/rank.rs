// SPDX-License-Identifier: Apache-2.0
//! The order every search choice uses: the higher key first, equal keys to the lower id.
//!
//! CTranslate2 takes the first maximum (`std::max_element`) for a greedy choice and, for beam
//! search, the top `2W` candidates with ties to the lower flat index (`src/decoding.cc:539-580`;
//! the host `reference::search::beam` pins the tie rule). A short sorted list per thread and a
//! block-wide merge of the list heads give the same top `k` as a stable sort of the whole row.

/// The longest list kept: `2W` for the widest beam the device supports (`W = 8`).
pub const MAX_K: usize = 16;

/// A scored id: a token with its log probability or cumulative score.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct Ranked {
    /// The score; higher is better.
    pub key: f32,
    /// The token id (or any index); lower wins a tie.
    pub id: u32,
}

impl Ranked {
    /// Ranks after every real candidate, including a banned one at minus infinity.
    pub const EMPTY: Self = Self {
        key: f32::NEG_INFINITY,
        id: u32::MAX,
    };
}

/// Whether `a` ranks before `b`.
#[inline(always)]
pub fn before(a: Ranked, b: Ranked) -> bool {
    a.key > b.key || (a.key == b.key && a.id < b.id)
}

/// The better of two.
#[inline(always)]
pub fn best(a: Ranked, b: Ranked) -> Ranked {
    if before(b, a) { b } else { a }
}

/// Inserts `c` into `list[..len]`, sorted best first and capped at `k <= MAX_K` entries; returns
/// the new length. A candidate that ties the last kept one is dropped, because ids arrive in
/// increasing order within one thread.
#[inline(always)]
pub fn insert(list: &mut [Ranked; MAX_K], len: usize, k: usize, c: Ranked) -> usize {
    if len == k && !before(c, list[k - 1]) {
        return len;
    }
    let mut at = if len < k { len } else { k - 1 };
    while at > 0 && before(c, list[at - 1]) {
        list[at] = list[at - 1];
        at -= 1;
    }
    list[at] = c;
    if len < k { len + 1 } else { len }
}
