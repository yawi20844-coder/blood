<div align="center">

# 🛡️ Aegis

**A safe, AI-friendly programming language for Linux.**

*Immutable by default · No null pointers · No undefined behaviour · Tensors built in*

</div>

Aegis is a new programming language designed from scratch around two
ideas:

1. **Safety you don't have to think about.** Programs cannot segfault,
   dereference null, read out of bounds, divide by zero, or silently
   corrupt data. Every failure is a clean, located error.
2. **AI as a first-class citizen.** Tensors, matrix multiplication,
   softmax, activations and deterministic training loops are part of
   the language itself — no imports, no setup, no shape bugs turning
   into memory corruption.

```aegis
# train.aegis — learn y = 2x + 1 from samples (see examples/neural_linreg.aegis)
let x = tensor([[0.0], [1.0], [2.0], [3.0], [4.0]])
let y = tensor([[1.0], [3.0], [5.0], [7.0], [9.0]])

let mut w = tensor([[0.0]])
let mut b = tensor([[0.0]])

for epoch in 0..300 {
    let pred = x @ w + b            # matmul + broadcast bias
    let err = pred - y
    w = w - x.transpose() @ err / 5.0 * 0.05
    b = b - err.mean() * 0.05
}
print(w.to_list())   # [[2.001...]] — learned from data
```

## Quick start (Linux)

Requirements: Python 3.11+ (used by the v0.1 interpreter; the native
compiler is on the roadmap below).

```sh
cd aegis
./install.sh                     # puts `aegis` on your PATH (~/.local/bin)
aegis --version

aegis new myapp                  # scaffold a project
aegis run myapp/main.aegis

aegis repl                       # interactive interpreter
aegis check examples/hello.aegis # validate a file without running it
```

Or run programs directly, with a shebang:

```aegis
#!/usr/bin/env aegis
print("hello from Aegis")
```

```sh
chmod +x hello.aegis && ./hello.aegis
```

## Why Aegis is safe

| Hazard | In Aegis |
|---|---|
| Null dereference | **No null.** Absence is `Option`: `None` or `Some(value)`. |
| Use-after-free / data races | **No manual memory.** No pointers, no `unsafe`, no FFI in v0.1. |
| Out-of-bounds access | Indexing is bounds-checked with a located error. |
| Division by zero | A clean runtime error, every time. |
| Accidental mutation | Variables are **immutable by default**; mutation needs `let mut` and is rejected otherwise — including through method calls like `xs.push(...)`. |
| Type confusion | Operators are type-checked (`1 + "a"` is an error, not a guess). The one widening is `int` → `float`. |
| Tensor shape bugs | Shapes are validated on every operation; mismatches error with both shapes printed. |
| Shell/FFI injection | There is no `eval`, no shell, and no FFI. File/env access goes through explicit builtins (`read_text`, `env`, …). |
| Infinite recursion | Call depth is capped; stack overflow is a clean error. |
| Exhaustive handling | `match` must cover every case (add `_`); forgetting a case is an error, not a silent fall-through. |

Try breaking it:

```console
$ printf 'let x = 5\nx = 6\n' > t.aegis && aegis run t.aegis
aegis error: cannot assign to immutable variable 'x' (declare it with `let mut x` to allow assignment) (line 2, col 3)
```

## Why Aegis is AI-friendly

* **Tensors are values**, created with `tensor([[..]])`, `zeros`, `ones`,
  `eye`, and seeded `randn(shape, seed)` — reproducible by construction.
* **`@` is matrix multiplication**, with broadcasting (`x @ w + b` just works).
* Activations and reductions built in: `relu`, `sigmoid`, `tanh`,
  `softmax`, `sum`, `mean`, `argmax`.
* Immutable tensors make training loops clear: parameters are `let mut`
  bindings you rebind with gradients. No aliasing surprises.
* Deterministic: same seed, same data, same result — every run.
* Shape errors are **located errors**, not NaNs silently poisoning a run.

Included AI examples (both run today):

```sh
aegis run examples/neural_linreg.aegis        # learns y = 2x + 1 by gradient descent
aegis run examples/softmax_classifier.aegis   # 3-class classifier, 100% train accuracy
```

## A tour

```aegis
# Immutable data, explicit mutation, no null:
let greeting = "Hello"
let mut xs = [3, 1, 2]
xs.push(4)                          # ok: xs is mut
let doubled = xs.map(fn(x) => x * 2)
print("${greeting}: ${doubled}")    # Hello: [6, 2, 4, 8]

# Safe lookup instead of exceptions or null:
match xs.get(99) {
    Some(v) => print("found ${v}"),
    None    => print("missing — handled, not crashed"),
}

# Structs, methods, enums with payloads:
type Account { owner: str, balance_cents: int }
enum Result2 { Approved(balance: int), Rejected }
fn Account.withdraw(mut a: Account, n: int) -> Result2 {
    if n > a.balance_cents { return Result2.Rejected }
    a.balance_cents = a.balance_cents - n
    Result2.Approved(a.balance_cents)
}
```

## Examples

| File | What it shows |
|---|---|
| [`examples/hello.aegis`](examples/hello.aegis) | Basics: mutability, lists, lambdas, match |
| [`examples/safe_bank.aegis`](examples/safe_bank.aegis) | Structs, methods, enums, safe failures |
| [`examples/fizzbuzz.aegis`](examples/fizzbuzz.aegis) | The classic |
| [`examples/wordcount.aegis`](examples/wordcount.aegis) | A Linux CLI tool: `args()`, files |
| [`examples/neural_linreg.aegis`](examples/neural_linreg.aegis) | AI: gradient descent regression |
| [`examples/softmax_classifier.aegis`](examples/softmax_classifier.aegis) | AI: multi-class classification |

Full reference: [`docs/LANGUAGE.md`](docs/LANGUAGE.md).

## Project layout

```
aegis/
├── aegis                 # launcher (also the install target)
├── install.sh            # symlink into ~/.local/bin
├── Makefile              # make test / demo / install
├── src/                  # interpreter: lexer, parser, tensors, CLI
├── examples/             # runnable programs
├── tests/                # 29 end-to-end tests (python3 -m unittest)
└── docs/LANGUAGE.md      # language reference
```

## Status & roadmap (honest version)

Aegis v0.1.0 is an **interpreter prototype** (implemented in Python
for portability). It is already a usable, safe, fun language for
scripts, CLI tools, teaching, and AI experiments on Linux — but it is
not yet a native compiler, and it does not claim to be faster than
Blood, Rust, or C++. What it *does* offer today is their safety
story with tensors and AI ergonomics they don't have built in.

Planned, in order:

1. **Static safety checker** — move immutability, type and
   exhaustiveness errors from runtime to `aegis check` time.
2. **Modules** — multi-file packages with `import`.
3. **Borrow/move checker** — ownership like Rust's, without lifetime
   annotations: `move` parameters already exist in the syntax.
4. **Native code generation** — compile Aegis to native Linux binaries
   (the interpreter stays as the reference implementation).
5. **Package registry & richer ML builtins** — datasets, optimizers,
   autodiff.

## Tests

```sh
make test        # 29 tests: language, safety rejections, AI examples, CLI
```

Every safety property claimed above has a test that tries to break it
and asserts the program is rejected with the right error.
