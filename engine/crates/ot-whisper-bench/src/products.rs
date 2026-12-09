//! `ot-whisper-bench products`: what batch invariance costs per product (the
//! cost table of section 11).
//!
//! Every Whisper product is timed at the rows a serving lane presents it with, twice: with the
//! one algorithm its key runs at every row count (`DeviceModel::product_plan`), and with the best
//! of cuBLASLt's top candidates for that exact row count, which is what the per-row-count plans
//! this replaces would have used. The ratio is the cost; the sums per decoder step and encoder
//! pass weight each product by how often a pass launches it. Run it on an idle card: timings
//! come from whatever else shares the GPU (cudakit `Gpu::tune_matmul`).
//!
//! With the `int8` feature the encoder's layer products and the cross K/V projection are timed
//! again as INT8 × INT8 → INT32 (cudakit `Operands::I8`, the U14 patch), the W8A8 scheme of the
//! quantization plan, and an `encoder pass i8` total swaps them in. That is the IMMA
//! product alone: the activation quantize pass and the dequantize epilogue are not in it.

use std::path::PathBuf;

use cudakit::cudarc::driver::sys::CUevent_flags;
use cudakit::cudarc::driver::{DeviceRepr, ValidAsZeroBits};
use cudakit::{Gpu, Math, Matmul, MatmulElement, MatmulPlan, Operands, Output, Scale, Tuning};
use ot_whisper::cuda::model::{ModelOptions, TuneOptions};
use ot_whisper::cuda::rows::Site;
use ot_whisper::cuda::{DeviceError, DeviceModel};
use ot_whisper::layout::{self, part};
use ot_whisper::mel::bank::BASIS_ROWS;
use ot_whisper::mel::{N_FFT, ROWS_PER_WINDOW};
use ot_whisper::weights::ModelWeights;
use serde::Serialize;

/// What the leg asks for.
#[derive(Debug, Clone)]
pub(crate) struct Args {
    /// Exported model directory.
    pub model: PathBuf,
    /// Models volume of the persisted algorithms; the products are tuned by timing when set.
    pub tune_dir: Option<PathBuf>,
    /// Candidates the per-row-count best is searched among.
    pub candidates: usize,
}

