//! Which CUDA libraries a process has mapped, from `/proc/self/maps`.
//!
//! Two copies of cuBLAS or cuBLASLt (CTranslate2's and the one cudakit opens at run time), or a
//! mismatched cuBLAS/cuBLASLt pair, are the failure the plan's risk R19 describes; this reads the
//! evidence.

use std::collections::BTreeMap;

use serde::Serialize;

/// Library families watched, longest name first so `libcublasLt` is not read as `libcublas`.
const FAMILIES: &[(&str, &str)] = &[
    ("cublasLt", "libcublasLt"),
    ("cublas", "libcublas"),
    ("cudnn", "libcudnn"),
    ("cudart", "libcudart"),
    ("nvrtc", "libnvrtc"),
    ("cuda-driver", "libcuda.so"),
];

/// One mapped library file.
#[derive(Debug, Clone, PartialEq, Eq, Serialize)]
pub struct MappedLib {
    /// Family (`cublas`, `cublasLt`, `cudnn`, ...).
    pub family: &'static str,
    /// Path as the kernel reports it.
    pub path: String,
}

/// Unique mapped files of the watched families, sorted by family then path.
#[must_use]
pub fn parse(maps: &str) -> Vec<MappedLib> {
    let mut found: BTreeMap<(&'static str, String), ()> = BTreeMap::new();
    for line in maps.lines() {
        let path = line
            .split_whitespace()
            .skip(5)
            .collect::<Vec<_>>()
            .join(" ");
        let Some(file_name) = path.rsplit('/').next() else {
            continue;
        };
        if let Some((family, _)) = FAMILIES
            .iter()
            .find(|(_, prefix)| file_name.starts_with(prefix))
        {
            found.insert((family, path.clone()), ());
        }
    }
    found
        .into_keys()
        .map(|(family, path)| MappedLib { family, path })
        .collect()
}

/// Read the running process's own maps.
///
/// # Errors
///
/// Returns the I/O error when `/proc/self/maps` cannot be read (non-Linux hosts).
pub fn snapshot() -> std::io::Result<Vec<MappedLib>> {
    std::fs::read_to_string("/proc/self/maps").map(|text| parse(&text))
}

/// Whether the mapped cuBLAS and cuBLASLt files all sit in one directory, which is how a matched
/// pair ships. `None` when either family is absent.
#[must_use]
pub fn cublas_pair_in_one_dir(libs: &[MappedLib]) -> Option<bool> {
    let dirs = |family: &str| -> Vec<&str> {
        libs.iter()
            .filter(|lib| lib.family == family)
            .map(|lib| lib.path.rsplit_once('/').map_or("", |(dir, _)| dir))
            .collect()
    };
    let (blas, lt) = (dirs("cublas"), dirs("cublasLt"));
    if blas.is_empty() || lt.is_empty() {
        return None;
    }
    let all: Vec<&str> = blas.into_iter().chain(lt).collect();
    Some(all.windows(2).all(|pair| pair[0] == pair[1]))
}

#[cfg(test)]
mod tests {
    use super::*;

    const MAPS: &str = "\
7f00-7f10 r-xp 00000000 08:01 11 /usr/local/cuda-12.4/lib64/libcublasLt.so.12.4.5.8
7f10-7f20 r--p 00010000 08:01 11 /usr/local/cuda-12.4/lib64/libcublasLt.so.12.4.5.8
7f20-7f30 r-xp 00000000 08:01 12 /usr/local/cuda-12.4/lib64/libcublas.so.12.4.5.8
7f30-7f40 r-xp 00000000 08:01 13 /usr/lib/x86_64-linux-gnu/libcuda.so.580.126.18
7f40-7f50 r-xp 00000000 08:01 14 /home/u/app dir/libcudnn_graph.so.9
7f50-7f60 rw-p 00000000 00:00 0
7f60-7f70 r-xp 00000000 08:01 15 /usr/lib/libc.so.6
";

    #[test]
    fn reads_unique_watched_libraries_and_keeps_cublaslt_apart_from_cublas() {
        let libs = parse(MAPS);
        let families: Vec<&str> = libs.iter().map(|l| l.family).collect();
        assert_eq!(families, vec!["cublas", "cublasLt", "cuda-driver", "cudnn"]);
        assert!(
            libs.iter()
                .any(|l| l.path == "/home/u/app dir/libcudnn_graph.so.9")
        );
    }

    #[test]
    fn a_pair_from_two_directories_is_flagged() {
        assert_eq!(cublas_pair_in_one_dir(&parse(MAPS)), Some(true));
        let split = "\
1-2 r-xp 0 08:01 1 /opt/ct2/lib/libcublasLt.so.12
3-4 r-xp 0 08:01 2 /usr/local/cuda/lib64/libcublas.so.12
";
        assert_eq!(cublas_pair_in_one_dir(&parse(split)), Some(false));
        assert_eq!(cublas_pair_in_one_dir(&[]), None);
    }
}
