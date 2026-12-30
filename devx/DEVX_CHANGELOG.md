# DEVX Changelog

## 0.2.0 — 2026-12-30 (ecosystem layer)

Built on 0.1.0 (below); the ecosystem the user asked for, measured
not claimed:

- Language: `assert(cond[, msg])`, `assert_eq`, `assert_ne`
  builtins on both backends (failures print values + location,
  exit 1; type-checked argument rules).
- Evaluation order is now specified left-to-right everywhere and
  enforced by the C backend via temporaries (C leaves sibling
  order unspecified — this was a real cross-backend divergence,
  caught by `examples/ecosystem.devx`).
- Associated constructors: receiver-less `Type.new()` methods
  (e.g. `StrMap.new()`) work on both backends.
- Stdlib (in-language): `collections` (StrMap, IntSet), `strx`
  (join/split_words/count_sub/reverse/pad), `sortx` (sorted,
  binary search, insert), `stats` (sum/mean/variance/stddev/
  min/max), `mathx` extended (pow/isqrt/sign). New demo:
  `examples/ecosystem.devx` (byte-identical on both backends).
- Debugging (dev backend): `devxc run --trace`,
  `--break <fn>` stdin debugger.
- Tools: `devx-test` (test_* runner), `devx-lint` (unused vars/
  params/functions, unnecessary mut, naming, TODO), `devx-doc`
  (Markdown API docs), `devx-pkg` gains an offline file registry
  (publish/search/install/registry, `$DEVX_REGISTRY`), and
  `devx-lsp` (diagnostics, hover, completion, definition).
- Fixes with regression tests: parser mistaking string contents
  for operators; block tails leaking assignment types; empty-list
  element type not propagating to the C backend.
- Tests: 46 → 76. Still true: native backend leaks memory,
  ASCII-only case mapping in C, JSON builtins interpreter-only.

## 0.1.0 — 2026-12-30 (bootstrap foundations + dual backend)

First working DEVX milestone (Phases 0–2 of `DEVX_ROADMAP.md`):

- Repository audit of the upstream Blood codebase and migration
  decision record (`DEVX_ARCHITECTURE.md`); Blood baseline blocked
  in sandbox (no Clang 16+), recorded honestly everywhere.
- Lexer, recursive-descent parser, and typed-AST representation
  with source spans and located diagnostics.
- Static checker: strong typing with local inference, immutability
  by default, ownership (move/borrow via `ref`/`mut ref` params,
  use-after-move errors), exhaustive `match`, generic function
  inference + monomorphization.
- Development backend: tree-walking interpreter (`devxc run`).
- Production backend: C emitter + gcc/clang native binaries
  (`devxc build`, `--emit-c`) with generated runtime safety checks
  (bounds, division-by-zero, unwrap). Backend conformance suite
  compares stdout byte-for-byte across 6 programs.
- Language: modules per file, `const`, structs with defaults,
  enums with payloads, methods, `Option`/`Result`, lists, strings
  with `${}` interpolation, ranges, generics on functions,
  named-function values. Closures/tuples/traits/async are
  specified but not yet implemented (clear errors, no miscompilation).
- Tools: `devxc` (run/check/build), `devx-build` (devx.toml
  projects), `devx-pkg` (local init/add/list), `devx-fmt`.
- Standard library (in-language): `stdlib/mathx.devx`.
- 46 automated tests (lexer/parser/checker/interpreter/native
  conformance/tools). Examples: hello, bank, lists/strings,
  generics, wordcount CLI, multi-file project.
- Benchmark harness (`bench/`) with measured, reproducible numbers
  in `DEVX_BENCHMARKS.md`. No Blood comparison is claimed (blocked).

Known limitations are tracked in `DEVX_STATUS.md` (notably: native
memory is leaked in v0.1; C string case-mapping is ASCII-only;
JSON builtins are interpreter-only; no incremental compilation yet).
