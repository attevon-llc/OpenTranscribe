//! The CPU compute layer against a plain `f64` triple loop, and the property the backends'
//! "solo equals batched" guarantee rests on: a row's result does not depend on which rows share
//! its product or on how the pool splits them.

use ot_cpu::gemm::{Beta, Mat, MatMut, gemm_nn, gemm_nt};
use ot_cpu::{Compute, CpuError, INLINE_MACS};
use proptest::prelude::*;

mod common;
use common::values;

fn naive(x: &[f32], inputs: usize, w: &[f32], bias: Option<&[f32]>) -> Vec<f64> {
    let outputs = w.len() / inputs;
    let mut y = Vec::new();
    for row in x.chunks_exact(inputs) {
        for (o, wr) in w.chunks_exact(inputs).enumerate() {
            let dot: f64 = row
                .iter()
                .zip(wr)
                .map(|(a, b)| f64::from(*a) * f64::from(*b))
                .sum();
            y.push(dot + bias.map_or(0.0, |b| f64::from(b[o])));
        }
    }
    assert_eq!(y.len(), x.len() / inputs * outputs);
    y
}

fn assert_close(got: &[f32], want: &[f64], inputs: usize) {
    assert_eq!(got.len(), want.len());
    // f32 accumulation over `inputs` terms of magnitude <= 1.
    let tolerance = 1e-6 * (inputs as f64).sqrt() + 1e-6;
    for (i, (g, w)) in got.iter().zip(want).enumerate() {
        assert!(
            (f64::from(*g) - w).abs() <= tolerance * (1.0 + w.abs()),
            "element {i}: {g} vs {w}"
        );
    }
}

#[test]
fn linear_matches_the_f64_triple_loop_with_and_without_a_bias() -> Result<(), CpuError> {
    let compute = Compute::new(3)?;
    let (rows, inputs, outputs) = (41, 70, 53);
    let (x, w, b) = (
        values(rows * inputs, 1),
        values(outputs * inputs, 2),
        values(outputs, 3),
    );
    assert_close(
        &compute.linear(&x, inputs, &w, Some(&b))?,
        &naive(&x, inputs, &w, Some(&b)),
        inputs,
    );
    assert_close(
        &compute.linear(&x, inputs, &w, None)?,
        &naive(&x, inputs, &w, None),
        inputs,
    );
    Ok(())
}

#[test]
fn a_row_is_the_same_bits_solo_batched_and_on_any_pool() -> Result<(), CpuError> {
    // Large enough to take the split path (rows x outputs x inputs well over INLINE_MACS).
    let (rows, inputs, outputs) = (200, 256, 300);
    assert!(rows * inputs * outputs > 8 * INLINE_MACS);
    let (x, w, b) = (
        values(rows * inputs, 4),
        values(outputs * inputs, 5),
        values(outputs, 6),
    );
    let one = Compute::new(1)?;
    let reference = one.linear(&x, inputs, &w, Some(&b))?;
    for threads in [2, 3, 8] {
        let pool = Compute::new(threads)?;
        assert_eq!(
            pool.linear(&x, inputs, &w, Some(&b))?,
            reference,
            "{threads} threads change the result"
        );
    }
    for r in [0, 1, 7, 8, 9, 100, 199] {
        let solo = one.linear(&x[r * inputs..(r + 1) * inputs], inputs, &w, Some(&b))?;
        assert_eq!(
            solo,
            reference[r * outputs..(r + 1) * outputs],
            "row {r} alone"
        );
    }
    // Rows 3..170 as their own batch: other neighbours, other tile alignment.
    let part = Compute::new(4)?.linear(&x[3 * inputs..170 * inputs], inputs, &w, Some(&b))?;
    assert_eq!(part, reference[3 * outputs..170 * outputs]);
    Ok(())
}

