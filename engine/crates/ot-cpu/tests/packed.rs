//! Packed weights (`ot_cpu::PackedWeight`) against the unpacked product they replace: the same
//! bits on the kernel this repository measured (`x86_64-f32-fma`), and on every kernel a row's
//! result independent of the rows beside it and of the pool's size, which the CPU Whisper
//! backend's "solo equals batched" guarantee rests on.

use ot_cpu::{Compute, CpuError, PackedWeight};

mod common;
use common::values;

/// The kernel whose identity with `matrixmultiply`'s sgemm was measured (`src/packed.rs`).
const MEASURED_KERNEL: &str = "x86_64-f32-fma";

/// Whisper's decode shapes, scaled down where a full one would be slow in a unit test:
/// `(inputs, outputs)` of tiny's projections, turbo's attention and MLP, and an output count
/// that leaves a partial panel (the logits' 51866 is not a multiple of the kernel's width).
const SHAPES: [(usize, usize); 5] = [
    (384, 1152),
    (1280, 1280),
    (1280, 5120),
    (5120, 1280),
    (640, 5003),
];

/// Rows of a decode step: one, a beam, several beams, a full lane.
const ROWS: [usize; 6] = [1, 2, 5, 7, 13, 40];

struct Case {
    inputs: usize,
    outputs: usize,
    x: Vec<f32>,
    w: Vec<f32>,
    b: Vec<f32>,
}

fn cases() -> impl Iterator<Item = Case> {
    let rows = ROWS[ROWS.len() - 1];
    SHAPES
        .into_iter()
        .enumerate()
        .map(move |(i, (inputs, outputs))| {
            let seed = 10 * i as u64;
            Case {
                inputs,
                outputs,
                x: values(rows * inputs, seed),
                w: values(outputs * inputs, seed + 1),
                b: values(outputs, seed + 2),
            }
        })
}

fn bits(v: &[f32]) -> Vec<u32> {
    v.iter().map(|x| x.to_bits()).collect()
}

/// Elements of `packed` and `unpacked` whose bits differ.
fn differing(packed: &[f32], unpacked: &[f32]) -> usize {
    assert_eq!(packed.len(), unpacked.len());
    bits(packed)
        .iter()
        .zip(bits(unpacked))
        .filter(|(a, b)| **a != *b)
        .count()
}

/// Every case, row count, bias and pool size: `(packed, unpacked, kernel, label)`.
fn compare_all(
    threads: &[usize],
    mut check: impl FnMut(&[f32], &[f32], &str, &str),
) -> Result<(), CpuError> {
    for case in cases() {
        for &t in threads {
            let compute = Compute::new(t)?;
            let packed = compute.pack(&case.w, case.inputs)?;
            for rows in ROWS {
                let x = &case.x[..rows * case.inputs];
                for bias in [None, Some(&case.b[..])] {
                    let label = format!(
                        "{}->{} rows {rows} bias {} threads {t}",
                        case.inputs,
                        case.outputs,
                        bias.is_some(),
                    );
                    check(
                        &compute.linear_packed(x, &packed, bias)?,
                        &compute.linear(x, case.inputs, &case.w, bias)?,
                        &compute.gemm_kernel(),
                        &label,
                    );
                }
            }
        }
    }
    Ok(())
}

#[test]
fn a_packed_product_equals_the_unpacked_one() -> Result<(), CpuError> {
    compare_all(&[1, 3, 8], |packed, unpacked, kernel, label| {
        if kernel == MEASURED_KERNEL {
            assert_eq!(differing(packed, unpacked), 0, "{label}: bits differ");
        } else {
            // Another kernel (AVX-512, NEON) may round differently; its identity is checked by
            // the ignored test below on a host that has it. Here: f32 rounding over the depth.
            for (p, u) in packed.iter().zip(unpacked) {
                assert!(
                    (p - u).abs() <= 1e-4 * (1.0 + u.abs()),
                    "{label} on {kernel}: {p} vs {u}"
                );
            }
        }
    })
}

/// Run on a host whose GEMM kernel is not `x86_64-f32-fma` (an aarch64 host, or an x86-64 host
/// with AVX-512) to record whether its kernel gives the unpacked product's bits:
/// `cargo test -p ot-cpu --test packed -- --ignored --nocapture`.
#[test]
#[ignore = "run on an aarch64 or AVX-512 host: identity of that host's kernel with matrixmultiply"]
fn on_this_host_a_packed_product_equals_the_unpacked_one_bit_for_bit() -> Result<(), CpuError> {
    eprintln!("kernel: {}", Compute::new(1)?.gemm_kernel());
    compare_all(&[1, 4], |packed, unpacked, kernel, label| {
        assert_eq!(
            differing(packed, unpacked),
            0,
            "{label} on {kernel}: bits differ"
        );
    })
}

#[test]
fn a_packed_row_is_the_same_bits_solo_batched_and_on_any_pool() -> Result<(), CpuError> {
    for case in cases() {
        let one = Compute::new(1)?;
        let packed_one = one.pack(&case.w, case.inputs)?;
        let rows = ROWS[ROWS.len() - 1];
        let alone: Vec<Vec<f32>> = case
            .x
            .chunks_exact(case.inputs)
            .map(|row| one.linear_packed(row, &packed_one, Some(&case.b)))
            .collect::<Result<_, _>>()?;
        for threads in [2, 3, 8] {
            let pool = Compute::new(threads)?;
            let packed = pool.pack(&case.w, case.inputs)?;
            for n in [rows, 7, 2] {
                let y = pool.linear_packed(&case.x[..n * case.inputs], &packed, Some(&case.b))?;
                for (r, got) in y.chunks_exact(case.outputs).enumerate() {
                    assert_eq!(
                        differing(got, &alone[r]),
                        0,
                        "{}->{} row {r} of {n} at {threads} threads: bits differ",
                        case.inputs,
                        case.outputs
                    );
                }
            }
        }
    }
    Ok(())
}

#[test]
fn a_mismatched_packed_product_is_an_error_not_a_panic() -> Result<(), CpuError> {
    let compute = Compute::new(2)?;
    assert!(matches!(
        compute.pack(&[0.0; 10], 3),
        Err(CpuError::Shape(_))
    ));
    assert!(matches!(compute.pack(&[], 3), Err(CpuError::Shape(_))));
    let w: PackedWeight = compute.pack(&values(12, 1), 4)?;
    assert_eq!((w.inputs(), w.outputs()), (4, 3));
    assert!(matches!(
        compute.linear_packed(&[0.0; 6], &w, None),
        Err(CpuError::Shape(_))
    ));
    assert!(matches!(
        compute.linear_packed(&[0.0; 8], &w, Some(&[0.0; 2])),
        Err(CpuError::Shape(_))
    ));
    assert!(compute.linear_packed(&[], &w, None)?.is_empty());
    Ok(())
}
