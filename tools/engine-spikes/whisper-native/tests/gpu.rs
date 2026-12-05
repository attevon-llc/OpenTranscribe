//! Kernel correctness on the GPU, for the coordinator's M0-N leg (never run in a lane)
//!
//! ```text
//! CUDA_DEVICE_ORDER=PCI_BUS_ID CUDA_VISIBLE_DEVICES=1 OT_WHISPER_KERNELS=<build-ptx.sh out dir> \
//!   cargo test --release --features cuda --test gpu -- --ignored --test-threads=1
//! ```
//!
//! Each kernel is checked against a CPU computation of what it must produce, on synthetic
//! data, so a failure names the kernel rather than a bad transcript.

use std::path::PathBuf;
use std::sync::{Mutex, MutexGuard, OnceLock};

use half::f16;
use ot_whisper::gpu::Device;
use ot_whisper::gpu::frontend::Frontend;
use ot_whisper::gpu::kernels::{Arg, Kernels, int, long};
use ot_whisper::gpu::mem::{Arena, Buf, read, write};
use ot_whisper::gpu::weights::{Linear, Norm};

const REASON: &str = "M0-N: needs GPU 1 (CUDA_DEVICE_ORDER=PCI_BUS_ID CUDA_VISIBLE_DEVICES=1) and OT_WHISPER_KERNELS";

type R<T = ()> = Result<T, Box<dyn std::error::Error>>;

fn device() -> R<MutexGuard<'static, Device>> {
    static DEV: OnceLock<Result<Mutex<Device>, String>> = OnceLock::new();
    let dev = DEV
        .get_or_init(|| {
            let dir = std::env::var_os("OT_WHISPER_KERNELS").ok_or(REASON)?;
            let kernels =
                Kernels::open(&PathBuf::from(dir)).map_err(|e| format!("kernels: {e}"))?;
            Ok(Mutex::new(Device::new(kernels, false)))
        })
        .as_ref()
        .map_err(Clone::clone)?;
    Ok(dev.lock().map_err(|e| e.to_string())?)
}

/// A deterministic value in [-1, 1)
fn val(i: usize, salt: usize) -> f32 {
    let x = (i.wrapping_mul(2_654_435_761) ^ salt.wrapping_mul(40_503)) % 20_011;
    x as f32 / 10_005.5 - 1.0
}

fn halves(n: usize, salt: usize, scale: f32) -> Vec<u16> {
    (0..n)
        .map(|i| f16::from_f32(val(i, salt) * scale).to_bits())
        .collect()
}

fn f(h: u16) -> f32 {
    f16::from_bits(h).to_f32()
}

fn arena(dev: &Device, bytes: usize) -> R<Arena> {
    Ok(Arena::new(dev.k.stream(), bytes)?)
}

fn up(dev: &Device, a: &mut Arena, host: &[u16]) -> R<Buf<u16>> {
    Ok(a.upload(dev.k.stream(), host)?)
}

fn down(dev: &Device, b: Buf<u16>) -> R<Vec<f32>> {
    Ok(read(dev.k.stream(), b)?.into_iter().map(f).collect())
}

fn worst(a: &[f32], b: &[f32]) -> f32 {
    a.iter()
        .zip(b)
        .map(|(x, y)| (x - y).abs())
        .fold(0.0, f32::max)
}

