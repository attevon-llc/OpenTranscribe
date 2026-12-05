//! The decode lane (plan sections 2.2 WN-3/WN-4, 5.6, 5.7).
//!
//! - [`state`]: the device state every step and search kernel reads and writes (LN-C1). LN-C2
//!   adds admission, checks and the graphs per span beside it, extending this layout rather
//!   than replacing it.

pub mod state;

pub use state::{LaneLayout, LaneShape};
