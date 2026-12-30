# DEVX Benchmarks

All numbers below were measured by `bench/bench.py` on 2026-12-30
in this sandbox. Raw output: `bench/results.json`. Reproduce with:

```sh
python3 bench/bench.py
```

## Environment

| Item | Value |
|---|---|
| CPU | Intel Xeon @ 2.60 GHz (sandbox, 2 cores visible) |
| RAM | ~4 GB |
| OS | Linux x86-64 (Debian, kernel 6.1 sandbox) |
| C compiler | gcc 12.2.0, `-O2 -std=gnu11` |
| DEVX bootstrap | Python 3.11.2 interpreter (`devxc`), C production backend |
| Methodology | Median of N runs (see table); every implementation's stdout asserted identical before timings are recorded |

## Results (median wall time)

### Compiler responsiveness

| Operation | Time |
|---|---|
| `devxc check examples/bank.devx` | 0.037 s |
| `devxc build examples/bank.devx -o prog` (parse+check+C+gcc) | 0.115 s |

These include Python interpreter startup (~30 ms). They are
*bootstrap* numbers: a self-hosted devxc (Phase 8) removes the
Python layer. Do not compare them against production compilers.

### loopsum_500k — sum 1..500000

| Implementation | Time |
|---|---|
| DEVX native (gcc -O2) | 0.0014 s |
| Python reference | 0.0399 s |
| DEVX interpreter (dev backend) | 1.695 s |

Note: gcc applies closed-form/loop optimizations to this workload
in both the DEVX native binary and any equivalent C; the Python
number is the unoptimized baseline. The interpreter number is
dominated by Python-level AST dispatch (~3.4 µs/iteration) — it
measures the *bootstrap*, not the language design.

### fib24 — naive recursive fib(24) = 46368

| Implementation | Time |
|---|---|
| Hand-written C reference (gcc -O2) | 0.00117 s |
| DEVX native (gcc -O2) | 0.00120 s |
| Python reference | 0.0156 s |
| DEVX interpreter (dev backend) | 1.499 s |

DEVX native is within ~2% of the hand-written C reference on this
kernel (same gcc -O2 backend; the generated code is a direct
recursive call). DEVX native is ~13× faster than the Python
reference here. The interpreter is ~100× slower than Python
because it interprets a typed AST through several Python calls per
DEVX call — expected for a bootstrap dev backend, and the reason
the production backend exists.

### Binary size

| Binary | Bytes |
|---|---|
| DEVX native fib | 16,248 |
| Hand-written C fib | 15,992 |
| DEVX native loopsum | 16,608 |

DEVX native carries the generated runtime prelude (~1–2 KB of the
16 KB). No stripping was applied to either side.

## What is NOT measured (and why)

