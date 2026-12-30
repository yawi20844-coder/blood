# tools/ — NOT STARTED (except the CLI itself)

Auxiliary tools beyond the compiler driver (`titan` binary) land
here: LSP server (M10), debugger front-end (M10), profiler (M11),
doc generator (M10). The core CLI commands (`lint`, `fmt`, `test`,
`new`, `clean`) are implemented in `compiler/src/cli.py` today; the
listed milestones extend them. Nothing in this directory is claimed
implemented in 0.1.
