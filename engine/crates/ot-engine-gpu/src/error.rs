//! The error type of the GPU host layer.

/// What went wrong talking to the card, its driver or NVML.
#[derive(Debug, thiserror::Error)]
#[non_exhaustive]
pub enum GpuError {
    /// The configured device is the card the configuration refuses.
    #[error("device ordinal {ordinal} is {card}, which gpu config refuses ({rule})")]
    RefusedHostCard {
        /// The CUDA ordinal inside this process.
        ordinal: u32,
        /// The card it is: its identity, or what the visibility variables name.
        card: String,
        /// The refusal rule it matched.
        rule: String,
    },
    /// The configured device is a different card from the one the deployment expects.
    #[error("device ordinal {ordinal} is {actual}, not {expected}{hint}")]
    CardMismatch {
        /// The CUDA ordinal inside this process.
        ordinal: u32,
        /// The card the configuration or the environment names.
        expected: String,
        /// The card the driver reports at the ordinal.
        actual: String,
        /// What to change, or empty.
        hint: String,
    },
    /// The host card behind the ordinal cannot be proven without probing a device.
    #[error("cannot prove which host card device ordinal {ordinal} is: {reason}")]
    UnverifiableDevice {
        /// The CUDA ordinal inside this process.
        ordinal: u32,
        /// Why the mapping is unknown.
        reason: String,
    },
    /// No device is visible at the configured ordinal.
    #[error("no device is visible at ordinal {ordinal} ({visible} visible)")]
    NoDevice {
        /// The CUDA ordinal inside this process.
        ordinal: u32,
        /// How many devices are visible.
        visible: u32,
    },
    /// Several NVML devices are visible and none has the CUDA device's UUID.
    #[error(
        "{visible} NVML devices are visible and none has UUID {uuid}; refusing to guess a card"
    )]
    AmbiguousCard {
        /// The UUID of the CUDA device.
        uuid: String,
        /// How many NVML devices are visible.
        visible: u32,
    },
    /// An NVML call failed.
    #[error("NVML {call}: {message}")]
    Nvml {
        /// The call that failed.
        call: &'static str,
        /// The library's message.
        message: String,
    },
    /// A CUDA driver call failed.
    #[error("CUDA driver {call}: {message}")]
    Driver {
        /// The call that failed.
        call: &'static str,
        /// The driver's message.
        message: String,
    },
    /// A copy does not fit the buffer it reads or writes.
    #[error("copy of {len} bytes at offset {offset} does not fit {capacity} bytes")]
    CopyOutOfBounds {
        /// Bytes to copy.
        len: usize,
        /// Start of the copy in the buffer.
        offset: usize,
        /// Size of the buffer.
        capacity: usize,
    },
    /// The host tried to read write-combined (upload) staging memory.
    #[error("upload staging is write-combined and cannot be read by the host")]
    WriteCombinedRead,
    /// A pool was configured with no blocks or zero-byte blocks.
    #[error("a pinned pool needs at least one block of at least one byte")]
    EmptyPool,
    /// The pool was closed while a caller waited.
    #[error("the pinned pool is closed")]
    PoolClosed,
    /// A matrix does not hold `rows × cols` values.
    #[error("{what} holds {len} values, expected {rows} × {cols}")]
    Shape {
        /// Which argument.
        what: &'static str,
        /// Values given.
        len: usize,
        /// Rows.
        rows: usize,
        /// Columns.
        cols: usize,
    },
    /// A size is outside what a buffer was sized for or a kernel supports.
    #[error("{what} is {value}, outside the supported 1..={limit}")]
    Limit {
        /// Which size.
        what: &'static str,
        /// The requested value.
        value: usize,
        /// The largest accepted value.
        limit: usize,
    },
    /// cudakit refused: the runtime did not open, an area is not built into this binary, or a
    /// module or kernel did not load.
    #[error("cudakit {call}: {message}")]
    Cudakit {
        /// The call that failed.
        call: &'static str,
        /// cudakit's message.
        message: String,
    },
}
