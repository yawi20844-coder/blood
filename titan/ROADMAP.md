# TITAN Roadmap

Milestones are executed in order (§16 of the TITAN mandate). Status
vocabulary: NOT STARTED / IN PROGRESS / IMPLEMENTED / TESTED /
VERIFIED / PRODUCTION READY. A milestone is only marked complete
when its tests pass in CI.

| # | Milestone | Status | Notes |
|---|---|---|---|
| M1 | Specification + lexer | **TESTED** | `specification/TITAN_SPEC.md`, `compiler/src/lexer.py`, `TestLexer` |
| M2 | Parser + typed AST | **TESTED** | `parser.py` (dict-tree AST with spans + checker stamps), `TestParser` |
| M3 | Semantic analysis + typing | **TESTED** | `checker.py`: inference, generics, exhaustiveness, `TestCheckerPass/Fail` |
| M4 | Ownership/borrowing engine + allocator runtime | **IN PROGRESS** | Checker moves/borrows TESTED; native allocator still leak-only — arena/custom allocators next |
| M5 | Typed IR + verifier | NOT STARTED | Blocked on Rust toolchain; design in `ARCHITECTURE.md` |
| M6 | LLVM backend | NOT STARTED | Needs clang/LLVM; C backend is the 0.1 production path |
| M7 | Native executable | **TESTED** (via C) | gcc-produced binaries; LLVM path pending M6 |
| M8 | Standard library | **IN PROGRESS** | core/collections/strings/math TESTED; io/fs/net/time/sync/async pending |
| M9 | Runtime + concurrency | NOT STARTED | threads/async/channels/atomics all pending |
| M10 | Toolchain (fmt/doc/lint/LSP/pkg) | **IN PROGRESS** | CLI basics TESTED; formatter whitespace-only; doc/pkg/LSP pending |
| M11 | Optimization (beyond -O2) | NOT STARTED | relies on gcc -O2 in 0.1 |
| M12 | GPU/AI (optional tensors/ONNX/CUDA/Vulkan) | NOT STARTED | never mandatory by design |
| M13 | Custom native backend | NOT STARTED | gated on differential testing vs LLVM |
| M14 | Cross-platform (Win/macOS/Wasm/Android/embedded) | NOT STARTED | 0.1 verified on Linux x86-64 only |
| M15 | Security audit + production readiness | NOT STARTED | requires M5–M9 + external review |

## 1.0 gates (§19) — current position

- Spec: IN PROGRESS (0.1 subset specified; full spec grows with M4–M9)
- Stable syntax/semantics: NOT STARTED (0.x may break)
- Production LLVM backend: NOT STARTED
- Validated memory safety: NOT STARTED (checker tested; not audited —
  no claim made)
- Usable stdlib/tools: IN PROGRESS
- CI: IMPLEMENTED (`.github/workflows/ci.yml`, runs the 51-test suite)
- Cross-platform: NOT STARTED
- Security review: NOT STARTED (`SECURITY.md` documents policy)
- Reproducible artifacts: IN PROGRESS (deterministic build from source;
  no signed releases yet)
- Docs: TESTED (this set, kept in sync per milestone)
- Real benchmarks: IMPLEMENTED for TITAN-vs-TITAN; cross-language
  suites (C/C++/Rust/Zig/Go/Swift/Blood) pending toolchains

## Environment note

The current build environment has Python 3.11 + gcc but **no rustc,
cargo, or clang**. Per the mandate ("build a correct smaller version
when the toolchain is missing; never fake completion"), 0.1 ships the
Python bootstrap + C backend. The Rust port (M5/M6) begins as soon as
a Rust + Clang toolchain is available; crate layout is reserved under
`compiler/rust/`.