#[test]
#[ignore = "M0-N: needs GPU 1 (CUDA_DEVICE_ORDER=PCI_BUS_ID CUDA_VISIBLE_DEVICES=1) and OT_WHISPER_KERNELS"]
fn layernorm_matches_cpu() -> R {
    let dev = device()?;
    let (rows, d) = (7, 1280);
    let mut a = arena(&dev, 1 << 22)?;
    let x = halves(rows * d, 1, 3.0);
    let (w, b) = (halves(d, 2, 1.0), halves(d, 3, 0.5));
    let (xb, wb, bb, yb) = (
        up(&dev, &mut a, &x)?,
        up(&dev, &mut a, &w)?,
        up(&dev, &mut a, &b)?,
        a.take::<u16>(rows * d).expect("take"),
    );
    dev.layernorm(xb, &Norm { w: wb, b: bb }, yb, rows, d)
        .expect("launch");
    let got = down(&dev, yb)?;
    let mut want = vec![0f32; rows * d];
    for r in 0..rows {
        let row: Vec<f32> = x[r * d..(r + 1) * d].iter().map(|&h| f(h)).collect();
        let mean = row.iter().sum::<f32>() / d as f32;
        let var = row.iter().map(|v| (v - mean).powi(2)).sum::<f32>() / d as f32;
        for c in 0..d {
            want[r * d + c] = (row[c] - mean) / (var + 1e-5).sqrt() * f(w[c]) + f(b[c]);
        }
    }
    assert!(
        worst(&got, &want) < 1e-2,
        "layernorm off by {}",
        worst(&got, &want)
    );
    Ok(())
}

#[test]
#[ignore = "M0-N: needs GPU 1 (CUDA_DEVICE_ORDER=PCI_BUS_ID CUDA_VISIBLE_DEVICES=1) and OT_WHISPER_KERNELS"]
fn gemv_and_cublaslt_agree_with_cpu() -> R {
    let mut dev = device()?;
    let (n, k) = (512, 1280);
    let mut a = arena(&dev, 1 << 24)?;
    let w = halves(n * k, 4, 0.05);
    let bias = halves(n, 5, 0.1);
    let (wb, bb) = (up(&dev, &mut a, &w)?, up(&dev, &mut a, &bias)?);
    let lin = Linear { w: wb, b: bb, n, k };
    for m in [1usize, 3, 8, 16] {
        let x = halves(m * k, 6 + m, 1.0);
        let xb = up(&dev, &mut a, &x)?;
        let y1 = a.take::<u16>(m * n).expect("take");
        let y2 = a.take::<u16>(m * n).expect("take");
        dev.cublas_only = false;
        dev.linear(xb, k, &lin, y1, n, m).expect("gemv");
        dev.cublas_only = true;
        dev.linear(xb, k, &lin, y2, n, m).expect("cublaslt");
        dev.cublas_only = false;
        let (g1, g2) = (down(&dev, y1)?, down(&dev, y2)?);
        let mut want = vec![0f32; m * n];
        for r in 0..m {
            for c in 0..n {
                let s: f32 = (0..k).map(|i| f(x[r * k + i]) * f(w[c * k + i])).sum();
                want[r * n + c] = s + f(bias[c]);
            }
        }
        assert!(
            worst(&g1, &want) < 2e-2,
            "m={m} gemv off by {}",
            worst(&g1, &want)
        );
        assert!(
            worst(&g2, &want) < 2e-2,
            "m={m} cuBLASLt off by {}",
            worst(&g2, &want)
        );
    }
    Ok(())
}

#[test]
#[ignore = "M0-N: needs GPU 1 (CUDA_DEVICE_ORDER=PCI_BUS_ID CUDA_VISIBLE_DEVICES=1) and OT_WHISPER_KERNELS"]
fn flash_attention_matches_cpu() -> R {
    let dev = device()?;
    let (t, heads, hd) = (1500, 2, 64);
    let d = heads * hd;
    let mut a = arena(&dev, 1 << 24)?;
    let qkv = halves(t * 3 * d, 7, 1.0);
    let qb = up(&dev, &mut a, &qkv)?;
    let ob = a.take::<u16>(t * d).expect("take");
    dev.k
        .launch(
            "enc_flash",
            (24, 2, 1),
            128,
            0,
            &[Arg::P(qb.ptr()), Arg::P(ob.ptr()), int(d).expect("d")],
        )
        .expect("launch");
    let got = down(&dev, ob)?;
    // spot-check 40 query rows per head against exact softmax attention
    for h in 0..heads {
        for q in (0..t).step_by(37) {
            let qv: Vec<f32> = (0..hd).map(|c| f(qkv[q * 3 * d + h * hd + c])).collect();
            let s: Vec<f32> = (0..t)
                .map(|j| {
                    (0..hd)
                        .map(|c| qv[c] * f(qkv[j * 3 * d + d + h * hd + c]))
                        .sum::<f32>()
                        / 8.0
                })
                .collect();
            let m = s.iter().copied().fold(f32::NEG_INFINITY, f32::max);
            let z: f32 = s.iter().map(|v| (v - m).exp()).sum();
            for c in 0..hd {
                let o: f32 = (0..t)
                    .map(|j| (s[j] - m).exp() / z * f(qkv[j * 3 * d + 2 * d + h * hd + c]))
                    .sum();
                let g = got[q * d + h * hd + c];
                assert!(
                    (g - o).abs() < 5e-3,
                    "head {h} query {q} col {c}: {g} vs {o}"
                );
            }
        }
    }
    Ok(())
}

