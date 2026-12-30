# The Aegis Language Reference

Aegis is a safe, AI-friendly language for Linux. This document
describes the language as implemented by the v0.1 interpreter.

## Basics

* Files end in `.aegis`. A `#!/usr/bin/env aegis` first line is a
  comment, so programs can be executed directly.
* Comments start with `#` or `//` and run to end of line.
* Semicolons are optional separators.
* There is **no null**. Absence is `Option` (`None` / `Some(v)`).
* There are no imports in v0.1: every program is one file plus the
  builtins below. (Modules are on the roadmap.)

## Variables and mutation

Variables are immutable unless declared `mut`:

```aegis
let x = 5            # immutable: x = 6 is an error
let mut total = 0    # mutable: total = total + 1 works
let y: float = 3     # annotation; ints widen to float (3.0)
```

Assignment works on variables, indices (`xs[0] = v`) and fields
(`p.x = v`), plus compound forms (`+=`, `-=`, `*=`, `/=`). Mutating
an immutable binding — directly or through a method like
`xs.push(v)` — is an error that names the variable.

## Types

Built-in types: `int`, `float`, `str`, `bool`, `list` (`[T]` also
accepted as an annotation), `tensor`, `Option<T>`, unit `()`, and
user-defined `struct`/`enum` types. Annotations are checked when a
value is bound; the only conversion is `int` → `float`.

```aegis
let xs = [1, 2, 3]                 # list[int] at runtime
let name: str = "Ada"
let maybe = Some(42)               # Option[int]
let nothing: Option[int] = None    # explicit absence
```

## Functions

```aegis
fn add(a: int, b: int) -> int {
    a + b                          # block tail is the return value
}

fn square(x: int) -> int => x * x  # single-expression form

fn greet(name: str = "world") -> str {   # parameter defaults
    "Hello, ${name}!"
}

fn bump(mut n: int) -> int { n = n + 1; n }  # mut parameter
```

Parameters are immutable unless marked `mut` (writable) or `move`
(consumed; the ownership marker for the future borrow checker).
Lambdas are first-class values: `fn(x) => x * 2`, also with a block
body `fn(x) { x + 1 }`. Calling with the wrong number of arguments
is an error. Recursion depth is capped (clean error, no crash).

## Structs and methods

```aegis
type Point {
    x: f64,
    y: f64 = 0.0,        # field defaults allowed
}

fn Point.scale(mut p: Point, k: f64) -> Point {
    p.x = p.x * k
    p.y = p.y * k
    p
}

let p = Point { x: 3.0 }          # y defaults to 0.0
let q = p.scale(2.0)              # method call
print(q.x)                        # 6.0
```

Constructing a struct with an unknown field, a duplicate field, or a
missing field without a default is an error. Methods are functions
whose first parameter is the receiver (`fn Point.scale(p, ...)`),
called with dot syntax. `Type.method(value)` also works.

## Enums and Option

```aegis
enum Shape {
    Circle(radius: f64),
    Square(side: f64),
    Empty,
}

let s = Shape.Circle(2.0)
```

Variants with payloads are constructors; variants without are
values. The variant must be written with its type
(`Shape.Circle(...)`) — bare `.Circle` is rejected so types are
never guessed. `Option` works the same way: `Some(v)`, `None`,
with methods `unwrap_or(d)`, `unwrap()` (errors on `None`),
`is_some()`, `is_none()`, `map(f)`.

## Control flow

`if`, `match`, blocks and `loop` are expressions; a block's value is
its last statement's value (or `()`).

```aegis
let label = if score >= 90 { "A" } else if score >= 80 { "B" } else { "C" }

for i in 0..10 { ... }        # ranges: a..b excludes b, a..=b includes it
for x in xs { ... }           # lists, strings (chars), tensors (rows), dict keys
for i in 1..=n { ... }
while count < 10 { ... }

let r = loop {                 # loop is an expression via break value
    total = total + 1
    if total >= 3 { break total }
}
```

