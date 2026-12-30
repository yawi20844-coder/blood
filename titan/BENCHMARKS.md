# TITAN Benchmarks

All numbers are **measured on this machine** with the commands below.
Only TITAN-vs-TITAN comparisons are claimed in 0.1; cross-language
benchmarks (C/C++/Rust/Zig/Go/Swift/Blood) are pending toolchain
availability and will be published with raw data when run — favorable
and unfavorable results alike.

## Environment

- OS/CPU: Linux x86_64 (sandbox host; see ci.yml for CI hardware)
- gcc 12.2.0 (Debian 12.2.0-14+deb12u1), `-O2 -std=c11`
- Python 3.11.2 (interpreter backend)

## Method

`benchmarks/bench.py` builds each program natively, runs interpreter
and native binary 3 times each, and reports the **median** wall time
(subprocess, including process startup). Interp and native stdout
must match or the program is reported as MISMATCH and excluded.

## Results (2026-12-30, TITAN 0.1.0)

| program | interp (s) | native (s) | speedup | output |
|---|---|---|---|---|
| fib24 | 1.49655 | 0.00140 | 1067.8× | 46368 |
| loopsum | 15.10604 | 0.00387 | 3904.5× | 5999995 |
| strbuild | 0.06219 | 0.00305 | 20.4× | 2000 |
| listpush | 1.34249 | 0.00242 | 554.1× | 200000 |

Reproduce:

```sh
cd titan
python3 benchmarks/bench.py            # median of 3
python3 benchmarks/bench.py --runs 7   # more samples
```

## Interpretation (honest)

- The interpreter is a Python tree-walker; speedups vs native mostly
  measure Python overhead, not TITAN-the-language vs anything.
- `strbuild` (repeated `s += "x"`) is quadratic in both backends
  (fresh allocation per concat in C prelude); a builder type is
  planned for stdlib strings (M8).
- No claim is made against C, Rust, Zig, Go, Swift, or Blood. Those
  comparisons require their toolchains; Blood additionally requires
  a `blood` binary + Clang 23 to build (see DEVX_BLOOD_PARITY in
  ../devx/). Numbers will be added only from real runs.
