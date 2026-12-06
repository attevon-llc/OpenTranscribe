#!/usr/bin/env bash
# Builds the native Whisper spike's kernels offline: whisper.cu -> PTX (compute_80) + an sm_86 cubin.
#
# Usage: kernels/build-ptx.sh [--out DIR] [--unpinned]
#
# Runs inside the pinned builder container (the coordinator's measurement leg; lanes do not
# run containers), e.g. from the repository root:
#   docker run --rm -v "$PWD:/src" -w /src/tools/engine-spikes/whisper-native \
#     nvidia/cuda:13.0.1-devel-ubuntu24.04 kernels/build-ptx.sh
# The toolkit is pinned by its `nvcc --version` string (PIN below, the ptxas cudakit-build pins,
# so the PTX ISA stays within cudakit's MAX_PTX_ISA 9.0); a different toolkit fails unless
# --unpinned is given, which marks the manifest as not reproducible. Writes DIR (default
# kernels/ptx): whisper.sm80.ptx, whisper.sm86.cubin and MANIFEST (source and artifact
# SHA-256, toolkit version). Fails when the PTX entry points differ from entry-points.txt.
# The host loads the directory with `whisper-native --kernels DIR` and checks MANIFEST.
set -euo pipefail

PIN="Cuda compilation tools, release 13.0, V13.0.88"
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
out="$here/ptx"
pinned=yes

usage() { sed -n '2,17p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'; }
while [ $# -gt 0 ]; do
    case "$1" in
        --out)
            out="$2"; shift 2
            ;;
        --unpinned)
            pinned=no; shift
            ;;
        -h | --help)
            usage; exit 0
            ;;
        *)
            usage >&2; exit 2
            ;;
    esac
done

nvcc="${CUDA_HOME:-/usr/local/cuda}/bin/nvcc"
ptxas="${CUDA_HOME:-/usr/local/cuda}/bin/ptxas"
version="$("$nvcc" --version | grep 'Cuda compilation tools')"
if [ "$version" != "$PIN" ] && [ "$pinned" = yes ]; then
    echo "nvcc is '$version', the pin is '$PIN' (use the pinned container, or --unpinned)" >&2
    exit 1
fi

mkdir -p "$out"
"$nvcc" -ptx -O3 -arch=compute_80 "$here/whisper.cu" -o "$out/whisper.sm80.ptx"
"$ptxas" -O3 -arch=sm_86 "$out/whisper.sm80.ptx" -o "$out/whisper.sm86.cubin"

got="$(grep -oE '^\.visible \.entry [A-Za-z_0-9]+' "$out/whisper.sm80.ptx" | awk '{print $3}' | sort)"
want="$(grep -v '^#' "$here/entry-points.txt" | sort)"
if [ "$got" != "$want" ]; then
    echo "PTX entry points differ from entry-points.txt:" >&2
    diff <(echo "$want") <(echo "$got") >&2 || true
    exit 1
fi

sha() { sha256sum "$1" | awk '{print $1}'; }
{
    echo "toolkit: $version"
    echo "pinned: $pinned"
    echo "source whisper.cu: $(sha "$here/whisper.cu")"
    echo "whisper.sm80.ptx: $(sha "$out/whisper.sm80.ptx")"
    echo "whisper.sm86.cubin: $(sha "$out/whisper.sm86.cubin")"
} >"$out/MANIFEST"
cat "$out/MANIFEST"
