//! The key hash of thinc's `HashEmbed`.
//!
//! `NumpyOps.hash` (`thinc/backends/numpy_ops.pyx:310-318`) calls
//! `MurmurHash3_x86_128_uint64` (`numpy_ops.pyx:1143-1178`) once per 64-bit key. Despite its
//! name it is the x64 128-bit finaliser applied to one 8-byte block: two 64-bit lanes, returned
//! as four 32-bit words (low, high of each lane), which `HashEmbed` reduces modulo the table rows.

const C1: u64 = 0x87c3_7b91_1142_53d5;
const C2: u64 = 0x4cf5_ad43_2745_937f;

fn fmix64(mut k: u64) -> u64 {
    k ^= k >> 33;
    k = k.wrapping_mul(0xff51_afd7_ed55_8ccd);
    k ^= k >> 33;
    k = k.wrapping_mul(0xc4ce_b9fe_1a85_ec53);
    k ^ (k >> 33)
}

/// thinc's `MurmurHash3_x86_128_uint64(val, seed)`: four 32-bit keys for one 64-bit id.
#[must_use]
pub(crate) fn murmurhash3_x86_128_uint64(val: u64, seed: u32) -> [u32; 4] {
    let mut h1 = val.wrapping_mul(C1);
    h1 = h1.rotate_left(31);
    h1 = h1.wrapping_mul(C2);
    h1 ^= u64::from(seed);
    h1 ^= 8;
    let mut h2 = u64::from(seed) ^ 8;
    h1 = h1.wrapping_add(h2);
    h2 = h2.wrapping_add(h1);
    h1 = fmix64(h1);
    h2 = fmix64(h2);
    h1 = h1.wrapping_add(h2);
    h2 = h2.wrapping_add(h1);
    [
        (h1 & 0xffff_ffff) as u32,
        (h1 >> 32) as u32,
        (h2 & 0xffff_ffff) as u32,
        (h2 >> 32) as u32,
    ]
}

#[cfg(test)]
mod tests {
    use super::murmurhash3_x86_128_uint64;

    /// `NumpyOps().hash(numpy.asarray(ids, dtype="uint64"), seed)` in backend/venv (thinc 8.3.14).
    const VECTORS: [(u32, u64, [u32; 4]); 9] = [
        (0, 0, [0xcc57_c3cb, 0x28df_63b7, 0xc4e8_fe52, 0xf255_7dfc]),
        (0, 1, [0xfb05_c44a, 0x0044_03b7, 0xd36d_9c06, 0x3d8a_cdb4]),
        (
            0,
            u64::MAX,
            [0x1aba_ed73, 0xa0e4_b27a, 0x6b4a_46af, 0x6921_12c9],
        ),
        (8, 0, [0, 0, 0, 0]),
        (8, 8, [0x3e5f_b372, 0x9c4d_0904, 0x5d8f_8d2b, 0xea73_8d86]),
        (
            8,
            6_894_463_935_416_493_582,
            [0xab55_4470, 0x0518_02cf, 0x80ff_e6a8, 0x07a4_0437],
        ),
        (13, 1, [0x4b83_0d94, 0x50da_d0eb, 0x12fb_99d7, 0xc74c_6bfc]),
        (
            13,
            12_345_678_901_234_567_890,
            [0xcbb7_6a3d, 0xd285_7c8f, 0x8c81_ac37, 0x7785_dda4],
        ),
        (
            13,
            u64::MAX,
            [0xbeb3_1ce8, 0x3f5b_23ed, 0x2cd6_e094, 0xb679_e78c],
        ),
    ];

    #[test]
    fn matches_thinc_numpy_ops_hash() {
        for (seed, id, want) in VECTORS {
            assert_eq!(
                murmurhash3_x86_128_uint64(id, seed),
                want,
                "id {id} seed {seed}"
            );
        }
    }
}
