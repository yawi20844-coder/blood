# DEVX Language Specification

Version 0.1 (bootstrap). Sections describe what `devxc` 0.1
actually implements. Features marked **[Phase N]** are designed but
not implemented; the compiler rejects them with a clear error
rather than miscompiling. The directive's full capability list
(traits, async, GPU, …) is phased in `DEVX_ROADMAP.md`; nothing
below overclaims.

## 1. Lexical structure

* Source files end in `.devx`. A leading `#!` shebang line is a
  comment, enabling direct execution: `#!/usr/bin/env devxc`.
* Comments: `//` to end of line.
* Identifiers: `[A-Za-z_][A-Za-z0-9_]*`. Keywords: `module const
  type enum fn let mut move ref if else while for in loop break
  continue return match true false and or not`.
* Numbers: i64 integers (`42`, `1_000`), f64 floats (`2.5`). No
  suffixes in v0.1.
* Strings: double-quoted, single-line, escapes `\n \t \r \0 \" \\
  \$`. Interpolation `${expr}` embeds any printable expression;
  nested strings inside `${}` are supported. A `$` not followed by
  `{` is literal.
* Operators: `+ - * / % ** == != < <= > >= && || ! = += -= *= /= ..
  ..= => -> , : . ( ) [ ] { } ; |`. Semicolons are optional
  separators.

## 2. Program structure

A file is: optional `module a.b.c` naming the file's namespace
(first statement), then any number of `import` statements and
declarations. Every top-level name has a full dotted identity
(`util.Point`, `util.double`) unique across the program; declaring
the same full name twice is an error. Files with no `module`
declaration live in the root namespace (bare identities).

`import a.b` makes module `a.b` visible: its `pub` declarations
are reachable qualified (`a.b.f(...)`, `a.b.Point`, `a.b.Color.Red`)
or by bare name when unambiguous. Accessing a non-`pub` or
un-imported module member is a checker error; so is a bare name
that only exists (non-`pub`) in another module. The CLI loads
imports automatically: `a.b` resolves to `a/b.devx` (or
`a/b/main.devx`) near the importing file, walking up ancestors,
then the built-in `stdlib/` directory (flat: `std.strb` ->
`stdlib/strb.devx`). Import cycles are safe. A file found via
`import` may omit its `module` declaration (the import path names
it); if it declares a different module, loading fails. The entry
point is the unique bare `fn main` in any loaded file.

Declarations:

```devx
module main

const LIMIT: i64 = 100

type Point { x: f64, y: f64 = 0.0 }          // struct, field defaults allowed

enum Shape {                                  // algebraic data type
    Circle(f64),
    Square(f64),
    Empty,
}

fn dist2(ref p: Point) -> f64 { p.x * p.x + p.y * p.y }
fn Point.scale(mut ref p: Point, k: f64) -> void { p.x = p.x * k }
```

* `const NAME: <basic type> = <literal>` — compile-time constants
  (i64/f64/str/bool literals only).
* Structs: named fields with types and optional defaults.
  Construction requires every non-default field, rejects unknown
  or duplicate fields.
* Enums: variants with positional payload types. Variants with no
  payload are values (`Shape.Empty`); with payloads they are
  constructors (`Shape.Circle(1.0)`).
* Functions: `fn name[<T, ...>](params) [-> Ret] { body }` or
  `=> expr`. Top-level only in v0.1. Methods are functions whose
  name is `Type.method`; the first parameter is the receiver and
  dot-call syntax dispatches on it. Type-qualified calls
  (`Point.scale(p, 2.0)`) also work.

## 3. Types

Basic: `void`, `bool`, `i64`, `f64`, `str`. Composite: `[T]`
(list), `Option<T>`, `Result<T, E>`, named struct/enum types,
`fn(A, B) -> R` (function types; see §12), and tuples
`(A, B, ...)` (below).

Tuples (v0.4): fixed-arity heterogeneous aggregates. Literals
`(1, "x")`, 1-tuples `(x,)`, indexes `t.0`, flat destructuring
`let (a, b) = t`. Elements are immutable (assigning to `t.0` is
an error; build a new tuple instead) and a tuple is `Copy` iff
every element is. Limitations: no nested destructuring (bind
the tuple, then destructure it in a second `let`) and no tuple
patterns in `match` yet.

Rules:

* Strong static typing. The only implicit conversion is widening
  `i64` → `f64` (in annotations, arguments, assignments, operators).
