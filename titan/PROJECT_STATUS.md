# TITAN Project Status

Last updated: 2026-12-30 (0.1.0 bootstrap release).

Status vocabulary: NOT STARTED / IN PROGRESS / IMPLEMENTED / TESTED /
VERIFIED / PRODUCTION READY. "Implemented" without testing is never
reported as verified.

## Current state

| Component | Status | Evidence |
|---|---|---|
| Lexer | TESTED | tests `TestLexer` (4) |
| Parser (typed AST as dict trees) | TESTED | `TestParser` (4) |
| Semantic checker (types, inference, generics) | TESTED | `TestCheckerPass/Fail` (15) |
| Ownership/moves (own/ref/mut ref, use-after-move) | TESTED | checker tests + interp/native runs |
| Interpreter backend | TESTED | `TestInterp` (13) |
| C backend (gcc) | TESTED | `TestNative` (5) incl. interp==native byte-identical on all examples |
| CLI (run/check/build/test/new/lint/fmt/clean) | TESTED | `TestCLI` (8) |
| Modules (module/import/pub, auto-load) | TESTED | checker + integration tests |
| Stdlib `core`/`collections`/`strings`/`math` | TESTED | `TestStdlib` (2) + native run |
| Runtime prelude (C) | TESTED | every native test links it |
| Benchmarks | TESTED (measured) | `BENCHMARKS.md` (this machine) |
| Rust compiler port | NOT STARTED | no rustc in environment; layout reserved (`compiler/rust/`) |
| LLVM backend + typed SSA IR | NOT STARTED | blocked on clang/rustc availability |
| Native codegen backend | NOT STARTED | M13 per roadmap |
| Async/concurrency, GPU/AI, FFI `unsafe`, LSP/debugger/profiler, package manager | NOT STARTED | roadmap M9–M12 |

Test suite: **51 tests, all passing** (`python3 -m unittest discover
-s tests -t tests`). Verified 2026-12-30 on gcc 12.2.0 / Python 3.11.2.

## Known limitations (0.1)

1. **Memory model in native code is leak-only.** The C runtime never
   frees (malloc-only); there is no arena/custom allocator yet (M4).
   The checker enforces ownership/moves statically, but heap values
   are not reclaimed. Interpreted code relies on Python GC.
2. **No closures / first-class functions in the C backend** (checker
   accepts some shapes; backend rejects fn values with a clear error).
3. **`defer` supports plain calls and `print` of variables/string
   interpolations** in the C backend; other shapes are rejected at
   compile time with an explanatory error (interpreter is general).
4. **Static recursion depth in native code is capped by the C stack**
   (same as C); the interpreter has a Python recursion path.
5. **Strings are byte strings in C** (ASCII-parity case mapping in the
   prelude); full Unicode handling is a later milestone.
6. **`titan fmt` is whitespace normalization only** (full formatter is
   M10); `titan clean` removes top-level build artifacts only.
7. Generic types are monomorphized per instantiation; there are no
   generic records/enums yet (functions only).
8. No `unsafe`, no FFI, no async, no threads in 0.1 — by design; see
   ROADMAP. Nothing in 0.1 should be described as memory-safe in the
   formal sense; the ownership checker is tested, not audited (§5 of
   the mandate: no safety claim until independently reviewed).

## Performance snapshot (measured, this machine)

fib(24): interp 1.497s vs native 0.0014s (~1068×); loopsum ~3900×;
listpush ~554×; strbuild ~20×. Full data/methodology in
`BENCHMARKS.md`. These compare TITAN's own two backends only — no
cross-language superiority is claimed.

## Next steps

1. M4: allocator runtime (arena + custom allocator trait) replacing
   leak-only policy, with RSS benchmarks.
2. M5/M6 groundwork when toolchain lands: typed SSA IR design doc +
   Rust port of lexer/parser (crate layout already reserved).
3. M8: grow stdlib (io/fs/time/sync/async stubs→real), Map/Set.
4. M10: real formatter, `doc`, LSP.
