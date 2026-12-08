//! Runs workload A (heavy batches) and B (a timed chain every period) over a [`Rig`].

use std::sync::Mutex;
use std::sync::atomic::{AtomicBool, AtomicU64, Ordering};
use std::time::{Duration, Instant};

use spike_common::{Result, SpikeError};

/// The two workloads on some device.
pub trait Rig: Sync {
    /// Launch one batch of heavy kernels and wait for it. Returns the kernels run.
    ///
    /// # Errors
    ///
    /// On any device failure.
    fn heavy_batch(&self) -> Result<u32>;

    /// Launch the B chain of small kernels and read one value back on the host.
    ///
    /// # Errors
    ///
    /// On any device failure.
    fn chain(&self) -> Result<()>;
}

/// What one cell runs.
#[derive(Debug, Clone, Copy)]
pub struct RunCfg {
    /// Chains timed.
    pub chains: usize,
    /// Time between chain starts.
    pub period: Duration,
    /// Whether A runs.
    pub heavy: bool,
    /// Whether A (per batch) and B (per chain) take one host mutex.
    pub gate: bool,
}

/// What one cell measured.
#[derive(Debug)]
pub struct Outcome {
    /// Each chain's time in ms, including any wait for the gate.
    pub chain_ms: Vec<f64>,
    /// Heavy kernels completed while B ran.
    pub heavy_kernels: u64,
    /// Seconds B ran for.
    pub elapsed_s: f64,
}

/// Run one cell: B on this thread's schedule, A on a scoped thread until B finishes.
///
/// # Errors
///
/// The first device error from either workload.
pub fn run(rig: &dyn Rig, cfg: RunCfg) -> Result<Outcome> {
    let gate = Mutex::new(());
    let stop = AtomicBool::new(false);
    let kernels = AtomicU64::new(0);
    let started = Instant::now();
    let measured = std::thread::scope(|scope| {
        let heavy = cfg.heavy.then(|| {
            scope.spawn(|| -> Result<()> {
                while !stop.load(Ordering::Acquire) {
                    let n = {
                        let _turn = cfg.gate.then(|| gate.lock());
                        rig.heavy_batch()?
                    };
                    kernels.fetch_add(u64::from(n), Ordering::Relaxed);
                    // std's mutex is not fair: let a waiting chain take the turn.
                    std::thread::yield_now();
                }
                Ok(())
            })
        });
        let chains = time_chains(rig, cfg, &gate);
        stop.store(true, Ordering::Release);
        let heavy_result = heavy.map(|h| {
            h.join()
                .map_err(|_| SpikeError::Invalid("heavy thread panicked".into()))
                .and_then(|r| r)
        });
        heavy_result.transpose()?;
        chains
    })?;
    Ok(Outcome {
        chain_ms: measured,
        heavy_kernels: kernels.load(Ordering::Relaxed),
        elapsed_s: started.elapsed().as_secs_f64(),
    })
}

fn time_chains(rig: &dyn Rig, cfg: RunCfg, gate: &Mutex<()>) -> Result<Vec<f64>> {
    let mut out = Vec::with_capacity(cfg.chains);
    let start = Instant::now();
    for i in 0..cfg.chains {
        let due = start + cfg.period.mul_f64(i as f64);
        if let Some(wait) = due.checked_duration_since(Instant::now()) {
            std::thread::sleep(wait);
        }
        let t = Instant::now();
        {
            let _turn = cfg.gate.then(|| gate.lock());
            rig.chain()?;
        }
        out.push(t.elapsed().as_secs_f64() * 1e3);
    }
    Ok(out)
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::atomic::AtomicU32;

    /// Records whether a chain ever overlapped a heavy batch.
    struct Probe {
        in_heavy: AtomicBool,
        overlaps: AtomicU32,
    }
    impl Rig for Probe {
        fn heavy_batch(&self) -> Result<u32> {
            self.in_heavy.store(true, Ordering::SeqCst);
            std::thread::sleep(Duration::from_millis(3));
            self.in_heavy.store(false, Ordering::SeqCst);
            Ok(4)
        }
        fn chain(&self) -> Result<()> {
            if self.in_heavy.load(Ordering::SeqCst) {
                self.overlaps.fetch_add(1, Ordering::SeqCst);
            }
            std::thread::sleep(Duration::from_millis(1));
            Ok(())
        }
    }

    fn cfg(heavy: bool, gate: bool) -> RunCfg {
        RunCfg {
            chains: 30,
            period: Duration::from_millis(5),
            heavy,
            gate,
        }
    }

    fn probe() -> Probe {
        Probe {
            in_heavy: AtomicBool::new(false),
            overlaps: AtomicU32::new(0),
        }
    }

    #[test]
    fn gate_never_overlaps_a_chain_with_a_batch() {
        let rig = probe();
        let out = run(&rig, cfg(true, true)).expect("run");
        assert_eq!(out.chain_ms.len(), 30);
        assert_eq!(rig.overlaps.load(Ordering::SeqCst), 0);
        assert!(out.heavy_kernels > 0);
    }

    #[test]
    fn without_the_gate_chains_overlap_batches() {
        let rig = probe();
        run(&rig, cfg(true, false)).expect("run");
        assert!(rig.overlaps.load(Ordering::SeqCst) > 0);
    }

    #[test]
    fn alone_runs_no_heavy_kernels() {
        let rig = probe();
        let out = run(&rig, cfg(false, false)).expect("run");
        assert_eq!(out.heavy_kernels, 0);
        assert_eq!(rig.overlaps.load(Ordering::SeqCst), 0);
    }
}
