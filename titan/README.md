# TITAN

TITAN is a new statically-typed systems programming language, designed
from first principles — its own syntax, type system, memory model,
compiler, runtime, standard library, and toolchain. It is **not** a
clone of Rust, C++, Zig, Go, Swift, or Blood; where those languages
informed design decisions, the choices are documented in
`specification/TITAN_SPEC.md`.

> **Status: 0.1.0 bootstrap (pre-alpha).** TITAN 0.1 is a working
> Python-bootstrap compiler with two backends (interpreter and C via
> gcc). The production plan — Rust compiler with an LLVM backend —
> is documented in `ARCHITECTURE.md`/`ROADMAP.md` and starts once a
> Rust/Clang toolchain is available. Nothing here is production-ready,
> and no performance, safety, or superiority claims are made beyond
> the measured numbers in `BENCHMARKS.md`.

## Quick start

```sh
cd titan
./titan --version          # titan 0.1.0 (bootstrap)
./titan run examples/hello.titan
./titan build examples/fib.titan -o fib && ./fib
./titan test               # runs tests/ if present in cwd
python3 -m unittest discover -s tests -t tests   # full suite (51 tests)
```

Requirements for 0.1: Python 3.11+; `gcc` (or any C11 compiler via
`--cc`/`TITAN_CC`) for native builds.

## Language snapshot

```titan
module app

record Point { x: i64, y: i64 }

enum Shape { Circle(f64), Rect(f64, f64), Point }

fun area(s: Shape) -> f64 {
    match s {
        .Circle(r) => 3.14159 * r * r,
        .Rect(w, h) => w * h,
        .Point => 0.0,
    }
}

fun main() -> void {
    defer print("cleanup")
    let p: Point = Point { x: 3, y: 4 }
    print(p)
    print(area(.Circle(2.0)))
}
```

Highlights (see `specification/TITAN_SPEC.md` for the full 0.1 spec):

- Static typing with inference, generics (`fun id<T>(x: T) -> T`),
  `Option`/`Result`, tuples, lists, records, enums.
- Ownership: parameters are `own` (move), `ref` (shared borrow), or
  `mut ref` (exclusive borrow). Non-`Copy` values move exactly once;
  use-after-move is a compile error.
- Pattern matching with guards and exhaustiveness checking.
- `defer` for deterministic cleanup at scope exit.
- Modules: `module`/`import`/`pub`, files auto-loaded by import graph.

## Repository layout

```
compiler/src     bootstrap compiler (lexer/parser/checker/interpreter/C backend/CLI)
compiler/rust    reserved for the production Rust compiler port (see README there)
runtime/         C runtime prelude emitted into every native binary
std/             standard library written in TITAN (core/collections/strings/math)
examples/        runnable examples (incl. a project/ with titan.toml)
tests/           unittest suite (51 tests; interp==native verified)
benchmarks/      benchmarks/bench.py
specification/   TITAN_SPEC.md
```

## Commands

```
titan run <file.titan> [more.titan] [-- args...]
titan check <file.titan> [more.titan]
titan build <file.titan> [more.titan] -o <prog> [--emit-c file.c] [--cc cc] [-O2]
titan test [file.titan ...] [--filter sub] [--list]
titan new <name> | titan lint <files> | titan fmt <files> | titan clean
titan <file.titan> [args...]      (implicit run)
```

`doc`/`bench`/`add`/`update`/`debug`/`profile` exist as commands that
print the milestone that will implement them (honest stubs, exit 2).

## Documentation

- `specification/TITAN_SPEC.md` — language specification (0.1 subset + planned)
- `ARCHITECTURE.md` — compiler architecture and the Rust/LLVM plan
- `ROADMAP.md` — milestones M1–M15 with honest statuses
- `PROJECT_STATUS.md` — current state, known limitations/bugs
- `CHANGELOG.md`, `BENCHMARKS.md`, `SECURITY.md`, `CONTRIBUTING.md`
