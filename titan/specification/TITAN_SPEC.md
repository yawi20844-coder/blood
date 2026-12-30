# TITAN Language Specification — 0.1.0 subset

This document specifies the language **as implemented in TITAN
0.1.0** (bootstrap). Sections describing later milestones are marked
*Planned* and are not implemented. Syntax/semantics may change in
0.x; they freeze at 1.0 (ROADMAP gates).

## 1. Program structure

A source file is a sequence of top-level declarations. It may begin
with exactly one `module a.b.c` declaration (dotted identifiers).
`import a.b` statements load other files (auto-resolved by the CLI:
sibling `a/b.titan`, ancestors, `a/b/main.titan`, then the flat
stdlib directory). Visibility is private by default; `pub` exports.

Top-level declarations:

```
pub? record Name { fname: Type (= default)?, ... }
pub? enum   Name { Variant | Variant(Type, ...), ... }
pub? const  NAME: Type = const-expr
pub? fun    name<TypeParams?>(params) -> Type (=> expr | block)
```

Entry point: a `fun main(...)` in any loaded module; `-> void` or
`-> i64` (the integer becomes the process exit code).

## 2. Types

`i64`, `f64`, `bool`, `str`, `void`, named types (records/enums,
same-module shorthand or `mod.Type`), `[T]` lists, `(T, U)` tuples,
`Option<T>`, `Result<T, E>`, and function type variables `T` bound by
`<T, U>` on `fun` declarations. Numeric literals: integers are `i64`;
`i64` widens implicitly to `f64` in typed positions (arguments,
returns, annotations, list/tuple elements). Integer division and
remainder truncate toward zero.

## 3. Memory model (0.1)

- Parameters are `own` (default; moves non-Copy values), `ref`
  (shared borrow, read-only), or `mut ref` (exclusive borrow).
  `ref`/`mut ref` arguments **must be plain variables**.
- `let` bindings are immutable unless `let mut`.
- Non-Copy values (records, enums with payloads, lists, strings,
  tuples containing them) **move** on `own` transfer; use-after-move
  is a compile error. Passing to `ref`, printing, and `.clone()`
  do not move. Matching a non-Copy scrutinee by binding its non-Copy
  components moves it; binding only Copy components does not.
- Allocation: interpreter relies on GC; native code currently
  **leaks** (malloc, never freed). Arena/custom allocators are M4.
  There is no `unsafe` in 0.1.

## 4. Expressions & statements

Literals: ints, floats, `true`/`false`, unit `()`, strings with
`${expr}` interpolation, `[...]` lists, `(a, b)` tuples.
Operators: `+ - * / %`, comparisons, `== !=` (deep equality on
lists/tuples/records/enums/strings), `&& || !`, unary `-`.
String `+` concatenates. Indexing `xs[i]` bounds-checks (runtime
error); slicing `xs[a..b]`, `xs[a..]`, `xs[..b]`, inclusive `a..=b`.
Assignment `= += -= *= /= %=` to variables, record fields, list
indices (mutable `let mut` or `mut ref` required).
Control: `if/else` expressions, `while`, `for x in iterable`
(lists, strings, ranges `a..b` / `a..=b` / `..b` / `a..`), `break`,
`continue`, `return`, blocks `{ ... }` as expressions (tail value),
`defer expr` (runs LIFO at function exit).
Calls: free functions, methods (`recv.m(...)`: user methods declared
as `pub fun TypeName.method(self...)`, builtins below), enum ctor
shorthand `.Variant(args)` / bare `.Variant` (expected-type driven),
qualified `mod.Type.variant(...)` / `Type.variant(...)`.
Record literals `Point { x: 1, y: 2 }` (defaults fill omitted fields).

Builtins: `print(x)`, `len(x)`, `args() -> [str]`, `exit(code)`.
List methods: `push`, `pop -> Option<T>`, `get(i) -> Option<T>`,
`len`, `is_empty`, `clone`. String methods: `len`, `is_empty`,
`upper`, `lower`, `trim`, `chars -> [str]`, `clone`. `Option`:
`unwrap_or`, `is_some`, `is_none`. `Result`: `unwrap_or`, `is_ok`,
`is_err`. Records/enums/lists/tuples: `clone`.

## 5. Pattern matching

`match scrut { pat if guard => expr, ... }` (arms are expressions or
blocks). Patterns: literals, `_`, bindings, `.Variant(subpats)` /
`Type.Variant(...)`, record patterns `Point { x, y: 0, .. }`-style
field patterns (shorthand + pinned), tuple patterns, list patterns
with `[a, b, ..rest]`. Exhaustiveness is checked (variants, integer
ranges are not splittable — use a wildcard arm). Guards are `bool`
expressions evaluated after bindings.

## 6. Generics

Function-level type parameters only in 0.1, monomorphized per
instantiation. Inference from arguments and expected types.

## 7. Stdlib (0.1)

`core` (clamp/abs/min/max i64), `collections` (sum/max/min/contains/
count_gt over `[i64]`, `ref` params), `strings` (repeat/join/
starts_with/ends_with/count_char), `math` (gcd/pow_i/factorial/
isqrt). Import by bare name (`import math`) — resolved from `std/`.

## 8. CLI

`run check build test new lint fmt clean` (+ implicit run; `build`
supports `-o`, `--emit-c`, `--cc`, `-O<level>`). `doc bench add
update debug profile` print their target milestone and exit 2.

## 9. Planned (not implemented)

Traits/typeclasses, closures & first-class functions in the C
backend, generic records/enums, `unsafe`/FFI blocks, async/await +
structured concurrency + threads/atomics, iterators, comptime
evaluation beyond const initializers, GPU/AI APIs, Map/Set, io/fs/
net/time stdlib modules, unicode strings, custom allocators/observers,
LSP/debugger/profiler/package manager. (ROADMAP M4–M15.)
