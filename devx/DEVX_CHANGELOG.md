# DEVX Changelog

## 0.7.0 — 2026-12-30 (modules: `module` / `import` / `pub`)

- Language: real namespaces on both backends. Every top-level
  declaration has a full dotted identity (`util.Point`,
  `util.double`); `module a.b` names a file's namespace, `import`
  brings a module's `pub` API into scope (qualified or bare,
  unambiguous names), and non-`pub`/un-imported cross-module
  access is a checker error with a corrective hint. Entry point =
  the unique bare `main`, wherever it lives.
- Driver: imports auto-load breadth-first (cycle-safe, de-duped):
  sibling dotted paths (`a/b.devx`, `a/b/main.devx`), ancestor
  directories, then the flat stdlib dir (`std.strb` ->
  `stdlib/strb.devx`). Files found by import may omit `module`;
  a mismatched declaration is a load error.
- Stdlib + examples migrated: all 7 stdlib modules declare their
  API `pub`; `examples/project` and the `devx.toml` format now
  rely on imports alone (entry-only sources).
- Fixes with regression tests: type-qualified generic calls lost
  their specialization name in the C backend; private methods were
  callable cross-module on values; `.Variant(...)` ctor shorthand
  now works in the C backend (was interpreter-only).
- Tests: 147 -> 163.

## 0.6.0 — 2026-12-30 (arena runtime + scoped arena blocks)

- Runtime: the C backend's leak-everything malloc policy is
  replaced by a bump arena (`devx_arena_alloc`/`_realloc`/`_mark`/
  `_rewind` over 64 KiB blocks, wholesale free at exit). All
  runtime allocation routes through it: strings, string builder,
  list storage (growth copies into fresh arena slots), fmt
  helpers, closure capture structs, dir listings.
- Language: scoped `arena { ... }` statements (Blood `std.arena`
  equivalent) on both backends. Checker forbids escapes:
  return/break/continue crossing, storing arena-local heap values
  into outer variables/containers (incl. mutating methods on
  outer receivers), passing heap locals as ref/mutref args.
  Copy-typed results assign out freely. No escapes at all in v1
  (even `.clone()` inside stays inside).
- Measured (native, string-churn loop, identical output): peak
  RSS ~10 MB with per-iteration arenas vs ~842 MB leaking —
  ~82x. See DEVX_BENCHMARKS.md.
- Fixes with regression tests: plain-function ref/mutref args
  were passed by value where the callee expects a pointer
  (native segfault on any `f(ref x)` call); checker helper name
  collision (`_root_name`).
- Tests: 136 -> 147. `examples/arena.devx` byte-identical.

## 0.5.0 — 2026-12-30 (tuple/list patterns; Blood parity program)

- Language: tuple patterns `(a, b)` and list patterns
  (`[]`, `[x]`, `[h, ..t]`, `[..all]`) in `match`, on both
  backends, freely nested (`Some((a, b))`, `[(a, b), ..]`,
  `((a, b), [x, ..ys])`). `..rest` binds a fresh tail list
  (native: `devx_<T>_slice` copy). Coverage: all-binding tuple
  patterns and `[..rest]` cover their whole type. Duplicate
  binding names in one arm remain rejected (guard idiom).
- New `DEVX_BLOOD_PARITY.md`: the full Blood→DEVX feature
  inventory (user directive: reverse-engineer and port ALL Blood
  features into DEVX), with porting order by roadmap phase.
- Fixes with regression tests: bare constructor patterns crashed
  the checker (parser stored `name`, backends read `variant`);
  `Option<tuple>`/`Result<tuple>` native codegen — zero-init of
  struct payloads (`o.val = 0` → compound-literal `{0}`), type
  definition order missing tuple deps (hash-seed-flaky builds),
  and a stray `a.val == a.val &&` prefix in result-eq output
  (invalid for struct payloads, wrong for NaN).
- Tests: 123 → 136. `examples/patterns.devx` byte-identical
  across backends.

## 0.4.0 — 2026-12-30 (tuples)

- Language: tuples `(A, B, ...)` on both backends — literals,
  1-tuples `(x,)`, numeric indexes `t.0`, flat let-destructuring
  `let (a, b) = t`, tuple-typed struct fields and fn
  parameters/returns, generic instantiation over tuple types.
  Elements are immutable; a tuple is `Copy` iff all elements
  are. C backend: per-shape `DevxTuple_*` structs with
  clone/eq/fmt helpers and sequenced element materialization.
- Fixes with regression tests: the lexer read `1.0` as a float
  after `.`, breaking chained indexes (`t.1.0`); generic
  inference through tuple parameters bound the type variable
  instead of the concrete element type.
- Tests: 106 → 123. `examples/tuples.devx` byte-identical across
  backends. Known limits: no nested destructuring, no tuple
  `match` patterns, no element assignment.

## 0.3.0 — 2026-12-30 (closures + string builder)

- Language: first-class function values. Lambdas
  (`fn(x: T) -> R => expr` and block bodies) with by-value
  snapshot captures, identical on both backends: written captures
  require `let mut` and persist per closure; non-`Copy` captures
  move; unannotated parameters infer from expected fn types
  (higher-order args, `Option.map`). Named functions as values,
  fn-typed struct fields callable via `obj.field(args)`.
  `stdlib/fnx.devx` (map/filter/fold/repeat over `[i64]`),
  `examples/closures.devx`.
- Strings: `str_join([str]) -> str` builtin, linear-time on both
  backends; `stdlib/strb.devx` `Builder` for accumulation;
  `strx` join/reverse/pad rewritten on the linear primitives.
  Measured (bench/compare_all.py, outputs verified): devx native
  strbuild 0.5055 s → 0.0021 s — the old number was dominated by
  `s[j]` codepoint scans, not concatenation (probes decompose
  builder 0.0014 s / `s = s + x` loop 0.056 s / index-walk
  0.44 s; details in DEVX_BENCHMARKS.md).
- Fix: user functions shadow builtins identically on both
  backends (the interpreter previously let the builtin win).
- Tests: 76 → 106 (22 closure + 8 string-builder tests).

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
