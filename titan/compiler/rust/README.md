# compiler/rust — NOT STARTED

This directory is reserved for the production Rust compiler port
(milestones M5/M6). It is **empty by design** until a Rust toolchain
(rustc/cargo) and Clang/LLVM are available in the build environment.

The 0.1 Python bootstrap in `../src/` is the semantic reference: the
Rust port will translate module-by-module (diag, lexer, parser/AST,
semantic checker, typed IR, LLVM backend) and must pass the same
test corpus (`../../tests/`) plus differential tests against the C
backend before it replaces anything.

Do not add placeholder code here claiming implementation; see
`../../ARCHITECTURE.md` and `../../ROADMAP.md`.
