# DEVX Development Roadmap

Phases follow the master directive (§24). A phase is done only
with working implementations and passing tests — never by
documentation alone. Current status is maintained in
`DEVX_STATUS.md`.

## Phase 0 — Repository audit ✅ (2026-12-30)

- [x] Audited upstream Blood (architecture, license MIT © Anomaly,
  6,376 `.blood` files, self-hosting compiler).
- [x] Established environment constraints: no `blood`, no Clang 16+,
  no Rust/Go; gcc 12.2 + Python 3.11 available.
- [x] Baseline: Aegis prototype tests 29/29; Blood build blocked
  (documented, with remediation).
- [x] Migration decision: DEVX is additive (`devx/`), clean-room,
  upstream untouched. See `DEVX_ARCHITECTURE.md`.

## Phase 1 — Language foundations ✅ (2026-12-30)

- [x] `DEVX_LANGUAGE_SPEC.md` (v0.1, implemented subset marked).
- [x] Lexer with spans, recursive-descent parser, AST.
- [x] Diagnostics with file/line/col; unreachable-arm warnings.
- [x] Static type system: strong typing, local inference, numeric
  widening, generics with inference + monomorphization.

## Phase 2 — Working compiler ✅ (2026-12-30, bootstrap scope)

- [x] Semantic analysis (checker above) + typed AST = backend IR.
- [x] Dev backend: interpreter (`devxc run`).
- [x] Prod backend: C emitter → native executables (`devxc build`).
- [x] Backend conformance tests (stdout byte-identical, 6 programs).
- [x] Executable output with runtime safety checks.
- Not yet: LLVM backend (Phase 5). Landed since: closures (0.3.0),
  tuples (0.4.0), tuple/list patterns (0.5.0). Full Blood-feature
  backlog: `DEVX_BLOOD_PARITY.md`.

## Phase 3 — Memory and safety (in progress, design complete)

- [x] Ownership: move at boundaries, `ref`/`mut ref` borrows,
  use-after-move errors (whole-variable granularity).
- [x] Immutability-by-default, exhaustive match, null-safety.
- [x] Region/arena allocation in the native runtime (v0.6.0:
      bump arena replaces leaking malloc; scoped `arena {}`
      blocks with checker escape rules).
- [ ] Partial/borrow tracking refinement; ownership-driven
      per-value freeing on top of the arena.
- [ ] `unsafe` blocks (explicit, auditable) + safe FFI design.
- [ ] Resource management (`defer`-style / RAII types).

## Phase 4 — Performance

- [ ] Incremental compilation: per-function dependency graph,
      content-addressed cache, persistent daemon.
- [ ] Parallel module checking/codegen (work-stealing scheduler).
- [ ] Parser/checker fuzzing (libFuzzer-style harness + seeds).
- [ ] Rival benchmark implementations (C++/Rust/Go/Zig) with
      identical algorithms; Blood once Clang 16+ exists.
- [ ] Adaptive build modes (dev/balanced/max) with measured gates.

## Phase 5 — Production compilation

- [ ] LLVM backend (demands clang/llvm in PATH; currently blocked
      in sandbox). C backend remains the portable fallback.
- [ ] Debug info (DWARF), LTO wiring, cross targets (arm64, Wasm).

## Phase 6 — Ecosystem

- [x] `devx-build` (devx.toml), `devx-pkg` (local vendoring),
      `devx-fmt` (indentation formatter).
- [ ] Stdlib growth: collections (Map/Set), text algorithms,
      time, logging, tested crypto via audited external code.
- [x] Modules with namespaces/imports (`module`/`import`/`pub`,
      v0.7.0); package registry with checksums/signing
      (offline-first mirror design) still pending.
- [ ] `devx-lsp`, `devx-debug`, `devx-test`, `devx-bench`,
      `devx-doc`, `devx-lint` as real tools (not stubs).

## Phase 7 — Advanced computing

- [ ] Async/await + structured concurrency (scoped tasks,
      channels, cancellation), data-race-free by construction.
- [ ] SIMD intrinsics via the C/LLVM backend; tensor types for AI
      (design informed by the Aegis prototype).
- [ ] GPU: only with a real, tested path (Vulkan compute or
      WebGPU first); no theoretical claims.

## Phase 8 — Self-hosting

- [ ] Port devxc front end to DEVX itself (staged: lexer/parser
      first), bootstrap with the Python devxc, verify fixed point
      (byte-identical stage-2/stage-3 outputs or documented diff).
- [ ] Reproducible bootstrap script; Rust bootstrap is an
      alternative host once a Rust toolchain exists (recorded as
      decision point, not dogma).

## Phase 9 — Stabilization

- [ ] Security audit of compiler/pkg attack surface.
- [ ] Compatibility test matrix (Linux x86-64/arm64, macOS, Windows
      experimental), release engineering, signed artifacts.

## Research log (directive §22 format, abbreviated)

| Idea | Status |
|---|---|
| Monomorphization-only generics (no runtime type erasure in prod backend) | **Adopted v0.1** — simple, matches interpreter semantics exactly; cost: code size per instantiation (measure in Phase 4). |
| Typed AST as the sole IR contract between front end and backends | **Adopted v0.1** — backends never resolve names; LLVM backend becomes additive. |
| C as bootstrap production backend before LLVM | **Adopted v0.1** (toolchain reality); exit criterion: LLVM available + conformance suite green on both. |
| Whole-variable ownership (no partial moves) | **Adopted v0.1**, revisit Phase 3 with borrow-checker refinement. |
| Effects system (à la Blood `needs`) | **Deferred** — promising, but ownership+types first; revisit after Phase 3. |
| GPU compute abstraction | **Rejected for now** — no testable path in sandbox; revisit Phase 7 with Vulkan/WebGPU. |
