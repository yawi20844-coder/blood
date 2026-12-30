<div align="center">

# DEVX

**A statically-typed, memory-safe, general-purpose programming language — bootstrapped.**

*Immutable by default · Ownership without lifetimes · Exhaustive match · Dual backend (interpreter + native) · No null, no `unsafe` (yet), no GC*

</div>

DEVX is a new language engineered in this repository alongside the
upstream **Blood** project (which remains untouched and unmodified;
see [`DEVX_ARCHITECTURE.md`](DEVX_ARCHITECTURE.md) for the audit and
migration rationale). DEVX v0.1 is a working bootstrap: a Python
front end (lexer → parser → static checker) driving two backends
that share one typed IR — a fast-iteration interpreter and a
native C-emitting production backend — with a conformance suite
proving they agree.

```devx
module main

type Account { owner: str, balance_cents: i64 }

fn Account.withdraw(mut ref acct: Account, amount: i64) -> Result<i64, str> {
    if amount > acct.balance_cents {
        return Result.Err("insufficient funds")
    }
    acct.balance_cents = acct.balance_cents - amount
    Result.Ok(acct.balance_cents)
}

fn main() -> void {
    let mut acct = Account { owner: "Ada", balance_cents: 10000 }
    match acct.withdraw(4000) {
        Result.Ok(bal) => print("new balance $${bal}"),
        Result.Err(why) => print("rejected: ${why}"),
    }
}
```

## Quick start (Linux)

Needs Python 3.11+ and a C compiler (`gcc` or `clang`) for native
builds; the interpreter backend needs only Python.

```sh
cd devx
./install.sh                                  # symlink all devx-* tools into ~/.local/bin

devxc run examples/hello.devx                 # dev backend (interpreter)
devxc build examples/bank.devx -o bank        # prod backend (native)
./bank

devxc check examples/generics.devx            # static check only
devx-build examples/project                   # multi-file project build
devxc run examples/wordcount.devx -- README.md

# Ecosystem tour (stdlib + assertions, identical on both backends):
devxc run examples/ecosystem.devx stdlib/*.devx

# Debug flags (dev backend), test runner, linter, docs, LSP:
devxc run examples/bank.devx --trace
devx-test tests/... (your test_*.devx files, or tests/ by default)
devx-lint examples/bank.devx
devx-doc stdlib/mathx.devx -o API.md
devx-lsp                                     # editor language server
```

Programs run directly via shebang: `#!/usr/bin/env devxc`.

## Safety model

Enforced at compile time (checker) and backed by runtime checks in
generated code — see [`DEVX_SECURITY.md`](DEVX_SECURITY.md) for the
precise guarantee list and the honest non-guarantees (native allocation is
arena-based with no per-value freeing yet; ASCII-only case
mapping in C).

* No null: `Option<T>` / `Result<T,E>` everywhere.
* Immutable by default (`let mut` to mutate — including through
  method calls and `mut ref` parameters).
* Ownership: move at binding/call boundaries, borrow with `ref`,
  copy with `.clone()`; use-after-move is a compile error.
* Exhaustive `match`; bounds-checked indexing; checked division.
* Defined evaluation order: subexpressions run left-to-right on both
  backends (the C backend sequences effectful operands explicitly).
* Built-in `assert` / `assert_eq` / `assert_ne` for tests and
  invariants — identical behavior (message + exit 1) natively.
* No `eval`, no shell, no FFI in v0.1 — capabilities are explicit
  builtins only. Tooling works fully offline.

## Performance (measured, not claimed)

From `bench/bench.py` (Xeon sandbox, gcc -O2; full methodology in
[`DEVX_BENCHMARKS.md`](DEVX_BENCHMARKS.md)):

* `fib(24)`: DEVX native 0.00120 s vs hand-written C 0.00117 s vs
  Python 0.0156 s (DEVX native ≈ C, ~13× Python).
* `devxc check` on a small program: ~0.04 s including Python startup.
* Blood comparison: **blocked** (no Clang 16+ in the sandbox) —
  recorded as such, never estimated.

## Layout

```
devx/
├── devxc / devx-build / devx-pkg / devx-fmt / devx-test / devx-lint / devx-doc / devx-lsp
│                                            # tool launchers
├── install.sh / Makefile
├── src/    lexer, parser, checker, interpreter, C backend, tools, LSP server
├── stdlib/ in-language standard library (collections, strx, sortx, stats, mathx)
├── examples/  hello, bank, lists/strings, generics, wordcount, ecosystem, project/
├── bench/     reproducible benchmarks + results.json
├── tests/     76 tests (checker, interpreter, native conformance, tools, LSP)
├── DEVX_ARCHITECTURE.md   audit of upstream + target architecture
├── DEVX_LANGUAGE_SPEC.md  the language, as implemented in v0.1
├── DEVX_ROADMAP.md        phased plan with exit criteria
├── DEVX_STATUS.md         milestone status (living)
├── DEVX_SECURITY.md       guarantees and non-guarantees
├── DEVX_BENCHMARKS.md     measured numbers + methodology
└── DEVX_CHANGELOG.md
```

## Honest status

v0.1.0 (2026-12-30) completed the audit, language foundations, and
a working dual-backend compiler (Phases 0–2). v0.2.0 (same day) adds
the ecosystem layer: assertions, a seven-module in-language stdlib,
`--trace`/breakpoint debugging, `devx-test`, `devx-lint`, `devx-doc`,
the `devx-lsp` language server, and an offline package registry —
163 automated tests, with the ecosystem demo byte-identical across
backends. It remains a bootstrap —
the compiler itself is Python, the production backend targets C
until LLVM is available (Phase 5), and async/GPU/incremental
compilation are designed but not yet implemented (Phases 3–7;
closures and the linear-time string builder landed in 0.3.0,
tuples in 0.4.0, tuple/list `match` patterns in 0.5.0, and the
arena runtime + scoped `arena {}` blocks in 0.6.0, and modules
(`module`/`import`/`pub`) in 0.7.0).
DEVX_BLOOD_PARITY.md tracks porting every Blood feature into DEVX. Self-hosting is the Phase-8 goal; DEVX does not
claim it today. See [`DEVX_STATUS.md`](DEVX_STATUS.md).

Upstream Blood is MIT-licensed (© 2026 Anomaly) and lives,
unmodified, in the rest of this repository.
