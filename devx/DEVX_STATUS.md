# DEVX Status

Last updated: 2026-12-30 (milestones: Phases 0–2 bootstrap + ecosystem layer v0.2.0 + closures/string builder v0.3.0 + tuples v0.4.0 + patterns v0.5.0 + arena v0.6.0 + modules v0.7.0).

## Phase status

| Phase | Status | Evidence |
|---|---|---|
| 0 Audit | ✅ Complete | `DEVX_ARCHITECTURE.md` §1; baseline Aegis 29/29 |
| 1 Foundations | ✅ Complete | lexer/parser/checker; `DEVX_LANGUAGE_SPEC.md` |
| 2 Working compiler | ✅ Complete (bootstrap scope) | interpreter + C backend; conformance suite |
| 3 Memory & safety | 🔨 In progress | ownership/immutability done; arena runtime + scoped `arena {}` blocks done (v0.6.0); partial/borrow refinement + unsafe/FFI pending |
| 4 Performance | ⬜ Not started | bench harness exists; incremental/parallel pending |
| 5 Production (LLVM) | ⛔ Blocked | no clang/llvm in sandbox |
| 6 Ecosystem | 🔨 In progress | test/lint/doc/LSP/registry/debug + 7-module stdlib done (v0.2.0); closures + string builder + tuples + tuple/list patterns done (v0.3.0–0.5.0); modules done (v0.7.0); async still pending (§13 of spec); full backlog in `DEVX_BLOOD_PARITY.md` |
| 7 Advanced computing | ⬜ Not started | async/GPU designed, not implemented |
| 8 Self-hosting | ⬜ Not started | bootstrap is Python; port is staged work |
| 9 Stabilization | ⬜ Not started | |

## Completed in this milestone

* **Front end**: lexer (spans, interpolation splitting), recursive
  descent parser, typed-AST annotations, static checker (types,
  inference, immutability, ownership, exhaustiveness, generics).
* **Dev backend**: tree-walking interpreter with runtime safety
  checks (`devxc run`, shebang execution).
* **Prod backend**: C emitter → gcc/clang native binaries
  (`devxc build`, `--emit-c`), generated bounds/div-zero/unwrap
  checks, monomorphized generics, per-type clone/eq/fmt helpers.
* **Tools**: `devxc`, `devx-build`, `devx-pkg` (local vendoring +
  offline file registry: publish/search/install), `devx-fmt`,
  `devx-test`, `devx-lint`, `devx-doc`, `devx-lsp`.
* **Stdlib** (in-language, both backends): `mathx` (clamp/factorial/
  gcd/pow/isqrt/sign), `collections` (StrMap/IntSet with
  `Type.new()` constructors), `strx` (join/split/count/reverse/pad),
  `sortx` (sorted/binary search/insert), `stats` (sum/mean/
  variance/stddev/min/max). Demo: `examples/ecosystem.devx`.
* **Assertions**: `assert`/`assert_eq`/`assert_ne` builtins on both
  backends (failure prints values + location, exit 1).
* **Closures (v0.3.0)**: lambdas with by-value snapshot captures on
  both backends (parser → checker capture analysis → interpreter
  closure cells → C fat-closure codegen: per-site capture structs,
  thunks for named fns as values, fn-pointer cast discipline);
  fn-typed struct fields callable via `obj.field(args)`;
  `Option.map` lambdas; `stdlib/fnx.devx` higher-order helpers;
  demo `examples/closures.devx`. 22 conformance/regression tests.
* **String builder (v0.3.0)**: `str_join` builtin, linear-time on
  both backends (C: `DevxSB` into one buffer; interpreter:
  `"".join`); `stdlib/strb.devx` `Builder` (borrowed `to_string`,
  append-after-join works); `strx` join/reverse/pad rewritten on
  the linear primitives. Decomposition of the old 0.5055 s
  strbuild number into builder/concat/indexing costs is recorded
  in `DEVX_BENCHMARKS.md`.
* **Tuples (v0.4.0)**: `(A, B, ...)` types end-to-end — literals,
  1-tuples, numeric indexes, flat let-destructuring, tuple
  struct fields and generalized fn signatures on both backends
  (C: per-shape `DevxTuple_*` structs + clone/eq/fmt helpers).
  Elements immutable; `Copy` iff all elements are. Fixes with
  regression tests: lexer read `1.0` as a float after `.`
  (chained indexes `t.1.0`); generic inference through tuple
  parameters bound the type variable instead of the concrete
  element type. Demo: `examples/tuples.devx`.
* **Patterns (v0.5.0)**: tuple patterns `(a, b)` and list
  patterns (`[]`, `[h, ..t]`, `[..all]`) in `match`, both
  backends, freely nested; coverage refinement for all-binding
  tuples and `[..rest]`. Fixes with regression tests: bare-ctor
  checker crash, `Option<tuple>` zero-init/type-order/result-eq
  native bugs. Demo: `examples/patterns.devx`.
* **Arena (v0.6.0)**: bump-arena C runtime (all allocation routed
  through it, wholesale free at exit) + scoped `arena {}` blocks
  with checker-enforced no-escape rules on both backends. Measured
  peak RSS on a churn loop: ~10 MB vs ~842 MB leaking. Fix with
  regression test: plain-fn ref/mutref args passed by value in C
  (segfault). Demo: `examples/arena.devx`.