* Locals infer their type from the initializer when unannotated;
  parameters must be annotated. Empty/sticky values (`[]`, `None`,
  `Ok(x)` without context) require an annotation or expected type.
* Generic functions `<T>` infer type arguments from arguments
  (and, if needed, the expected result type), then check and
  monomorphize per instantiation. Generic structs/enums and trait
  bounds are **[Phase 2]**.
* Type variables are ALL-CAPS names declared in `<...>`
  (convention enforced by the parser: `T`, `E`, `ITEM`…).

## 4. Ownership, borrowing, mutation

DEVX is memory-safe without a garbage collector:

* **Copy types**: `bool`, `i64`, `f64` — copied on move contexts.
* **Move types**: `str`, lists, structs, enums, `Option`, `Result`.
  A plain variable of move type *moves* at binding (`let y = x`),
  assignment (`y = x`), owned-parameter call, and struct-field /
  constructor arguments. Using a moved variable is a compile error
  (`use of moved value`). `.clone()` deep-copies lists/structs/
  enums/options/results and does not move.
* **Parameters**: owned by default (move). `ref x` borrows
  read-only; `mut ref x` borrows mutably; `mut x` is owned-mutable.
  `ref` arguments must be plain variables in v0.1.
* **Immutability**: `let` bindings are immutable; `let mut`
  opts in. Assignment, index/field writes, and mutating methods
  (`push`, `pop`, `sort`, `reverse`) through an immutable binding
  are compile-time errors. Loop variables are immutable unless
  `for mut x`.
* Operators and comparisons borrow their operands (no move), as do
  `print`, `len`, field reads, and index reads.
* Partial moves (moving one field out of a struct) are not tracked
  in v0.1 — moves are whole-variable **[Phase 3 refines]**.
* No `unsafe` blocks exist in v0.1 **[Phase 3]**; there are no
  pointers, no FFI, no `eval`, no shellable builtins.
* **Arena regions (v0.6.0)**: `arena { ... }` is a statement whose
  allocations live in a scoped region (native: mark/rewind bump
  arena; interpreter: GC). Escape rules, enforced by the checker
  identically on both backends: no `return`/`break`/`continue`
  crossing the boundary; arena-local heap values may not be stored
  into outer variables/containers nor passed as `ref`/`mut ref`
  arguments; Copy-typed results may be assigned out freely. All
  other native allocation also goes through the arena (freed
  wholesale at exit). Per-value ownership-driven freeing remains
  **[Phase 3]**.

## 5. Expressions and statements

Statements and expressions share one grammar: `if`/`match`/
`loop`/blocks are expressions; a block's value is its last
expression-statement.

* `let [mut] name[: Type] = expr`
* assignment `= += -= *= /=` to variables, fields, indices
  (bounds-checked; the root binding must be mutable)
* `return [expr]`, `break [expr]`, `continue`
* `while cond { }`, `for x in iterable { }` over ranges
  (`a..b`, `a..=b`, either direction), lists, and strings
  (by codepoint). `loop { }` is an expression whose value is the
  `break value`.
* Conditions must be `bool`.

Operators (low→high precedence): assignment; range `.. ..=`;
`or ||`; `and &&`; comparison; additive; multiplicative
(`* / %`); `**` (right-assoc); unary `- ! not`; postfix call/
index/field/method.

Semantics highlights:

* `i64 / i64` truncates toward zero; `%` is the matching remainder.
  Division/modulo by zero is a clean runtime error in both backends.
* `+` concatenates strings and lists; `*` repeats strings/lists by
  an i64 count (negative/oversize is a runtime error).
* Float `%` follows truncated (C `fmod`) remainder adjusted to
  Python-style sign-of-divisor — identical in both backends.
* `**` on two ints requires a non-negative exponent (runtime
  checked, overflow checked in the native backend).
* `and`/`or` short-circuit in both backends (generated code
  evaluates the RHS conditionally).

## 6. Pattern matching

`match scrutinee { pattern [if guard] => value, ... }`, exhaustive:

* Patterns: literals (int/float/str/bool), `_`, bindings,
  `Enum.Variant(sub...)`, `Option.Some(p)`/`Option.None`,
  `Result.Ok(p)`/`Result.Err(p)`, bare variant constructors
  when the scrutinee type is known, tuple patterns `(p, q, ...)`
  (a parenthesized single pattern `(p)` is grouping, `(p,)` is a
  1-tuple), and list patterns `[]`, `[p, q]`, `[h, ..t]`, `[..all]`
  (`..` rest must be last and binds a fresh tail list; `..`/`.._`
  discard it). Patterns nest freely (`Some((a, b))`, `[(a, b), ..]`,
  `((a, b), [x, ..ys])`); duplicate binding names in one arm are
  rejected (use a guard for equality, `(a, b) if a == b`).