#[test]
fn strided_products_read_a_head_out_of_a_fused_projection() {
    // qkv: [seq][3d], head h of Q, K, V at column h * hd (+ d, + 2d): the attention layout.
    let (seq, d, hd, h) = (9, 12, 4, 1);
    let qkv = values(seq * 3 * d, 7);
    let q = Mat::new(&qkv[h * hd..], seq, hd, 3 * d);
    let k = Mat::new(&qkv[d + h * hd..], seq, hd, 3 * d);
    let mut scores = vec![f32::NAN; seq * seq];
    gemm_nt(q, k, MatMut::dense(&mut scores, seq, seq), Beta::Overwrite).unwrap();
    for i in 0..seq {
        for j in 0..seq {
            let want: f64 = (0..hd)
                .map(|c| {
                    f64::from(qkv[i * 3 * d + h * hd + c])
                        * f64::from(qkv[j * 3 * d + d + h * hd + c])
                })
                .sum();
            assert!(
                (f64::from(scores[i * seq + j]) - want).abs() < 1e-5,
                "({i}, {j})"
            );
        }
    }
    let v = Mat::new(&qkv[2 * d + h * hd..], seq, hd, 3 * d);
    let mut out = vec![f32::NAN; seq * hd];
    gemm_nn(
        Mat::dense(&scores, seq, seq),
        v,
        MatMut::dense(&mut out, seq, hd),
        Beta::Overwrite,
    )
    .unwrap();
    for i in 0..seq {
        for c in 0..hd {
            let want: f64 = (0..seq)
                .map(|j| {
                    f64::from(scores[i * seq + j]) * f64::from(qkv[j * 3 * d + 2 * d + h * hd + c])
                })
                .sum();
            assert!(
                (f64::from(out[i * hd + c]) - want).abs() < 1e-4,
                "({i}, {c})"
            );
        }
    }
}

#[test]
fn accumulate_adds_to_c_and_overwrite_ignores_it() {
    let (a, b) = (vec![1.0f32, 2.0], vec![3.0f32, 4.0]);
    let mut c = vec![10.0f32];
    gemm_nt(
        Mat::dense(&a, 1, 2),
        Mat::dense(&b, 1, 2),
        MatMut::dense(&mut c, 1, 1),
        Beta::Accumulate,
    )
    .unwrap();
    assert_eq!(c, vec![21.0]);
    let mut nan = vec![f32::NAN];
    gemm_nt(
        Mat::dense(&a, 1, 2),
        Mat::dense(&b, 1, 2),
        MatMut::dense(&mut nan, 1, 1),
        Beta::Overwrite,
    )
    .unwrap();
    assert_eq!(nan, vec![11.0]);
}

#[test]
fn a_mismatched_shape_is_an_error_not_a_panic() -> Result<(), CpuError> {
    let compute = Compute::new(2)?;
    assert!(matches!(
        compute.linear(&[1.0; 6], 4, &[1.0; 8], None),
        Err(CpuError::Shape(_))
    ));
    assert!(matches!(
        compute.linear(&[1.0; 8], 4, &[1.0; 8], Some(&[0.0; 3])),
        Err(CpuError::Shape(_))
    ));
    assert!(matches!(
        compute.linear(&[1.0; 8], 0, &[1.0; 8], None),
        Err(CpuError::Shape(_))
    ));
    let short = [1.0f32; 5];
    let mut c = [0.0f32; 4];
    let err = gemm_nt(
        Mat::new(&short, 2, 3, 3),
        Mat::dense(&short, 2, 3),
        MatMut::dense(&mut c, 2, 2),
        Beta::Overwrite,
    );
    assert!(matches!(err, Err(CpuError::Shape(_))));
    Ok(())
}

#[test]
fn collect_keeps_index_order_and_stops_on_an_error() -> Result<(), CpuError> {
    let compute = Compute::new(4)?;
    assert_eq!(
        compute.collect(100, |i| Ok(i * 2))?,
        (0..100).map(|i| i * 2).collect::<Vec<_>>()
    );
    let failed = compute.collect(100, |i| {
        if i == 57 {
            Err(CpuError::Shape("57".into()))
        } else {
            Ok(i)
        }
    });
    assert!(matches!(failed, Err(CpuError::Shape(m)) if m == "57"));
    Ok(())
}

#[test]
fn row_helpers_apply_the_function_to_every_row_once() -> Result<(), CpuError> {
    let compute = Compute::new(4)?;
    let x = values(300 * 64, 8);
    let doubled = compute.map_rows(&x, 64, |i, o| {
        o.iter_mut().zip(i).for_each(|(o, i)| *o = i * 2.0);
        Ok(())
    })?;
    assert_eq!(doubled, x.iter().map(|v| v * 2.0).collect::<Vec<_>>());
    let mut y = x.clone();
    compute.map_in_place(&mut y, |v| v + 1.0);
    assert_eq!(y, x.iter().map(|v| v + 1.0).collect::<Vec<_>>());
    Ok(())
}