* **Debugging (dev backend)**: `devxc run --trace`, `--break <fn>`
  stdin debugger (`c`/`p <var>`/`q`).
* **Language server**: `devx-lsp` — diagnostics on open/change
  (multi-document programs checked together), hover (decl
  signatures + local inferred types), completion, definition.
* **Examples**: hello, bank (struct+enum+Result), lists/strings,
  generics, wordcount CLI, multi-file project.
* **Docs**: architecture/audit, language spec, roadmap, security,
  benchmarks (measured), changelog, README.
* **Benchmarks**: harness + recorded results (interpreter vs
  native vs Python vs C reference; Blood blocked, documented).
* **Bugs found by the ecosystem work and fixed with regression
  tests**: parser matching string *contents* as operators;
  block-tail typing leaking assignment types; assignments now
  return `void`; `Type.new()` associated constructors on the C
  backend; C sibling-expression evaluation order (now sequenced
  left-to-right); empty-list element type not stamped (wrong C
  list constructor emitted); closure capture-write detection
  missing mutating-method and field/index writes; interpreter
  builtin shadowing a user function (backends disagreed); chained
  tuple indexes lexed as floats; tuple-parameter generic
  inference binding the variable instead of the concrete type.

## Verification (2026-12-30)

| Suite | Result |
|---|---|
| `devx/tests` (checker, interpreter, C conformance, tools, LSP) | **123/123 pass** |
| `aegis/tests` (upstream-of-DEVX prototype, untouched) | 29/29 pass |
| Native examples (8 programs incl. ecosystem+stdlib, closures+fnx) | stdout byte-identical to interpreter |
| Evaluation-order regressions (interp. parts, args, operands) | left-to-right on both backends (C temp-materialization fix) |
| Native safety (div-zero, OOB, unwrap) | clean errors, exit 1 |

Run: `python3 -m unittest discover -s tests -t tests` inside `devx/`.

## Known problems (tracked, not hidden)

1. Native backend has no per-value freeing yet: everything lives
   in the bump arena until exit or an `arena {}` rewind (v0.6.0) —
   Phase 3 per-value ownership freeing next.
2. C backend string case mapping is ASCII-only (interpreter is
   Unicode-correct) — documented divergence.
3. JSON builtins are interpreter-only; C backend rejects them at
   compile time with a clear error.
4. Native recursion relies on OS stack (interpreter caps depth).
5. Whole-variable ownership only (no partial moves); `ref` args
   must be plain variables; method values unsupported.
6. No incremental compilation, no parallel checking, no fuzzing
   yet (Phase 4).
7. Blood/Rust/etc. comparisons blocked by missing toolchains
   (Clang 16+, rustc) in the sandbox.
8. LSP position mapping assumes ASCII (UTF-16 code units are not
   converted for non-ASCII sources).
9. `devx-lint` unused-function analysis is name-based (a same-named
   local can mask a truly unused function — false negative only);
   `devx-doc` signatures omit default values.
10. String codepoint indexing `s[j]` scans from the string start
    (O(j) per access), so index-walks are quadratic; accumulate
    with `Builder` and walk with `chars()`. O(1) indexing needs
    length-prefixed strings (future work).
11. Tuples are immutable (v0.4.0): no element assignment and no
    nested let-destructuring (tuple/list `match` patterns landed
    in v0.5.0 and nest freely).
12. Arena blocks (v0.6.0) are conservative: no escapes at all in
    v1 — even `.clone()`d values made inside stay inside; only
    Copy-typed results may be assigned out. Per-value freeing is
    still future work (the arena rewinds whole regions).

13. Modules (v0.7.0) v1 limits: `pub` is enforced on qualified and
    bare resolution, but there is no re-export/`pub use`, no
    glob imports, and methods attach only to structs in their own
    module. `devx-lsp` checks open buffers only (no import
    auto-load). Qualified function-as-value (`let f = util.f`) is
    not supported; call it or bind a same-module alias.

## Next milestone (Phases 3+4; ecosystem follow-ups inline)

Ecosystem follow-ups before/alongside Phase 3: struct/range
patterns are the largest remaining language gap (full list in
DEVX_BLOOD_PARITY.md);
native-backend debug
info (dev-backend debugger only today); `devx-lsp` rename/rename-symbol and
multi-root workspaces.

1. ~~Arena runtime~~ ✅ landed v0.6.0 (bump arena + scoped blocks);
   ownership-driven per-value freeing for lists/strings next.
2. ~~List patterns~~ ✅ landed v0.5.0 (tuple/list patterns).
3. ~~Modules with namespaces/imports~~ ✅ landed v0.7.0
   (`module`/`import`/`pub`, CLI auto-load; LSP still per-file).
4. Incremental `devxc check` cache (per-function, content-hashed)
   with measured speedup on the examples/project.
5. Parser fuzzer harness with seed corpus from `examples/`.
6. Rival benchmark implementations (identical algorithms) once
   toolchains permit; Blood first (needs Clang 16+ install).

Acceptance: new behavior lands with tests; conformance stays
green; `DEVX_BENCHMARKS.md` re-recorded, never edited by hand.