/// Why the leg failed.
#[derive(Debug, thiserror::Error)]
pub(crate) enum ProductsError {
    /// The model could not be read.
    #[error("{0}: {1}")]
    Model(PathBuf, String),
    /// The card guard refused or the runtime did not open.
    #[error(transparent)]
    Gpu(#[from] crate::gpu::GpuError),
    /// A device call failed.
    #[error(transparent)]
    Device(#[from] DeviceError),
    /// A cudakit call failed.
    #[error(transparent)]
    Cuda(#[from] cudakit::Error),
    /// A driver call failed.
    #[error(transparent)]
    Driver(#[from] cudakit::cudarc::driver::DriverError),
    /// The weights could not be read.
    #[error(transparent)]
    Weights(#[from] ot_whisper::weights::WeightsError),
}

/// One product at one row count.
#[derive(Debug, Serialize)]
pub(crate) struct Row {
    /// `mel`, `encoder`, `decoder` or `logits`.
    pub site: &'static str,
    /// The product's name.
    pub product: String,
    /// Output columns.
    pub n: usize,
    /// Reduced dimension.
    pub k: usize,
    /// The scenario: windows for the encoder and the mel, rows for the decoder.
    pub scenario: usize,
    /// Rows of the product.
    pub rows: usize,
    /// Operand type: `f32`, `f16` or `i8`.
    pub operands: &'static str,
    /// Milliseconds per launch of the key's one algorithm.
    pub invariant_ms: f32,
    /// Milliseconds per launch of the best of the top candidates for these rows.
    pub best_ms: f32,
    /// `invariant_ms / best_ms`.
    pub ratio: f32,
    /// The key's algorithm.
    pub invariant_config: String,
    /// The per-row-count best.
    pub best_config: String,
}

/// The time of a whole pass at one scenario.
#[derive(Debug, Serialize)]
pub(crate) struct Total {
    /// The pass: `decoder step` or `encoder pass`.
    pub pass: &'static str,
    /// The scenario.
    pub scenario: usize,
    /// Milliseconds of products with the key's algorithms.
    pub invariant_ms: f32,
    /// Milliseconds with the per-row-count best.
    pub best_ms: f32,
    /// `invariant_ms / best_ms`.
    pub ratio: f32,
}

/// The `products.json` document.
#[derive(Debug, Serialize)]
pub(crate) struct Report {
    /// `ot-wn-products/v1`.
    pub schema: &'static str,
    /// The model directory.
    pub model: String,
    /// Whether the algorithms were tuned by timing (else the heuristic's first accepted).
    pub tuned: bool,
    /// Every product at every scenario.
    pub rows: Vec<Row>,
    /// Pass totals.
    pub totals: Vec<Total>,
}

/// A product to time: where it runs, its shape, and how many rows a scenario gives it.
struct Product {
    site: Site,
    name: String,
    n: usize,
    k: usize,
    /// Rows per unit of the scenario (a window's positions or frames, 1 for a decoder row).
    unit: usize,
    /// Launches of this product in one pass (layers).
    launches: usize,
    f32_out: bool,
    mel: bool,
    /// INT8 operands into INT32 (the `int8` feature).
    int8: bool,
}

impl Product {
    fn operands(&self) -> &'static str {
        match (self.mel, self.int8) {
            (true, _) => "f32",
            (false, true) => "i8",
            (false, false) => "f16",
        }
    }

    fn spec(&self, rows: usize) -> Matmul {
        #[cfg(feature = "int8")]
        if self.int8 {
            return Matmul::linear(rows, self.n, self.k, Operands::I8).with_output(Output::I32);
        }
        if self.mel {
            return Matmul::linear(rows, self.n, self.k, Operands::F32(Math::Fp32));
        }
        let out = if self.f32_out {
            Output::F32
        } else {
            Output::F16
        };
        Matmul::linear(rows, self.n, self.k, Operands::F16).with_output(out)
    }
}

/// Scenarios, in windows for the encoder and the mel and in rows for the decoder: a lone window,
/// the engine's default lane (8 groups of beam 5 and its spans), and the widest batch.
const WINDOWS: [usize; 3] = [1, 8, 16];
const DECODER_ROWS: [usize; 6] = [1, 5, 8, 10, 20, 40];

/// Best milliseconds per launch of `plan` over three rounds of 50 launches.
fn time_ms<T, U>(gpu: &Gpu, plan: &MatmulPlan) -> Result<f32, ProductsError>
where
    T: MatmulElement + DeviceRepr + ValidAsZeroBits,
    U: MatmulElement + DeviceRepr + ValidAsZeroBits,
{
    let spec = plan.spec();
    let stream = gpu.stream();
    let a = stream.alloc_zeros::<T>(spec.m * spec.k)?;
    let b = stream.alloc_zeros::<T>(spec.n * spec.k)?;
    let mut c = stream.alloc_zeros::<U>(spec.m * spec.n)?;
    let flags = Some(CUevent_flags::CU_EVENT_DEFAULT);
    let (start, end) = (
        gpu.context().new_event(flags)?,
        gpu.context().new_event(flags)?,
    );
    for _ in 0..3 {
        gpu.matmul(plan, Scale::OVERWRITE, &a, &b, &mut c)?;
    }
    let mut best = f32::INFINITY;
    for _ in 0..3 {
        start.record(stream)?;
        for _ in 0..50 {
            gpu.matmul(plan, Scale::OVERWRITE, &a, &b, &mut c)?;
        }
        end.record(stream)?;
        end.synchronize()?;
        best = best.min(start.elapsed_ms(&end)? / 50.0);
    }
    Ok(best)
}

fn time_plan(gpu: &Gpu, plan: &MatmulPlan, p: &Product) -> Result<f32, ProductsError> {
    #[cfg(feature = "int8")]
    if p.int8 {
        return time_ms::<i8, i32>(gpu, plan);
    }
    if p.mel {
        time_ms::<f32, f32>(gpu, plan)
    } else if p.f32_out {
        time_ms::<u16, f32>(gpu, plan)
    } else {
        time_ms::<u16, u16>(gpu, plan)
    }
}

fn config(gpu: &Gpu, plan: &MatmulPlan) -> String {
    gpu.matmul_algo_config(plan.algo())
        .map_or_else(|e| format!("({e})"), |c| c.to_string())
}

fn products(model: &DeviceModel<'_>) -> Result<Vec<Product>, ProductsError> {
    let w = model.weights();
    let dims = model.dims();
    let shape = |site, name: &str, (wt, bias): (usize, usize), unit, launches| Product {
        site,
        name: name.to_owned(),
        n: bias,
        k: wt / bias,
        unit,
        launches,
        f32_out: false,
        mel: false,
        int8: false,
    };
    let len = |view: Result<cudakit::cudarc::driver::CudaView<'_, u16>, DeviceError>| {
        view.map(|v| v.len())
    };
    let mut out = Vec::new();
    let (positions, frames) = (dims.max_source_positions, dims.input_frames());
    for (name, weight, bias, unit, launches) in [
        ("conv1", layout::CONV1_W, layout::CONV1_B, frames, 1),
        ("conv2", layout::CONV2_W, layout::CONV2_B, positions, 1),
    ] {
        out.push(shape(
            Site::Encoder,
            name,
            (len(w.get(weight))?, len(w.get(bias))?),
            unit,
            launches,
        ));
    }
    for name in ["qkv", "out", "fc1", "fc2"] {
        let sizes = (
            len(w.enc(0, &format!("{name}.w")))?,
            len(w.enc(0, &format!("{name}.b")))?,
        );
        out.push(shape(
            Site::Encoder,
            &format!("enc {name}"),
            sizes,
            positions,
            dims.encoder_layers,
        ));
    }
    let xkv = (len(w.dec(0, part::XKV_W))?, len(w.dec(0, part::XKV_B))?);
    out.push(shape(
        Site::Encoder,
        "xkv",
        xkv,
        positions,
        dims.decoder_layers,
    ));
    for name in ["qkv", "out", "xq", "xout", "fc1", "fc2"] {
        let sizes = (
            len(w.dec(0, &format!("{name}.w")))?,
            len(w.dec(0, &format!("{name}.b")))?,
        );
        out.push(shape(
            Site::Decoder,
            &format!("dec {name}"),
            sizes,
            1,
            dims.decoder_layers,
        ));
    }
    let vocab = len(w.get(layout::DEC_EMBED))? / dims.d_model;
    out.push(Product {
        site: Site::Logits,
        name: "logits".to_owned(),
        n: vocab,
        k: dims.d_model,
        unit: 1,
        launches: 1,
        f32_out: true,
        mel: false,
        int8: false,
    });
    out.push(Product {
        site: Site::Mel,
        name: "mel dft".to_owned(),
        n: BASIS_ROWS,
        k: N_FFT,
        unit: ROWS_PER_WINDOW,
        launches: 1,
        f32_out: true,
        mel: true,
        int8: false,
    });
    if cfg!(feature = "int8") {
        let int8: Vec<Product> = out
            .iter()
            .filter(|p| p.site == Site::Encoder && !p.name.starts_with("conv"))
            .map(|p| Product {
                name: format!("{} i8", p.name),
                int8: true,
                ..*p
            })
            .collect();
        out.extend(int8);
    }
    Ok(out)
}

/// Runs the leg.
///
/// # Errors
///
/// [`ProductsError`] for an unreadable model, a refused card or a failed device call.
pub(crate) fn run(args: &Args) -> Result<Report, ProductsError> {
    let weights = ModelWeights::open(&args.model)
        .map_err(|e| ProductsError::Model(args.model.clone(), e.to_string()))?;
    let runtime = crate::gpu::open_runtime()?;
    let options = ModelOptions {
        tune: args.tune_dir.clone().map(|models| TuneOptions {
            models,
            tuning: Some(Tuning::default()),
        }),
        ..ModelOptions::default()
    };
    let model = DeviceModel::with_options(&runtime, &weights, options)?;
    let gpu = runtime.gpu();
    let mut rows = Vec::new();
    for p in products(&model)? {
        let scenarios: &[usize] = match p.site {
            Site::Decoder | Site::Logits => &DECODER_ROWS,
            Site::Encoder | Site::Mel => &WINDOWS,
            // One window and one head per product, whatever the batch (the unfused attention);
            // `products` lists none of its products.
            Site::Attention => &[1],
        };
        for &scenario in scenarios {
            let spec = p.spec(scenario * p.unit);
            let plan = model.product_plan(p.site, spec)?;
            let invariant_ms = time_plan(gpu, &plan, &p)?;
            let mut best: Option<(f32, String)> = None;
            for c in gpu.matmul_candidates(spec, args.candidates)? {
                let Ok(candidate) = gpu.matmul_plan_with(spec, c.algo) else {
                    continue;
                };
                let ms = time_plan(gpu, &candidate, &p)?;
                if best.as_ref().is_none_or(|(b, _)| ms < *b) {
                    best = Some((ms, config(gpu, &candidate)));
                }
            }
            let (best_ms, best_config) = best.unwrap_or((invariant_ms, String::new()));
            rows.push(Row {
                site: p.site.name(),
                product: p.name.clone(),
                n: p.n,
                k: p.k,
                scenario,
                rows: scenario * p.unit,
                operands: p.operands(),
                invariant_ms,
                best_ms,
                ratio: invariant_ms / best_ms,
                invariant_config: config(gpu, &plan),
                best_config,
            });
        }
    }
    let totals = totals(&products(&model)?, &rows);
    Ok(Report {
        schema: "ot-wn-products/v1",
        model: args.model.display().to_string(),
        tuned: args.tune_dir.is_some(),
        rows,
        totals,
    })
}

/// The products of one pass at one scenario, weighted by the launches of a pass. `encoder pass
/// i8` is the encoder pass with each product that has an INT8 twin timed as that twin.
fn totals(products: &[Product], rows: &[Row]) -> Vec<Total> {
    let row = |p: &Product, scenario: usize| {
        rows.iter()
            .find(|r| r.product == p.name && r.site == p.site.name() && r.scenario == scenario)
    };
    let twin = |p: &Product| {
        products
            .iter()
            .find(|q| q.int8 && q.site == p.site && q.name == format!("{} i8", p.name))
    };
    let passes = [
        (
            "decoder step",
            [Site::Decoder, Site::Logits],
            &DECODER_ROWS[..],
            false,
        ),
        (
            "encoder pass",
            [Site::Encoder, Site::Encoder],
            &WINDOWS[..],
            false,
        ),
        (
            "encoder pass i8",
            [Site::Encoder, Site::Encoder],
            &WINDOWS[..],
            true,
        ),
    ];
    let mut out = Vec::new();
    for (pass, sites, scenarios, int8) in passes {
        if int8 && !products.iter().any(|p| p.int8) {
            continue;
        }
        for &scenario in scenarios {
            let (mut invariant, mut best) = (0.0, 0.0);
            for p in products
                .iter()
                .filter(|p| sites.contains(&p.site) && !p.int8)
            {
                let timed = if int8 { twin(p).unwrap_or(p) } else { p };
                if let Some(r) = row(timed, scenario) {
                    invariant += r.invariant_ms * p.launches as f32;
                    best += r.best_ms * p.launches as f32;
                }
            }
            out.push(Total {
                pass,
                scenario,
                invariant_ms: invariant,
                best_ms: best,
                ratio: invariant / best,
            });
        }
    }
    out
}

#[cfg(test)]
mod tests {
    use super::{Product, Row, Site, totals};

    fn product(name: &str, launches: usize, int8: bool) -> Product {
        Product {
            site: Site::Encoder,
            name: name.to_owned(),
            n: 1280,
            k: 1280,
            unit: 1500,
            launches,
            f32_out: false,
            mel: false,
            int8,
        }
    }

    fn row(p: &Product, scenario: usize, ms: f32) -> Row {
        Row {
            site: p.site.name(),
            product: p.name.clone(),
            n: p.n,
            k: p.k,
            scenario,
            rows: scenario * p.unit,
            operands: p.operands(),
            invariant_ms: ms,
            best_ms: ms,
            ratio: 1.0,
            invariant_config: String::new(),
            best_config: String::new(),
        }
    }

    #[test]
    fn the_int8_pass_swaps_in_each_twin_and_the_fp16_pass_ignores_them() {
        // conv1 has no INT8 twin; fc1 runs 32 times a pass at 2 ms, its twin at 0.5 ms.
        let conv = product("conv1", 1, false);
        let fc1 = product("enc fc1", 32, false);
        let fc1_i8 = product("enc fc1 i8", 32, true);
        let rows = [row(&conv, 1, 3.0), row(&fc1, 1, 2.0), row(&fc1_i8, 1, 0.5)];
        let all = totals(&[conv, fc1, fc1_i8], &rows);
        let pass = |name: &str| {
            all.iter()
                .find(|t| t.pass == name && t.scenario == 1)
                .map(|t| t.invariant_ms)
        };
        assert_eq!(pass("encoder pass"), Some(3.0 + 32.0 * 2.0));
        assert_eq!(pass("encoder pass i8"), Some(3.0 + 32.0 * 0.5));
    }

    #[test]
    fn without_int8_products_there_is_no_int8_pass() {
        let fc1 = product("enc fc1", 32, false);
        let rows = [row(&fc1, 1, 2.0)];
        let all = totals(&[fc1], &rows);
        assert!(all.iter().all(|t| t.pass != "encoder pass i8"));
        assert!(all.iter().any(|t| t.pass == "encoder pass"));
    }
}