* Guards are `bool` expressions evaluated with the pattern's
  bindings in scope. Guarded arms do not count toward
  exhaustiveness coverage.
* Exhaustiveness is checked statically: enums need every variant,
  `bool` needs `true`/`false`, `Option`/`Result` need both cases;
  other types require a `_`/binding arm. Unreachable arms warn.
* At runtime, if guards reject every arm, the program fails with
  a clean "no match arm matched" error (both backends).
* Coverage refinement: a tuple pattern whose sub-patterns all
  cover their element types, and `[..rest]`, cover the whole
  scrutinee type. Struct and range patterns remain **[Phase 6]**.

## 7. Strings and lists

Strings are immutable UTF-8. Methods: `len()` (codepoints),
`upper()`, `lower()`, `trim()`, `split(sep)`, `chars()`,
`contains(s)`, `replace(a, b)`, `startswith(s)`, `endswith(s)`,
`get(i) -> Option<str>`, `repeat(n)`. Indexing yields a
1-codepoint string, bounds-checked. Ranges slice by codepoint.

Lists are homogeneous `[T]`. Methods: `len()`, `push(v)` (mut),
`pop() -> Option<T>` (mut), `get(i) -> Option<T>`, `is_empty()`,
`clone()`, `contains(v)`, `sort()` (mut; numeric/str/bool lists),
`reverse()` (mut). Indexing is bounds-checked; `xs[a..b]` slices.

*Backend note (v0.1):* the interpreter's `upper/lower` are full
Unicode; the C backend's are ASCII-only. Conformance tests use
ASCII. String `len`/indexing/slicing are codepoint-correct in both.

Accumulating with `s = s + piece` is quadratic in copied bytes
(strings are immutable; every `+` copies both operands). Use the
stdlib `Builder` (`std.strb`: `Builder.new()`, `push_str(s)`,
`len()`, `to_string()`) or `str_join` (§9) for linear-time
assembly, and prefer `chars()` iteration over `s[j]` walks:
codepoint indexing scans from the string start, so repeated
`s[j]` access is quadratic.

## 8. Option and Result

`Option<T>`: `Some(v)`, `None`; methods `is_some()`, `is_none()`,
`unwrap_or(d)`, `unwrap()` (clean error on `None`), `map(f)` where
`f` is any function value — named function or lambda (§12); an
unannotated lambda parameter infers from the element type.
`Result<T, E>`: `Ok(v)`, `Err(e)`; methods `is_ok()`, `is_err()`,
`unwrap_or(d)`, `unwrap()` (clean error on `Err`).
Constructors need a known expected type (annotation, parameter,
return position, or match context) except `Option.Some(expr)`
whose element type infers from the argument.

## 9. Built-in functions

`print(...)`, `len(x)`, `str(x)`, `int(x)`, `float(x)`, `abs(x)`,
`min(...)`/`min(list)`, `max(...)`/`max(list)`, `pow(a,b)`,
`sqrt exp log sin cos tan floor ceil round` (f64 in/out;
domain errors are clean), `input([prompt])`, `exit([code])`,
`args() -> [str]`, `env(name[, default])`, `cwd()`,
`read_text(path)`, `read_lines(path)`, `write_text(path, text)`,
`exists(path)`, `list_dir(path)`, `json_parse(text) -> json`
(interpreter only), `json_stringify(x)` (interpreter only).
Assertions (both backends): `assert(cond[, message])`,
`assert_eq(a, b)`, `assert_ne(a, b)` — on failure they print the
values and the source location to stderr and exit with code 1.
`assert_eq`/`assert_ne` require equal types (or both numeric).
`str_join(parts) -> str` joins a `[str]` in linear time on both
backends (the string-builder primitive, §7). A user-defined
function with the same name as a builtin shadows it, identically
on both backends.

There is deliberately no shell execution. A program's capabilities
are exactly: stdout/stdin, files named explicitly, environment
reads, and process exit.

## 10. Dual-backend semantics

