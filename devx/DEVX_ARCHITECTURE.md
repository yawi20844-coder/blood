# DEVX Architecture & Repository Audit

Status: living document. Every claim here is tied to something that
was inspected or measured on 2026-12-30.

## 1. Repository audit (Phase 0 findings)

### 1.1 What the repository actually is

The cloned repository (`yawi20844-coder/blood`, branch base
`a1455781b0fb763f8eb9030d156e5304936ef308` of upstream `dev`) is a
fork of **Blood**, a self-hosting programming language:

| Component | Facts (verified) |
|---|---|
| License | MIT, `Copyright (c) 2026 Anomaly` (`LICENSE`) |
| Implementation language | Blood itself (`compiler/` is a Blood-written compiler) |
| Scale | 6,376 `.blood` files under `compiler/ std/ pkg/ apps/`; ~2.21M lines of `.blood` repo-wide (`wc -l`) |
| Code generation | Native (via Clang/LLVM infrastructure) and WebAssembly |
| Tooling | `blood` CLI: check/test/lint/build/run, LSP, package management |
| Tests | Very large in-tree suites (`*_tests.blood` files throughout) |

Blood's own architecture (from `README.md`, `AGENTS.md`, `compiler/`):
incremental checking with content-addressed caches, ownership
checking with no GC and no lifetime annotations, explicit effects
(`needs`/`fails`), structured concurrency, `@derive` codegen, and
bundled libraries for UI/SQL/HTTP/etc.

### 1.2 Environment constraints (verified 2026-12-30)

| Tool | Needed for | Available here? |
|---|---|---|
| `blood` binary | running/building Blood | **No** (not installed) |
| Clang 16+ | Blood on Linux x86-64 (per `README.md` table) | **No** (`gcc` 12.2.0 present instead) |
| Rust / Cargo | a Rust bootstrap compiler | **No** |
| Go | a Go bootstrap compiler | **No** |
| Python 3.11.2 | bootstrap host | Yes |
| Node 22 | — | Yes |
| CPU | — | Intel Xeon @ 2.60 GHz, 2 cores, ~4 GB RAM (sandbox) |

Consequences, honestly stated:

1. **The Blood baseline cannot be built or benchmarked in this
   environment.** Blood's Linux build requires Clang 16+; only GCC
   is present. Any Blood-vs-DEVX benchmark number produced here
   would be fabricated, so `DEVX_BENCHMARKS.md` records Blood as
   *blocked*, with the exact remediation (install Clang 16+ or a
   Blood release archive, then run the same workloads).