#[test]
#[ignore = "M0-N: needs GPU 1 (CUDA_DEVICE_ORDER=PCI_BUS_ID CUDA_VISIBLE_DEVICES=1) and OT_WHISPER_KERNELS"]
fn device_log_mel_matches_the_cpu_reference() -> R {
    let dev = device()?;
    for n_mels in [80usize, 128] {
        let mut a = arena(&dev, Frontend::bytes(2, n_mels))?;
        let fe = Frontend::new(&dev, &mut a, 2, n_mels).expect("front end");
        let short: Vec<f32> = (0..16_037).map(|i| 0.3 * val(i, 9)).collect();
        let full: Vec<f32> = (0..480_000)
            .map(|i| 0.5 * (i as f32 * 0.0577).sin() * val(i, 10))
            .collect();
        fe.run(&dev, &[&short, &full]).expect("run");
        let got = down(&dev, fe.out)?;
        let per = n_mels * 3000;
        for (k, audio) in [&short, &full].into_iter().enumerate() {
            let want = ot_whisper::mel::log_mel(audio, n_mels);
            let w = worst(&got[k * per..(k + 1) * per], &want);
            // FP16 output: half an ulp at |x| <= 2 is 1e-3
            assert!(w < 2e-3, "n_mels {n_mels} window {k}: off by {w}");
        }
    }
    Ok(())
}

#[test]
#[ignore = "M0-N: needs GPU 1 (CUDA_DEVICE_ORDER=PCI_BUS_ID CUDA_VISIBLE_DEVICES=1) and OT_WHISPER_KERNELS"]
fn cross_kv_relayout_is_head_contiguous() -> R {
    let dev = device()?;
    let (layers, d, t) = (2usize, 128usize, 1500usize);
    let mut a = arena(&dev, 1 << 24)?;
    let x = halves(t * 2 * d, 11, 1.0);
    let xb = up(&dev, &mut a, &x)?;
    let kv = a.take::<u16>(2 * layers * 2 * d * t).expect("take");
    write(dev.k.stream(), kv, &vec![0u16; kv.len()]).expect("zero");
    dev.k
        .launch1(
            "xkv_relayout",
            t * 2 * d,
            &[
                Arg::P(xb.ptr()),
                Arg::P(kv.ptr()),
                long(t * 2 * d),
                int(1).expect("l"),
                int(layers).expect("nl"),
                int(d).expect("d"),
                int(1).expect("slot"),
            ],
        )
        .expect("launch");
    let got = read(dev.k.stream(), kv).expect("read");
    let heads = d / 64;
    // slot 1, layer 1, v (kv = 1), head 1, position 7, column 5
    let (slot, layer, kvs, h, pos, c) = (1usize, 1usize, 1usize, 1usize, 7usize, 5usize);
    let dst = ((((slot * layers + layer) * 2 + kvs) * heads + h) * t + pos) * 64 + c;
    assert_eq!(got[dst], x[pos * 2 * d + kvs * d + h * 64 + c]);
    assert!(
        got[..layers * 2 * d * t].iter().all(|&v| v == 0),
        "slot 0 untouched"
    );
    Ok(())
}