Both backends implement this spec identically; the test suite runs
every example on both and compares stdout byte-for-byte. Evaluation
order is defined left-to-right (interpolation parts, call arguments,
binary operands, index parts); the C backend materializes effectful
subexpressions into temporaries because C leaves sibling order
unspecified. Known, documented v0.1 divergences:

| Area | Interpreter (dev) | Native C (prod) |
|---|---|---|
| String case-mapping | Unicode | ASCII only |
| Recursion depth | Capped (clean error) | OS stack (may overflow) |
| Memory | Host-managed | Leaked (no free yet) |
| JSON builtins | Supported | Compile-time error |
| Deep aliasing through owned copies | Shared objects | Value copies (structs), shared list headers |

## 11. Projects and tools

`devx.toml` (flat schema):

```toml
name = "myapp"
entry = "src/main.devx"
sources = ["src/main.devx", "src/util.devx"]
packages = ["somelib"]        # vendored by devx-pkg (local only in v0.1)
```

* `devxc run <files...> [--trace] [--break <fn>] [-- args]` — dev
  backend; `--trace` prints a call/return trace, `--break <fn>`
  (repeatable) starts an stdin debugger (c / p <var> / q) at function
  entry. Dev backend only.
* `devxc check <files...>` — parse + static check.
* `devxc build <files...> -o <prog> [--emit-c <file.c>] [-O<0..2>] [--cc <compiler>]`
  — production backend via C (`$DEVX_CC` or `gcc`).
* `devxc <file.devx> [args]` — implicit run (shebang execution).
* `devx-build <dir> [-o out]` — build a `devx.toml` project.
* `devx-pkg init|add|list` — local packages in `vendor/`; no network.
* `devx-pkg publish <path>|search <term>|registry|install <name>[@<ver>]`
  — offline file registry (`$DEVX_REGISTRY` or `~/.devx/registry`).
* `devx-fmt [-w|--check] <file>` — indentation formatter.
* `devx-test <files...> [--filter <substr>] [--list]` — runs
  `fn test_*()` functions (fresh interpreter state per test).
* `devx-lint <files...> [--deny-warnings]` — warnings: unused
  variables/parameters/functions, unnecessary `mut`, naming
  conventions, missing return annotations, TODO/FIXME comments.
* `devx-doc <files...> [-o <file.md>]` — Markdown API docs from
  declarations plus `//` comments above them (signatures omit
  default values).
* `devx-lsp` — language server (stdio JSON-RPC): diagnostics on
  open/change, hover, completion, definition. Open documents are
  checked together as one program.

## 12. Closures and function values

`fn(A, B) -> R` is a first-class type. Values are named functions
and lambdas:

* Expression body: `fn(x: i64) -> i64 => x + 1`
* Block body: `fn(x: i64) -> i64 { x + 1 }` (tail expression or
  `return`)

Lambda parameter types may be omitted when an expected function
type is known (higher-order argument, `Option.map`, annotated
binding); the return type may be omitted for expression bodies.
Parameters may be `mut`; `ref`/`mut ref` parameters and defaults
are not allowed on lambdas.

**Captures are by-value snapshots** taken when the lambda is
created: later writes to a captured outer variable do not affect
existing closures. A capture written through the closure
(assignment, field/index write, or mutating method call) must
come from a `let mut` outer binding, and its writes persist
across calls of that closure (counter factories). Capturing a
non-`Copy` value (everything except `bool`/`i64`/`f64`) moves it
out of the enclosing scope. Inner shadow bindings are not
captures, and loop iterations capture per-iteration snapshots.

Named functions can be used as values wherever a fn type is
expected, and fn values can be stored in structs/lists, returned,
and called through variables or struct fields (`g.greet(x)`).
`stdlib/fnx.devx` provides `map_i64`/`filter_i64`/`fold_i64`/
`repeat_apply` over `[i64]`. Recursive lambdas are not supported
(a `let` binding is not in scope inside its own initializer); use
a named function.

## 13. Designed but not implemented (roadmap markers)

Traits/interfaces, generic
structs, modules with namespaces and imports, async/await and
structured concurrency, atomics/channels, SIMD intrinsics, GPU
kernels (CUDA/Vulkan/WebGPU/SPIR-V), reflection, refinement/
linear types, effects, `unsafe` blocks, FFI, Wasm targets,
incremental compilation daemon, LSP/debugger, package registry
with signing, self-hosting. Each item names its phase in
`DEVX_ROADMAP.md`; the compiler rejects them today.