`break` may carry a value (the loop's result); `continue` restarts
the iteration. `break`/`continue` outside a loop and `return`
outside a function are parse errors. Conditions **must be bool** —
`if 1 { }` is an error.

## Pattern matching

`match` is exhaustive. Patterns: literals, `_` (anything), a name
(binds the value), `Some(p)` / `None`, `Type.Variant(p, ...)`, and
list patterns `[a, b]`.

```aegis
let text = match result {
    Shape.Circle(r) => "circle radius ${r}",
    Shape.Square(s) => "square side ${s}",
    Shape.Empty     => "nothing",
}

let first = match xs {
    [head, _] => head,
    _         => -1,
}
```

If no arm matches, that is a runtime error telling you to add a
catch-all — never a silent wrong answer.

## Operators

| Precedence (low→high) | Operators |
|---|---|
| assignment | `=  +=  -=  *=  /=` |
| range | `..  ..=` |
| logic or | `or  \|\|` |
| logic and | `and  &&` |
| comparison | `==  !=  <  <=  >  >=` |
| additive | `+  -` |
| multiplicative | `*  /  %  @` (matmul) |
| power | `**` (right-associative) |
| unary | `-  !  not` |
| postfix | call, index, field/method |

Semantics:

* `+` on numbers, strings (concatenation), lists (new list), tensors.
* int/int division yields `float`; `%` is modulo. Division (or
  modulo) by zero is an error. Float `*`/`+` are never fused.
* Comparisons work on numbers and strings; mixed-type comparison
  other than int/float equality is an error.
* `and`/`or` short-circuit and require bools.

## Strings

Double-quoted, with escapes `\n`, `\t`, `\r`, `\"`, `\\`, `\$`.
Interpolation uses `${expr}`; a `$` not followed by `{` is literal.

```aegis
let msg = "user ${user.name} scored ${score * 2} (cost: $5)"
```

String methods: `len()`, `upper()`, `lower()`, `trim()`,
`split(sep)`, `chars()`, `contains(s)`, `replace(a, b)`,
`startswith(s)`, `endswith(s)`, `get(i)` (→ Option), `repeat(n)`.
Indexing a string yields a 1-character string, bounds-checked.

## Lists

```aegis
let mut xs = [3, 1, 2]
xs.push(4)                 # mutation requires `let mut`
xs.sort()                  # numbers or strings, homogeneous lists only
print(xs.len())            # 4
print(xs.map(fn(x) => x * 10))
print(xs.filter(fn(x) => x > 1))
print(xs.reduce(fn(acc, x) => acc + x, 0))
print(xs.get(99))          # None — safe lookup
print(xs[1..3])            # slice [1, 2]
```

Methods: `len`, `push`, `insert`, `pop`, `get`, `map`, `filter`,
`reduce`, `sum`, `contains`, `join(sep)`, `clone`, `sort`,
`reverse`, `slice(a, b)`, `is_empty`. Assignment `xs[i] = v` is
bounds-checked and requires a mutable binding.

## Tensors and AI

Tensors are immutable, shape-checked blocks of `float`s (1–3 dims).
Operations return new tensors; rebind a `let mut` variable to update.

```aegis
let a = tensor([[1.0, 2.0], [3.0, 4.0]])
let b = zeros(2, 3)          # or zeros([2, 3])
let c = ones(3)
let d = eye(2)
let e = randn([2, 2], 42)    # seeded: fully reproducible

let m = a @ b                # matmul, shapes checked
let t = a.transpose()
let s = (a + 1.0) * 2.0      # broadcasting with scalars and rows
let p = tensor([1.0, 9.0, 2.0]).softmax()
print(p.shape())             # [3]
print(a.to_list())           # [[1.0, 2.0], [3.0, 4.0]]
```

Tensor methods: `shape()`, `matmul(o)`, `transpose()`, `relu()`,
`sigmoid()`, `tanh()`, `softmax()` (last axis, numerically stable),
`sum()`, `mean()`, `max()`, `min()`, `argmax()` (flat index),
`to_list()`, `clone()`. Operators `+ - * /` are elementwise with
broadcasting; `@` is matmul (1-D·1-D gives a scalar dot product).
Indexing reduces an axis: `t[0]` is a row (2-D) or a float (1-D),
bounds-checked. Iterating a tensor yields rows (2-D) or scalars
(1-D).

Global AI helpers: `argmax(xs)`, `one_hot(i, n)`,
`tensor(x)`, `zeros`, `ones`, `eye`, `randn(shape, seed)`.

See `examples/neural_linreg.aegis` and
`examples/softmax_classifier.aegis` for complete training loops.

## Built-in functions

| Function | Description |
|---|---|
| `print(...)` | Print values separated by spaces |
| `len(x)` | Length of list/str/dict/tensor |
| `range(a)` / `range(a, b)` | Integer range value |
| `str(x)`, `int(x)`, `float(x)` | Conversions (errors are clean, named) |
| `abs`, `sqrt`, `exp`, `log`, `sin`, `cos`, `tan`, `floor`, `ceil`, `round` | Math (domain errors are clean) |
| `min`, `max`, `pow` | Numeric helpers |
| `input(prompt?)` | Read a line from stdin |
| `exit(code?)` | Exit the process |
| `read_text(path)`, `read_lines(path)` | Read a UTF-8 file |
| `write_text(path, text)` | Write a UTF-8 file |
| `exists(path)`, `list_dir(path)` | Filesystem queries |
| `env(name)`, `env(name, default)` | Environment variables |
| `args()` | Program arguments after the file name |
| `cwd()` | Current working directory |
| `json_parse(text)`, `json_stringify(x)` | JSON (objects support `.field` and `["k"]`) |

There is deliberately **no** shell execution, `eval`, or FFI.
What a program can do is exactly `print`, files, env, and stdin.

## Errors

All failures are `aegis error: <message> (line L, col C)` on stderr
with exit code 1 (2 for CLI usage errors). Error classes:
immutable assignment, index out of bounds, division by zero,
unknown variable, type mismatch, shape mismatch, missing file,
invalid JSON, non-exhaustive match, excessive recursion. Programs
never segfault and never produce garbage output silently.

## CLI

```
aegis run <file.aegis> [args...]   # args available via args()
aegis check <file.aegis>           # parse + validate only
aegis repl                         # interactive; multi-line input supported
aegis new <name>                   # scaffold a project
aegis --version / --help
```