| Target | Status |
|---|---|
| **Blood** | **Blocked.** No `blood` binary and no Clang 16+ exist in this sandbox (Blood's Linux requirement). Installing them is the prerequisite; no Blood numbers are claimed anywhere in DEVX docs. |
| Rust / Go / Zig / Swift / Java | **Not run** — toolchains absent in this sandbox (checked 2026-12-30). Recorded in `bench/compare_results.json` under `not_run`; never estimated. (C++ and the scripted languages below *were* run.) |
| Incremental compilation | Not implemented (Phase 4). No numbers claimed. |
| Parallel scalability / GPU | Not implemented (Phase 7). No numbers claimed. |
| The "100× objective" | Pursued only where architecture genuinely provides it (e.g. native vs interpreted is ~1000× here, which is a backend property, not a language claim). No universal 100× claim is made. |

## Known limitations of these measurements

* Sandbox CPU is shared/noisy; medians of 3–5 runs mitigate but do
  not eliminate variance. Treat sub-10% differences as ties.
* fib24 at ~1 ms is near timer/process-startup noise floor;
  larger inputs (fib 30+) would sharpen ratios.
* gcc -O2 optimizing loopsum to a closed form makes that workload
  mostly a compiler-optimization demo; fib is the honest
  codegen-quality comparison.


## All-language comparison — 2026-12-30 (`bench/compare_all.py`)

Same algorithms in every language; all outputs verified identical
before timing counted. Medians: 5 runs (3 for the DEVX
interpreter), wall-clock including process startup. Raw data:
`bench/compare_results.json`. Toolchains run: gcc 12.2, g++ 12.2,
Python 3.11.2, Node v22.22.3, Perl 5.36, DEVX 0.3.0. Toolchains
absent (recorded, not estimated): Rust, Go, Blood (Clang 16+
required), Zig, Swift, Java.

| Workload | DEVX native | C | C++ | Python | Node (JS) | Perl | DEVX interp |
|---|---|---|---|---|---|---|---|
| fib(24) recursive | **0.00124 s** | 0.00124 s | 0.00129 s | 0.0166 s | 0.0316 s | 0.0238 s | 1.49 s |
| loopsum 1..500k | 0.00138 s | 0.00110 s | 0.00113 s | 0.0474 s | 0.0330 s | 0.0143 s | 1.77 s |
| strbuild (10k appends) | 0.00210 s | 0.00132 s | 0.00183 s | 0.0158 s | 0.0336 s | 0.00215 s | 0.206 s |

Sub-10% differences are ties (shared sandbox CPU). Reading:

* **Compiled numeric code: DEVX native ties C/C++** (fib is
  within noise of both; it emits C, so this is expected — the
  comparison validates codegen quality, it is not magic). It is
  ~14× Python and ~30× Node on fib.
* **DEVX interpreter is ~1000× slower than its own native**
  binary and the slowest runtime here. It is a dev backend, not
  a selling point.
* **String building fixed in 0.3.0; string indexing is the
  remaining quadratic.** The pre-0.3.0 strbuild row (0.5055 s)
  conflated two costs, now decomposed by probes (10k appends of
  "xy", native): building via the stdlib `Builder` (fragment
  list + one linear `str_join`) alone measured **0.0014 s ≈ C**;
  accumulating with `s = s + piece` alone measured 0.056 s
  (immutable-string semantics: every `+` copies both operands —
  use `Builder`, as with Go's `strings.Builder`); and walking
  the result via `s[j]` codepoint indexing alone measured
  0.44 s, because `s[j]` scans from the string start (O(j) per
  access — prefer `chars()` iteration, O(n) total; builder +
  `chars()` walk = 0.0021 s, the table row above). Making
  `s[j]` O(1) needs length-prefixed strings (future work).
* C's strbuild used a growable doubling buffer (idiomatic C);
  C++/Python/JS/Perl used `+=`; DEVX used its stdlib `Builder`
  plus a `chars()` walk. Timings for that row therefore compare
  idioms, disclosed here rather than hidden.

### Startup (empty program, median of 7)

| Runtime | Seconds |
|---|---|
| DEVX native binary | 0.00120 |
| C binary | 0.00123 |
| Perl | 0.00196 |
| Python | 0.01179 |
| Node | 0.02966 |
| DEVX interpreter | 0.04137 |

Native DEVX launches as fast as a C binary (it is one, plus a
small prelude); the Python-based interpreter boots slowest.

### Safety spot-checks (same session, live runs)

| Bug | C result | DEVX result |
|---|---|---|
| Null dereference / `unwrap` on `None` | SIGSEGV, exit 139, no message | `devxc runtime error: called 'unwrap' on None`, exit 1 |
| Use-after-free (C) / use-after-move (DEVX) | Compiles, runs, prints garbage bytes, exit 0 | Compile-time error `use of moved value 'xs'`, exit 1 |

These two rows are the honest core of DEVX's value proposition
today: C-speed numeric code with compile-time ownership errors
and clean runtime failures — balanced by the string-building
weakness and interpreter speed above.

### Arena runtime (v0.6.0, native peak RSS)

Same program twice (3000 iterations of: build a 2000-char string
by concatenation + a 3-element list, fold lengths into a scalar
sink; identical output `6009000`): once with the churn inside a
per-iteration `arena {}` block, once without (allocations leak
for the process lifetime, the pre-0.6.0 policy). Peak RSS via
`getrusage(RUSAGE_CHILDREN).ru_maxrss`, arena measured first:

| Variant | Peak RSS |
|---|---|
| With `arena {}` (rewound per iteration) | 10,304 KiB (~10 MB) |
| Without arena (leaked) | 842,044 KiB (~822 MB) |

~82x less peak memory. The arena does not reduce *live* memory —
it reclaims dead churn inside the block deterministically.
