# TITAN Changelog

## 0.1.0 — 2026-12-30 (bootstrap)

First working TITAN release: a Python-bootstrap compiler chosen
because the build environment provides Python 3.11 + gcc but no
rustc/clang (the production Rust/LLVM plan is preserved in
`compiler/rust/` layout and `ARCHITECTURE.md`).

Added:
- Language: modules (`module`/`import`/`pub`), records, enums,
  generics (functions, monomorphized), inference, `Option`/`Result`,
  tuples, lists, string interpolation, pattern matching with guards
  and exhaustiveness, `defer`, records/enum ctor shorthand.
- Memory model (checker-enforced): `own`/`ref`/`mut ref` parameters,
  move semantics for non-Copy values, use-after-move errors,
  immutability by default (`let mut` to mutate).
- Backends: interpreter and C (gcc) with byte-identical stdout on the
  test corpus; C runtime prelude with lists/options/results/tuples,
  string builder, defer stacks, shortest-round-trip float formatting.
- CLI: `run check build test new lint fmt clean` (+ implicit run);
  import-graph auto-loading (sibling files, ancestors, stdlib).
- Stdlib (in TITAN): `core`, `collections`, `strings`, `math`.
- Examples (`hello`, `fib`, `match`, `project/`), 51-test suite,
  `benchmarks/bench.py` with measured medians.
- Docs: spec, architecture, roadmap (M1–M15), status, benchmarks,
  security, contributing.

Known limitations are enumerated in `PROJECT_STATUS.md` (leak-only
native allocation, no closures in C backend, restricted `defer`
shapes in C backend, whitespace-only formatter). Rust/LLVM work is
NOT STARTED pending toolchain availability.
