# DEVX ↔ Blood Feature Parity

Direction (user directive, 2026-12-30): reverse-engineer Blood's
features from its in-repo source and re-implement **all** of them in
DEVX, DEVX's own language, version by version. This file is the
tracker: every Blood feature found in `README.md`, `skills/blood/`,
`std/`, `pkg/`, `bench/` and `docs/` is listed with its DEVX status.
Nothing is claimed done without checker + interpreter + C-backend
tests (the standing DEVX acceptance pattern).

Upstream Blood is MIT-licensed (© 2026 Anomaly; see `LICENSE` at the
repo root) and lives unmodified in this repository. DEVX ports are
independent re-implementations in DEVX's own syntax/semantics,
informed by reading Blood's source — Blood code itself is not copied
into DEVX (and upstream Blood is never patched or rebranded).

Legend: ✅ done in DEVX · 🟨 partial · ⬜ missing · ⛔ blocked on
toolchain (no clang/llvm in the sandbox; see `DEVX_ROADMAP.md` Phase 5)

## 1. Language core

| Blood feature (source) | DEVX status |
|---|---|
| Strong static typing, local inference, numeric widening | ✅ v0.1 |
| Generics + inference + monomorphization | ✅ v0.1 |
| Enums, `Option`, `Result`, exhaustive `match` + guards | ✅ v0.1 |
| Immutability by default; `mut` opt-in | ✅ v0.1 |
| Ownership: moves, `ref`/`mut ref` borrows, use-after-move errors | 🟨 whole-variable granularity; partial/borrow refinement is Phase 3 |
| No GC, no lifetime parameters | 🟨 interpreter GC (Python); native bump arena (v0.6.0), per-value freeing Phase 3 |
| Closures / first-class functions, captures | ✅ v0.3.0 |
| Tuples `(A, B, ...)` | ✅ v0.4.0 |
| Tuple patterns in `match` | ✅ v0.5.0 |
| List/slice patterns `[h, ..t]`, `[..all]` | ✅ v0.5.0 |
| Modules: `module`/`import`/`pub` namespaces | ✅ v0.7.0 |
| Struct patterns in `match` | ⬜ Phase 6 |
| Range patterns (`1..=5` as patterns) | ⬜ Phase 6 |
| String interpolation `${...}` | ✅ v0.1 |
| Linear-time string building (`std` tape/builder idioms) | ✅ v0.3.0 (`str_join` + `strb.Builder`) |
| `unsafe` blocks + auditable FFI | ⬜ Phase 3 (designed) |
| Effects/services (`caps`, `needs` — fs/clock/net declared per fn) | ⬜ Phase 7 design; test-time service substitution follows |
| Structured concurrency (tasks, race, timeouts, scoped join) | ⬜ Phase 7 |
| Atomics / channels | ⬜ Phase 7 |
| `@derive` compile-time codegen (JSON/CLI/HTTP) | ⬜ Phase 6; MVP: derive JSON for structs |
| Traits/interfaces | ⬜ Phase 6 design |
| Async/await | ⬜ Phase 7 |
| SIMD intrinsics (`std.simd`) | ⬜ Phase 7 |
| GPU kernels (Vulkan/WebGPU/SPIR-V) | ⬜ Phase 7 (only with a tested path) |
| Reflection / `meta` | ⬜ Phase 7 |
| Refinement / linear types | ⬜ research (spec §13) |
| Native codegen | ✅ C backend (gcc/clang `-O2`) |
| LLVM backend, DWARF debug info, LTO | ⛔ Phase 5 (needs clang/llvm) |
| WebAssembly targets | ⛔ Phase 5 (needs wasm-ld) |
| Cross targets (arm64 etc.) | ⛔ Phase 5 |
| Self-hosting compiler written in the language | ⬜ Phase 8 |

## 2. Standard library (`std/` in Blood, ~90 modules)

Blood ships (verified by listing `std/`): algebra, arena, asserts,
bigint, bit/bits, btree, bytes, cell, cli, compress, copy, core, cpu,
crypto, draw, enc, ffi, fs_ops, gen, hash, heap, hof_extra, hot, io,
iter, json, log, map, math, mem, memdb_layer, meta, mime, num,
option/option_ops, ord, os, parse, patch, path, perf, process_batch,
rand, result, rt, sim, simd, slice, slot_map, soa, sort, sync, sys,
tasks (+ combinators), test, text, time, tuple, unicode, url, utf16,
uuid, vec (+ vec_hof), worklist, ws.

