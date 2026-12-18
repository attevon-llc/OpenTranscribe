#!/bin/bash
# Build the Rust engine paper from committed results: stats -> numbers.tex -> figures -> PDF.
#
# Usage: scripts/bench/paper_bench/build.sh [--skip-analysis] [--dir DIR]
#
#   --skip-analysis   keep the existing numbers.tex and figures (only the TeX checks and the build)
#   --dir DIR         the paper directory (default docs/whitepaper); holds the .tex, numbers.tex
#
# Fails (exit 1) when a `\todo{` is left in any .tex file or the log has an undefined reference or
# citation. LaTeX: latexmk from TeX Live (/usr/local/texlive/2026/bin/x86_64-linux).
set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
repo="$(cd "$here/../../.." && pwd)"
paper="$repo/docs/whitepaper"
analysis=1
while (($#)); do
    case "$1" in
        --skip-analysis)
            analysis=0
            shift
            ;;
        --dir)
            paper="${2:?--dir needs a path}"
            shift 2
            ;;
        -h | --help)
            sed -n '2,/^set -euo/p' "${BASH_SOURCE[0]}" | sed '$d' | sed 's/^# \{0,1\}//'
            exit 0
            ;;
        *)
            echo "unknown argument '$1'" >&2
            exit 2
            ;;
    esac
done

py="${PAPER_PYTHON:-$repo/backend/venv/bin/python}"
stats="$repo/docs/results/benchmarks/v080/paper/stats.json"
if ((analysis)); then
    "$py" "$repo/scripts/bench/paper_benchmark.py" stats --out "$stats"
    "$py" "$repo/scripts/bench/paper_benchmark.py" numbers --stats "$stats" --out "$paper/numbers.tex"
    "$py" "$repo/scripts/bench/paper_benchmark.py" tables --stats "$stats" --out-dir "$paper/tables"
    "$py" "$repo/scripts/bench/paper_benchmark.py" figures --stats "$stats" --out-dir "$paper/figures"
fi

if todo="$(grep -rn --include='*.tex' '\\todo{' "$paper")"; then
    printf 'unresolved \\todo left:\n' >&2
    echo "$todo" >&2
    exit 1
fi

main="$(find "$paper" -maxdepth 1 -name '*.tex' ! -name numbers.tex | sort | head -n 1)"
[[ -n "$main" ]] || {
    echo "no main .tex file in $paper" >&2
    exit 1
}
export PATH="/usr/local/texlive/2026/bin/x86_64-linux:$PATH"
(cd "$paper" && timeout 600 latexmk -pdf -halt-on-error -interaction=nonstopmode "$(basename "$main")")
log="${main%.tex}.log"
if grep -En 'LaTeX Warning: (Reference|Citation) .* undefined' "$log"; then
    echo "undefined references or citations in $log" >&2
    exit 1
fi
echo "built ${main%.tex}.pdf"
