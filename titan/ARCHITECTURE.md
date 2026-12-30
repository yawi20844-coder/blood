# TITAN Architecture

## Overview

TITAN is being built in two phases:

1. **Phase 0 (shipped, 0.1.0):** a Python bootstrap compiler that
   fully defines the language's front end semantics and ships a
   working C backend. This proves the language design end-to-end and
   generates the test corpus the production compiler must match.
2. **Phase 1 (planned):** the production compiler in Rust with a
   custom typed SSA IR and an LLVM backend (M5/M6), plus a later
   native backend gated on differential testing (M13).

The phase-0 code is organized crate-for-crate so the Rust port is a
translation, not a redesign:

```
Python (0.1)              Rust (planned)        Responsibility
------------------------  --------------------  ------------------------------
compiler/src/diag.py      titan_diag            spans, errors, warnings
compiler/src/lexer.py     titan_lexer           tokens, interpolation parts
compiler/src/parser.py    titan_parser/ast      typed AST (dict trees → enums)
compiler/src/checker.py   titan_semantic        types, generics, ownership
compiler/src/interp.py    (test oracle)         reference semantics
compiler/src/cbackend.py  titan_codegen_c       C11 emission (0.1 backend)
compiler/src/cli.py       titan (binary)        driver + import-graph loading
runtime/titan_prelude.h   titan-runtime (C)     allocator, strings, lists
std/*.titan               std (TITAN source)    standard library
```

## Front end

- **Lexer** produces tokens with byte-accurate spans. Keywords are
  contextual: the lexer emits identifiers; the parser matches literal
  values (`fun`, `let`, `match`, …). String literals tokenize into
  literal + interpolation-expression parts.
- **Parser** builds dict-tree AST nodes with `kind`, span fields, and
  later checker stamps (`ty`, `resolved`, `param_tys`, …). Grammar
  highlights: `module` must be first; `pub` visibility on decls;
  parameters carry an ownership mode (`own` default, `ref`,
  `mut ref`); ctor shorthand `.Variant(args)` and bare `.Variant`;
  ranges/slices; record patterns with field pinning (`y: 0`).
- **Checker** does: name resolution with dotted module identities
  (`util.Point`), `pub` visibility enforcement, let-annotation
  resolution (same-module shorthand or imported), Hindley-Milner-style
  inference limited to generic instantiation (types are otherwise
  declared), monomorphization records for generic functions,
  match exhaustiveness (variant sets, wildcard/binding coverage,
  tuple/list/record destructure rules), and the ownership engine:
  non-Copy values move on `own` passes/returns unless the use is a
  borrow (`ref` argument, `.clone()`, Copy-field match binding of
  Copy components); use-after-move and immutable writes are errors.
  `expected`-type threading lets ctor shorthand resolve in tail,
  return, branch, and annotated positions.

## Backends

- **Interpreter** (`interp.py`): reference semantics. Values are
  Python natives plus `RecordVal`/`EnumVal`; `defer` runs LIFO at
  every function exit path; integer division truncates (C semantics).
- **C backend** (`cbackend.py` + `runtime/titan_prelude.h`):
  records/enums become C structs with tagged unions; parametric
  types get generated clone/eq/fmt helpers with forward prototypes
  (types may be mutually recursive through lists); `Option`/`Result`
  are structs with `some`/`ok` flags (zero-payload sides use a dummy
  slot); `defer` compiles to per-function stacks of (fn, ctx) pairs
  where ctx structs hold pointers to captured locals; float printing
  uses shortest-round-trip `%.*g` to match the interpreter byte-for-
  byte. Allocation is malloc-leak in 0.1 (M4 replaces it).
- **Planned typed IR (M5):** SSA form with explicit ownership
  annotations (move/borrow markers) so the verifier can re-check
  memory rules on the IR itself; LLVM emission (M6) consumes it.
  The C backend stays as the differential-testing oracle.

## Testing strategy

- Unit: lexer/parser/checker pass+fail cases (exact diagnostics).
- Differential: interpreter vs C output byte equality on every
  example and native test program (catches backend drift).
- Regression: every bug fix lands with a failing-then-passing test
  (e.g. native `str +=`, single-letter type names, tail-`expected`
  ctor shorthand).
- CI: `.github/workflows/ci.yml` runs the full suite on ubuntu with
  gcc; windows/macOS jobs join at M14.

## Dependency policy

Phase 0 depends only on the Python standard library and a system C
compiler — minimal justified dependencies, all FOSS. The Rust port
will depend on `llvm-sys`/inkwell only for M6, with the C backend
kept dependency-free as a fallback.
