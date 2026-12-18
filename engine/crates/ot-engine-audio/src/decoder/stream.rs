//! The block channel between a decode and its reader, with an explicit end of stream.
//!
//! A closed channel cannot tell a complete decode from a decode task that panicked, returned
//! early or was dropped when the runtime shut down: each of them drops the sender. So the decode
//! side ends the stream on purpose, with [`BlockSender::finish`] or [`BlockSender::fail`], and the
//! reader turns a close without either into [`DecodeError::Interrupted`], never into the end of
//! the recording.
//!
//! Docs: <https://docs.rs/tokio/1.54.1/tokio/sync/mpsc/struct.Receiver.html#cancel-safety>
//! (`recv` is cancel safe, and so is [`BlockStream::recv`], which changes its own state only after
//! `recv` returns).

use tokio::sync::mpsc;

use super::{BLOCK_CHANNEL_CAPACITY, PcmBlock};
use crate::errors::DecodeError;

#[derive(Debug)]
enum Item {
    Block(PcmBlock),
    End,
    Failed(DecodeError),
}

/// A bounded block channel (`BLOCK_CHANNEL_CAPACITY`): the decode's sender and the reader's
/// stream.
#[must_use]
pub fn block_channel() -> (BlockSender, BlockStream) {
    let (tx, rx) = mpsc::channel(BLOCK_CHANNEL_CAPACITY);
    (BlockSender { tx }, BlockStream { rx, done: false })
}

/// The decode's side: blocks, then exactly one `finish` or
/// `fail`. Dropping it without either reads as an interrupted decode.
#[derive(Debug)]
pub struct BlockSender {
    tx: mpsc::Sender<Item>,
}

impl BlockSender {
    /// Sends one block, waiting while the channel is full (backpressure).
    ///
    /// # Errors
    /// [`DecodeError::Cancelled`] when the reader is gone.
    pub async fn send(&self, block: PcmBlock) -> Result<(), DecodeError> {
        self.tx
            .send(Item::Block(block))
            .await
            .map_err(|_| DecodeError::Cancelled)
    }

    /// [`send`](Self::send) from a blocking-pool thread.
    ///
    /// # Errors
    /// [`DecodeError::Cancelled`] when the reader is gone.
    pub(crate) fn blocking_send(&self, block: PcmBlock) -> Result<(), DecodeError> {
        self.tx
            .blocking_send(Item::Block(block))
            .map_err(|_| DecodeError::Cancelled)
    }

    /// Ends the stream after a complete decode. A reader that is gone no longer cares.
    pub(crate) async fn finish(&self) {
        let _ = self.tx.send(Item::End).await;
    }

    /// [`finish`](Self::finish) from a blocking-pool thread.
    pub(crate) fn blocking_finish(&self) {
        let _ = self.tx.blocking_send(Item::End);
    }

    /// Ends the stream with the decode's failure.
    pub(crate) async fn fail(&self, error: DecodeError) {
        let _ = self.tx.send(Item::Failed(error)).await;
    }

    /// [`fail`](Self::fail) from a blocking-pool thread.
    pub(crate) fn blocking_fail(&self, error: DecodeError) {
        let _ = self.tx.blocking_send(Item::Failed(error));
    }

    /// Resolves when the reader is gone (the decode was cancelled).
    pub(crate) async fn closed(&self) {
        self.tx.closed().await;
    }
}

/// The reader's side: the blocks in order, then `None` after a complete decode or one `Err`.
#[derive(Debug)]
pub struct BlockStream {
    rx: mpsc::Receiver<Item>,
    done: bool,
}

impl BlockStream {
    /// The next block; `None` only after the decode said it finished. A decode that ended with an
    /// error, or that stopped without a word, yields one `Err` ([`DecodeError::Interrupted`] for
    /// the latter) and then `None`. Cancel safe.
    pub async fn recv(&mut self) -> Option<Result<PcmBlock, DecodeError>> {
        if self.done {
            return None;
        }
        let item = self.rx.recv().await;
        match item {
            Some(Item::Block(block)) => Some(Ok(block)),
            Some(Item::End) => {
                self.done = true;
                None
            }
            Some(Item::Failed(error)) => {
                self.done = true;
                Some(Err(error))
            }
            None => {
                self.done = true;
                Some(Err(DecodeError::Interrupted))
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn block(index: u64) -> PcmBlock {
        PcmBlock {
            index,
            samples: vec![1_i16; 4].into(),
        }
    }

    async fn drain(mut stream: BlockStream) -> (usize, Option<DecodeError>) {
        let mut blocks = 0;
        while let Some(item) = stream.recv().await {
            match item {
                Ok(_) => blocks += 1,
                Err(e) => return (blocks, Some(e)),
            }
        }
        (blocks, None)
    }

    #[tokio::test]
    async fn only_an_explicit_finish_ends_the_stream_cleanly() {
        let (tx, rx) = block_channel();
        tokio::spawn(async move {
            let _ = tx.send(block(0)).await;
            tx.finish().await;
        });
        let (blocks, error) = drain(rx).await;
        assert_eq!(blocks, 1);
        assert!(error.is_none(), "{error:?}");
    }

    #[tokio::test]
    async fn a_dropped_sender_is_an_interrupted_decode_and_a_failure_is_passed_on() {
        let (tx, rx) = block_channel();
        tokio::spawn(async move {
            let _ = tx.send(block(0)).await;
        });
        let (blocks, error) = drain(rx).await;
        assert_eq!(blocks, 1);
        assert!(matches!(error, Some(DecodeError::Interrupted)), "{error:?}");

        let (tx, rx) = block_channel();
        tokio::spawn(async move { tx.fail(DecodeError::Corrupt).await });
        assert!(matches!(drain(rx).await, (0, Some(DecodeError::Corrupt))));
    }
}