2. **A Rust bootstrap compiler is not buildable here** (no rustc).
   The v0.1 bootstrap is therefore written in Python 3 (stdlib
   only, zero dependencies). This is a deliberate, documented
   Phase-1 decision, not a claim that Python is the final host.
   Migration to Rust (the directive's preferred self-hosting host)
   is Phase 8 work and is blocked only on toolchain availability,
   not on design: the bootstrap is structured so the lexer, parser,
   checker and backends are separate modules with no Python-specific
   semantics leaking into the language definition.
3. **LLVM is not available** (no clang/llvm-config). The production
   backend in v0.1 therefore targets **C** (compiled by `gcc` /
   `clang` when present). This satisfies the *identical semantics,
   independent IR* requirement with the tools that exist, and is a
   documented stand-in until Phase 5 (LLVM). The native backend
   type-checks its supported subset and *rejects* unsupported
   constructs with a clear error — it never silently miscompiles.

### 1.3 What is inherited, what is not

* **Inherited:** nothing is copied from Blood source code. DEVX in
  `devx/` is new, clean-room code (informed by studying Blood's
  public documentation and architecture, as the directive's
  research section requires).
* **Preserved:** the entire upstream tree is untouched — all MIT
  notices, `THIRD-PARTY-NOTICES.md`, and upstream files remain
  exactly as cloned. DEVX lives in its own `devx/` directory and
  does not patch, fork, or rebrand Blood.
* **Previous experiment:** `aegis/` (v0.1 interpreter prototype
  from an earlier session) is kept intact. Its 29 tests pass and
  serve as this environment's verified baseline. DEVX supersedes
  it as the serious compiler project; Aegis remains a reference
  prototype (notably its dynamic-safety error messages influenced
  DEVX's diagnostic style).
* **Migration strategy:** none needed — DEVX is additive. If DEVX
  later absorbs Blood components (e.g. a port of a stdlib module),
  each port will be recorded here with license attribution.

### 1.4 Baseline (Phase 0 exit criteria)

| Item | Result |
|---|---|
| Existing tests run | `aegis`: 29/29 pass |
| Blood build | Blocked (no Clang 16+ in sandbox) — recorded, not faked |
| Performance baseline | Recorded in `DEVX_BENCHMARKS.md` (Python reference, gcc-native reference) |

## 2. DEVX target architecture

```
                ┌─────────────┐
  .devx source  │   Lexer     │ -> tokens (with spans)
                └──────┬──────┘
                ┌──────▼──────┐
                │   Parser    │ -> AST (decls: module/const/type/enum/fn)
                └──────┬──────┘
                ┌──────▼──────┐
                │  Checker    │ -> typed AST (node["ty"] annotations)
                │  - types &  │    exhaustive match, immutability,
                │    inference│    ownership (move/borrow), generics
                └──────┬──────┘
              ┌────────┴────────┐
       ┌──────▼──────┐   ┌──────▼──────┐
       │ Dev backend │   │Prod backend │
       │ Interpreter │   │ C emitter   │
       │ (fast iter.)│   │ -> gcc/clang│
       └─────────────┘   └─────────────┘
```

Design decisions and their justification:

1. **Independent IR = the typed AST.** Backends consume the checked,
   annotated AST only. No backend sees syntax or performs name
   resolution. This is the contract that lets Phase 5 replace the C
   emitter with an LLVM emitter without touching the front end.
2. **Dual backend with conformance tests.** The interpreter is the
   *development backend* (instant startup, debugger-friendly). The
   C emitter is the *production backend* (native execution). Every
   example program is run through both and stdout must match
   byte-for-byte (`tests/test_cbackend.py`).
3. **Static safety is the product.** Immutability-by-default,
   move/borrow ownership without lifetime annotations, exhaustive
   matching, null-safety via `Option`/`Result`, bounds-checked
   indexing and division — all enforced by the checker or by
   runtime helpers in generated code. There is no `unsafe` in v0.1;
   when it arrives it will be an explicit, auditable block type.
4. **Generics by monomorphization.** Generic functions are checked
   and instantiated per concrete type argument set (checker memoizes
   instantiations; the C backend emits one specialized function per
   instantiation). This matches the interpreter's dynamic execution
   exactly and avoids a runtime type-erasure layer.
5. **Incremental compilation (Phase 4 groundwork).** v0.1 already
   structures checking per-function with memoizable instantiations.
   The persistent cache, daemon, and fine-grained dependency graph
   are Phase 4; the module/file boundaries needed for them (one
   `module` per file, symbol tables per file) are in the grammar
   from day one.
6. **No networking in tooling.** `devx-pkg` v0.1 is local-path-only.
   Nothing in DEVX phones home; the compiler works fully offline.

## 3. Component map (as implemented in v0.1)

| File | Responsibility |
|---|---|
| `src/diag.py` | `DevxError` with source spans; warning collection |
| `src/lexer.py` | Tokenizer (comments, strings with `${}` parts, ranges, operators) |
| `src/typesys.py` | Type representation, substitution, unification, `Copy` classification |
| `src/parser.py` | Recursive-descent parser → AST dicts |
| `src/checker.py` | Name resolution, type checking/inference, ownership, exhaustiveness |
| `src/interpreter.py` | Development backend: tree-walking evaluator |
| `src/cbackend.py` | Production backend: typed AST → C → native binary |
| `src/cli.py` | `devxc` driver: `run`, `check`, `build --emit-c`, shebang execution |
| `src/tools.py` | `devx-build` (toml project builds), `devx-pkg` (local packages), `devx-fmt` |
| `stdlib/` | In-language standard library (`.devx` sources) |
| `bench/` | Reproducible benchmark harnesses + recorded results |

## 4. Known architectural limitations (v0.1, tracked in DEVX_STATUS.md)

* Generated C leaks memory (no allocator/ownership runtime yet) —
  correctness first; arena/region allocation is Phase 3.
* Native string case-mapping is ASCII-only in the C backend (the
  interpreter is Unicode-correct). Conformance tests use ASCII;
  the limitation is documented in the spec, not hidden.
* Recursion depth is capped in the interpreter; the native backend
  relies on the OS stack (documented).
* Closures with captures, async, traits, and modules with
  namespaces are designed in `DEVX_LANGUAGE_SPEC.md` but are
  later-phase work — the checker rejects them with clear errors
  rather than miscompiling.