| Area | DEVX status |
|---|---|
| math (`mathx`) | 🟨 clamp/factorial/gcd/pow/isqrt/sign + `stats` |
| strings/text (`strx`, `strb`) | 🟨 join/split/count/reverse/pad + Builder |
| collections (`vec`, `map`, `btree`, `set`…) | 🟨 `collections` (StrMap/IntSet only) |
| sort/search (`sortx`) | 🟨 i64 sort + binary search |
| higher-order (`hof_extra`, `iter`, `vec_hof`) | 🟨 `fnx` over `[i64]` |
| arena (`std.arena`) | ✅ v0.6.0 scoped `arena {}` blocks (conservative no-escape v1) |
| json (+ `json_derive`) | 🟨 interpreter-only builtins; native + derive ⬜ |
| io/fs/path/process | ⬜ Phase 6 (caps-gated) |
| bigint, bytes, bit ops, hash, rand, time, unicode, url, uuid, mime, compress, crypto, parse, iterators, simd, tasks… | ⬜ ported per-module as demand/roadmap dictates (see `DEVX_ROADMAP.md` Phase 6) |

## 3. Packages & ecosystem (`pkg/`, 92 packages in Blood)

Verified `pkg/` dirs include: abi, ansi, arrow, audio, binfmt,
bitmap, blas, bls, brotli, bsqlite, cache, cbor, color, config, core,
crypto, csv, decimal, diff, ffv1, flac, fuzzy, gguf, git, gpu,
grammar, graph, grpc, html, http, image, jni, jsonrpc, jwt, kmeans,
kv, kzg, log, lua, lz4, materials, math, mcp, md, merkle, mermaid,
metrics, motion, msgpack, noise, objc, otel, parquet, pdf, pg, pool,
proto, pty, quic — plus `ui` (native GPU windows) and `verify`
(model checking) referenced from the README/docs.

DEVX status: ⬜ none ported yet. Order follows Phase 6/7 demand:
csv/json → http client → sqlite-ish kv → crypto (never before an
audit; Blood's own crypto/TLS is unaudited upstream) → ui last.
`devx-pkg` (vendoring + offline registry) exists since v0.2.0 🟨.

## 4. Tooling & compiler services

| Blood | DEVX |
|---|---|
| `blood check` incremental; `blood test` skips unchanged tests | ⬜ Phase 4 (per-function deps + cache) |
| `blood bench` (`std.perf.Bencher`, `bench_*` fns) | 🟨 harness scripts (`bench/bench.py`, `compare_all.py`); in-language `devx-bench` ⬜ |
| Property-based testing (generate + shrink) | ⬜ Phase 6 (`devx-test` exists 🟨) |
| Model checking (`pkg/verify`) | ⬜ Phase 7 research |
| LSP | 🟨 `devx-lsp` (diagnostics/hover/completion/definition, ASCII positions) |
| Formatter / linter / doc | 🟨 `devx-fmt`, `devx-lint` (7 codes), `devx-doc` |
| Debugger (`--trace`, breakpoints) | 🟨 dev backend only |
| Package manager (`blood pkg`, git-tag publishing) | 🟨 `devx-pkg` local registry; signing ⬜ |
| Unified `blood-dev bench-run` with gates/ABBA | 🟨 DEVX bench harness; Blood numbers blocked until tarball+clang (Addendum 5, `rea-evidence/EVIDENCE.md`) |

## 5. Porting order (honest scope)

"All" here means: every row above is tracked, and each lands as a
versioned DEVX milestone with tests — not that parity exists today.
Blood is 3.6M lines with a full-time team; DEVX reaches parity
feature-by-feature in dependency order:

1. **Phase 3 remainder:** ~~arena runtime~~ ✅ v0.6.0 → per-value
   freeing → `unsafe`/FFI design → `defer`
2. **Phase 6:** ~~modules/namespaces~~ ✅ v0.7.0 · struct+range patterns · Map/Set ·
   JSON derive MVP · io/fs (caps) · property testing
3. **Phase 4:** incremental check/test cache · fuzz harness
4. **Phase 7:** structured concurrency/async · effects/caps ·
   channels/atomics · SIMD · model-checking research
5. **Phase 5 (unblocks on clang):** LLVM backend · DWARF · Wasm · arm64
6. **Phase 8:** self-hosting (devxc front end in DEVX itself)
7. **Long tail:** `std/` modules and `pkg/` packages ported as needed,
   each measured (never estimated) against its Blood counterpart once
   a `blood` binary is available to run.

Landed so far via this program: closures + string builder (v0.3.0),
tuples (v0.4.0), tuple/list `match` patterns (v0.5.0), arena runtime
+ scoped `arena {}` blocks (v0.6.0), modules (v0.7.0).
