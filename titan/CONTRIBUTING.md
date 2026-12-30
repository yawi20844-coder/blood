# Contributing to TITAN

## Setup

```sh
cd titan
python3 -m unittest discover -s tests -t tests   # 51 tests
./titan run examples/hello.titan
./titan build examples/fib.titan -o fib && ./fib
```

Requirements: Python 3.11+; gcc (or set `TITAN_CC`) for native tests.
The Rust port (M5) will additionally require rustc/cargo.

## Rules of the road

1. **Tests first.** Every feature/bugfix lands with a test in
   `tests/test_titan.py`. If it touches the C backend, include an
   interp==native byte-equality check.
2. **Never fake completion.** Report IMPLEMENTED vs TESTED vs
   VERIFIED honestly; a stub must say so (see CLI `_NOT_YET` pattern).
3. **Docs stay in sync.** Update `specification/TITAN_SPEC.md`,
   `PROJECT_STATUS.md`, `CHANGELOG.md`, and `ROADMAP.md` in the same
   change as the code.
4. **Benchmarks honestly.** Use `benchmarks/bench.py`; publish raw
   numbers with versions/hardware/methodology; never hide losses.
5. **Small, justified dependencies.** FOSS only; stdlib-only where
   possible (phase 0 has zero third-party deps).
6. **Minimal scope.** No speculative subsystems; milestones in
   `ROADMAP.md` order (don't skip foundations for demos).

## Style

- Python: match the existing dense style in `compiler/src/`; the
  bootstrap intentionally mirrors the planned Rust crate layout.
- TITAN code: `pub` is opt-in (private by default); stdlib read-only
  helpers take `ref` parameters; document move expectations.
