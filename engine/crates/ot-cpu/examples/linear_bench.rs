//! Times one Whisper decoder step's products on the CPU, unpacked (`Compute::linear`,
//! matrixmultiply) against packed (`Compute::linear_packed`, rten-gemm), and checks that both give
//! the same bits on this host's kernel.
//!
//! ```text
//! cargo run --release -p ot-cpu --example linear_bench -- [threads ...]
//! ```
//!
//! The shapes are large-v3-turbo's (`d_model` 1280, FFN 5120, 4 decoder layers, 51866 tokens):
//! per layer the fused QKV, the self-attention output, the cross-attention query and output and
//! the two MLP products, then the logits. Rows are the decode lane's: 1 (greedy), 5 (one beam),
//! 40 (eight beams). Timings on a shared host are indicative only.

use std::error::Error;
use std::time::Instant;

use ot_cpu::{Compute, PackedWeight};

#[path = "../tests/common/mod.rs"]
mod common;
use common::values;

const D: usize = 1280;
const FFN: usize = 5120;
const LAYERS: usize = 4;
const VOCAB: usize = 51866;

/// `(inputs, outputs)` of one layer's products.
const LAYER: [(usize, usize); 6] = [(D, 3 * D), (D, D), (D, D), (D, D), (D, FFN), (FFN, D)];

struct Product {
    inputs: usize,
    w: Vec<f32>,
    b: Option<Vec<f32>>,
    packed: PackedWeight,
}

fn products(compute: &Compute) -> Result<Vec<Product>, Box<dyn Error>> {
    let mut shapes: Vec<(usize, usize, bool)> = (0..LAYERS)
        .flat_map(|_| LAYER.map(|(i, o)| (i, o, true)))
        .collect();
    shapes.push((D, VOCAB, false));
    shapes
        .into_iter()
        .enumerate()
        .map(|(n, (inputs, outputs, bias))| {
            let w = values(inputs * outputs, n as u64);
            let packed = compute.pack(&w, inputs)?;
            Ok(Product {
                inputs,
                w,
                b: bias.then(|| values(outputs, 1000 + n as u64)),
                packed,
            })
        })
        .collect()
}

/// Median milliseconds of one step's products over `reps` runs.
fn time(
    reps: usize,
    mut step: impl FnMut() -> Result<(), Box<dyn Error>>,
) -> Result<f64, Box<dyn Error>> {
    step()?;
    let mut ms = Vec::with_capacity(reps);
    for _ in 0..reps {
        let t = Instant::now();
        step()?;
        ms.push(t.elapsed().as_secs_f64() * 1e3);
    }
    ms.sort_by(f64::total_cmp);
    Ok(ms[reps / 2])
}

fn main() -> Result<(), Box<dyn Error>> {
    let threads: Vec<usize> = std::env::args()
        .skip(1)
        .map(|a| a.parse())
        .collect::<Result<_, _>>()?;
    let threads = if threads.is_empty() {
        vec![1, 4]
    } else {
        threads
    };
    println!("threads rows | unpacked ms  packed ms  speedup | differing bits");
    for t in threads {
        let compute = Compute::new(t)?;
        let ps = products(&compute)?;
        for rows in [1usize, 5, 40] {
            let xs: Vec<Vec<f32>> = ps.iter().map(|p| values(rows * p.inputs, 7)).collect();
            let mut differ = 0usize;
            for (p, x) in ps.iter().zip(&xs) {
                let (a, b) = (
                    compute.linear(x, p.inputs, &p.w, p.b.as_deref())?,
                    compute.linear_packed(x, &p.packed, p.b.as_deref())?,
                );
                differ += a
                    .iter()
                    .zip(&b)
                    .filter(|(a, b)| a.to_bits() != b.to_bits())
                    .count();
            }
            let reps = 9;
            let unpacked = time(reps, || {
                for (p, x) in ps.iter().zip(&xs) {
                    std::hint::black_box(compute.linear(x, p.inputs, &p.w, p.b.as_deref())?);
                }
                Ok(())
            })?;
            let packed = time(reps, || {
                for (p, x) in ps.iter().zip(&xs) {
                    std::hint::black_box(compute.linear_packed(x, &p.packed, p.b.as_deref())?);
                }
                Ok(())
            })?;
            println!(
                "{t:>7} {rows:>4} | {unpacked:>11.2} {packed:>10.2} {:>8.2}x | {differ} ({})",
                unpacked / packed,
                compute.gemm_kernel()
            );
        }
    }
    Ok(())
}