proptest! {
    #[test]
    fn any_shape_matches_the_triple_loop_and_its_rows_stand_alone(
        rows in 1usize..40, inputs in 1usize..80, outputs in 1usize..40, seed in 0u64..1000,
    ) {
        let compute = Compute::new(3).unwrap();
        let (x, w) = (values(rows * inputs, seed), values(outputs * inputs, seed + 1));
        let y = compute.linear(&x, inputs, &w, None).unwrap();
        assert_close(&y, &naive(&x, inputs, &w, None), inputs);
        let r = rows / 2;
        let solo = compute.linear(&x[r * inputs..(r + 1) * inputs], inputs, &w, None).unwrap();
        prop_assert_eq!(&solo[..], &y[r * outputs..(r + 1) * outputs]);
    }
}

#[test]
fn a_decoder_step_split_by_columns_is_the_same_bits_as_on_one_thread() -> Result<(), CpuError> {
    // A few rows against a wide weight (a decoder step's logits): too few rows to split by rows,
    // so the pool splits the outputs. Every row, at every row count and pool size, must be the
    // bits one thread gives it alone, with and without a bias.
    let (inputs, outputs, max_rows) = (96, 2051, 9);
    // One row runs inline, nine are split by columns: both paths are compared.
    assert!(inputs * outputs < INLINE_MACS && max_rows * inputs * outputs > INLINE_MACS);
    let (x, w, b) = (
        values(max_rows * inputs, 9),
        values(outputs * inputs, 10),
        values(outputs, 11),
    );
    let one = Compute::new(1)?;
    for bias in [None, Some(&b[..])] {
        let alone: Vec<Vec<f32>> = x
            .chunks_exact(inputs)
            .map(|row| one.linear(row, inputs, &w, bias))
            .collect::<Result<_, _>>()?;
        for threads in [2, 3, 8] {
            let pool = Compute::new(threads)?;
            for rows in 1..=max_rows {
                let y = pool.linear(&x[..rows * inputs], inputs, &w, bias)?;
                for (r, got) in y.chunks_exact(outputs).enumerate() {
                    assert_eq!(got, &alone[r][..], "row {r} of {rows} at {threads} threads");
                }
            }
        }
    }
    Ok(())
}

#[test]
fn produced_items_are_made_on_the_pool_and_used_in_order_on_the_caller() -> Result<(), CpuError> {
    let caller = std::thread::current().id();
    for threads in [1, 2, 5] {
        let compute = Compute::new(threads)?;
        let mut seen = Vec::new();
        compute.produce_in_order(
            40,
            |i| {
                // Later items finish first, so the order is the consumer's doing.
                std::thread::sleep(std::time::Duration::from_micros(((40 - i) * 50) as u64));
                (i, std::thread::current().name().map(str::to_owned))
            },
            |(i, worker)| {
                assert_eq!(
                    std::thread::current().id(),
                    caller,
                    "item {i} consumed elsewhere"
                );
                let worker = worker.unwrap_or_default();
                assert!(worker.starts_with("ot-cpu-"), "item {i} made on {worker:?}");
                seen.push(i);
                Ok::<_, CpuError>(())
            },
        )?;
        assert_eq!(seen, (0..40).collect::<Vec<_>>(), "{threads} threads");
    }
    Ok(())
}

#[test]
fn producing_in_order_stops_consuming_at_the_first_error() -> Result<(), CpuError> {
    let compute = Compute::new(3)?;
    let mut consumed = Vec::new();
    let result = compute.produce_in_order(
        20,
        |i| i,
        |i| {
            if i == 7 {
                return Err(CpuError::Shape(format!("item {i}")));
            }
            consumed.push(i);
            Ok(())
        },
    );
    assert!(matches!(result, Err(CpuError::Shape(m)) if m == "item 7"));
    assert_eq!(consumed, (0..7).collect::<Vec<_>>());
    Ok(())
}

#[test]
fn run_executes_on_a_pool_thread_and_returns_its_result() -> Result<(), CpuError> {
    let caller = std::thread::current().id();
    let driver = Compute::new(1)?;
    let encoder = Compute::new(2)?;
    let (on, sum) = driver.run(|| {
        // A recurrence fed by another pool, the shape Silero's scan takes.
        let mut sum = 0;
        encoder.produce_in_order(
            8,
            |i| i,
            |i| {
                sum += i;
                Ok::<_, CpuError>(())
            },
        )?;
        Ok::<_, CpuError>((std::thread::current(), sum))
    })?;
    assert_ne!(on.id(), caller, "ran on the calling thread");
    assert!(
        on.name().unwrap_or_default().starts_with("ot-cpu-"),
        "{on:?}"
    );
    assert_eq!(sum, 28);
    Ok(())
}
