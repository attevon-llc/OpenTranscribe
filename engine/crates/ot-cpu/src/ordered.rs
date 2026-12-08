//! Work made on the pool and used in order on the calling thread: the shape of a recurrence fed
//! by an encoder, where each block's input can be computed in parallel but the blocks must be
//! consumed one after another (Silero's LSTM after its convolutions).
//!
//! [`Compute::produce_in_order`] spawns every item on the pool with
//! [`rayon::ThreadPool::in_place_scope_fifo`], whose body runs on the calling thread, not on a
//! pool thread: the caller consumes the items in index order as they complete, so its sequential
//! work overlaps the pool's, and no pool thread ever blocks waiting for another (a pool of one
//! thread cannot deadlock). The scope returns only when every spawned item has finished.
//!
//! Docs: <https://docs.rs/rayon/1.12.0/rayon/struct.ThreadPool.html#method.in_place_scope_fifo>,
//! <https://docs.rs/rayon/1.12.0/rayon/struct.ScopeFifo.html#method.spawn_fifo>,
//! <https://doc.rust-lang.org/std/sync/mpsc/fn.channel.html>.

use std::collections::BTreeMap;
use std::sync::mpsc;

use crate::Compute;

impl Compute {
    /// `produce(0)..produce(n)` on the pool (first in, first started), each result handed to
    /// `consume` on the calling thread in index order as soon as it and every earlier one are
    /// ready. Stops consuming at the first error `consume` returns (the items already started
    /// still finish).
    ///
    /// # Errors
    ///
    /// The first error `consume` returns.
    pub fn produce_in_order<T, E, P, C>(
        &self,
        n: usize,
        produce: P,
        mut consume: C,
    ) -> Result<(), E>
    where
        T: Send,
        P: Fn(usize) -> T + Sync,
        C: FnMut(T) -> Result<(), E>,
    {
        if n <= 1 {
            return (0..n).try_for_each(|i| consume(produce(i)));
        }
        let (tx, rx) = mpsc::channel();
        let produce = &produce;
        self.pool.in_place_scope_fifo(|scope| {
            for i in 0..n {
                let tx = tx.clone();
                scope.spawn_fifo(move |_| {
                    // The receiver is gone only after `consume` failed; the item is not wanted.
                    let _unwanted = tx.send((i, produce(i)));
                });
            }
            drop(tx);
            let mut ready = BTreeMap::new();
            let mut next = 0;
            for (i, item) in rx {
                ready.insert(i, item);
                while let Some(item) = ready.remove(&next) {
                    consume(item)?;
                    next += 1;
                }
            }
            Ok(())
        })
    }
}
