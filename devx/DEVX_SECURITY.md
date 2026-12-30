# DEVX Security Model

Status: v0.1 (bootstrap). This document states what DEVX does and
does not guarantee today. Guarantees without implementations behind
them are explicitly marked as future work.

## Guarantees in v0.1 (enforced and tested)

| Guarantee | Mechanism | Tested by |
|---|---|---|
| No null dereference | There is no null; absence is `Option<T>` / `Result<T,E>` | checker + interpreter tests |
| No out-of-bounds access | Bounds-checked indexing/slicing in both backends (native: `devx_check_index`) | `test_native_index_out_of_bounds` |
| No division-by-zero crash | Checked division/modulo in both backends | `test_native_division_by_zero` |
| No use-after-move / double-move | Ownership analysis in the checker (move at binding/call boundaries; `ref` borrows; `.clone()` copies) | `test_use_after_move`, `test_clone_prevents_move_error` |
| No accidental mutation | Immutable-by-default bindings; `let mut` / `mut` params / `mut ref` params required to mutate (checked statically, including through methods) | `test_immutable_assignment`, `test_mut_ref_requires_mutable` |
| No silent non-exhaustive handling | `match` exhaustiveness is a compile error | `test_non_exhaustive_match` |
| No unchecked `unwrap` | `unwrap()` on `None`/`Err` is a clean, located runtime error — never UB | `test_native_unwrap_none` |
| Type safety | Strong static typing with one widening (i64→f64); operators and calls type-checked | checker tests |
| No code injection surface | No `eval`, no shell execution, no FFI in v0.1. Program I/O is only via explicit builtins (`read_text`, `write_text`, `env`, …) | by construction (no such builtins exist) |
| Offline tooling | `devxc`, `devx-build`, `devx-pkg`, `devx-fmt` make **no network calls**. `devx-pkg` v0.1 is local-path-only | by construction |

## Explicit non-guarantees in v0.1 (tracked limitations)

* **Native backend leaks memory.** Generated C uses `malloc`
  without `free` (arena/ownership reclamation is Phase 3). A
  long-running native DEVX program can grow memory without bound.
  This is a resource-exhaustion caveat, not a memory-safety hole:
  no use-after-free is possible because nothing is freed.
* **Native recursion is unbounded** (OS stack). The interpreter
  caps call depth with a clean error; a native program that
  recurses infinitely will overflow the stack (SIGSEGV from the
  OS), like C. Documented divergence between backends.
* **Compiler input robustness**: the lexer/parser are recursive
  descent over untrusted text. Pathological inputs (deeply nested
  expressions) can hit Python recursion limits — `devxc` raises
  the limit and reports a clean error, but adversarial-input
  fuzzing is Phase 4 work, not done yet.
* **No sandboxing.** A DEVX program can read/write any file the OS
  user can access via the explicit file builtins. There is no
  capability system in v0.1 (Blood has one; DEVX may adopt effects
  in Phase 3 — undecided).
* **Supply chain**: `devx-pkg` copies local directories into
  `vendor/`. There is no signing, no checksum verification, and no
  registry yet (Phase 6). Treat vendored code like any other
  source you copy in.
* **Crypto**: DEVX v0.1 ships no cryptographic primitives. Do not
  roll your own in DEVX programs today; use a reviewed library in
  the host process. (Phase 6 stdlib will prefer audited external
  implementations over new code.)

## Compiler/package-manager attack surface (v0.1)

* `devxc` parses `.devx` files and `devx.toml` — both are treated
  as untrusted input: malformed files produce located errors, and
  the Python implementation avoids `eval`/`exec` on input.
* `devx build` invokes `gcc`/`clang` (from `$DEVX_CC` or `--cc`)
  on a *generated* `.c` file in a temp directory. The C filename
  is tool-generated, never taken from project input. A malicious
  project can still make the *generated C* do anything a C program
  can — that is inherent to compiling code; review before running.
* `devx-pkg add` copies a local directory tree. It skips `.git`
  and `__pycache__` only; it does not execute anything from the
  copied package.

## Reporting

Report vulnerabilities privately to the project maintainers
(preferably with a minimal `.devx` reproducer). Do not publish
exploit details before a fix path exists. There is no bug bounty;
credit will be given in `DEVX_CHANGELOG.md`.
