"""devxc — the DEVX compiler driver.

Commands:
    devxc run <file.devx> [files...] [-- args...]   interpret (dev backend)
    devxc check <file.devx> [files...]              parse + type-check
    devxc build <file.devx> [files...] -o <prog>    native build (C backend)
    devxc build <file.devx> --emit-c <file.c>       emit C only
    devxc <file.devx> [args...]                     implicit run (shebang)
    devxc --version | --help
"""

import os
import subprocess
import sys
import tempfile

from checker import Checker
from diag import DevxError
from parser import parse_source

VERSION = "0.7.0"

HELP = """devxc — the DEVX compiler (v0.2).

Usage:
  devxc run <file.devx> [more.devx] [--trace] [--break <fn>] [-- args...]
      Run a program with the development-backend interpreter.
      Arguments after `--` are available to the program via args().
      --trace prints a call/return trace to stderr; --break <fn> (repeatable)
      pauses at entry to <fn> in a tiny stdin debugger (c/p <var>/q);
      both are dev-backend only (exit code is preserved from the program).
  devxc check <file.devx> [more.devx]
      Parse and statically check without running.
  devxc build <file.devx> [more.devx] -o <program> [--emit-c <file.c>] [-O<0..2>]
      Compile to a native executable (production backend via C).
  devxc <file.devx> [args...]
      Implicit `run` (this is how shebang execution works).

Options:
  --cc <compiler>   C compiler to use (default: $DEVX_CC or gcc)
  -O<level>         Optimization level passed to the C compiler (default -O2)
"""


def _stdlib_dir():
    return os.path.normpath(os.path.join(os.path.dirname(
        os.path.abspath(__file__)), "..", "stdlib"))


def _resolve_import(module, from_file):
    """Find the file providing `module` (dotted) imported by from_file.

    Search order: the importing file's directory (dotted path as a
    directory tree, e.g. `a.b` -> `a/b.devx` or `a/b/main.devx`), then
    each ancestor directory, then the built-in stdlib directory.
    Returns a path or None.
    """
    rel = module.replace(".", os.sep)
    segs = module.split(".")
    cands = []
    base = os.path.dirname(os.path.abspath(from_file)) if from_file else os.getcwd()
    dirs = []
    d = base
    while True:
        dirs.append(d)
        parent = os.path.dirname(d)
        if parent == d:
            break
        d = parent
    dirs.append(_stdlib_dir())
    for dd in dirs:
        cands.append(os.path.join(dd, rel + ".devx"))
        cands.append(os.path.join(dd, rel, segs[-1] + ".devx"))
        cands.append(os.path.join(dd, rel, "main.devx"))
    # Flat stdlib directory: `import std.strb` -> stdlib/strb.devx
    cands.append(os.path.join(_stdlib_dir(), segs[-1] + ".devx"))
    for c in cands:
        if os.path.isfile(c):
            return c
    return None


def _load_one(path, want_module=None):
    try:
        with open(path, "r", encoding="utf-8") as fh:
            source = fh.read()
    except OSError as exc:
        raise DevxError(f"cannot read {path!r}: {exc.strerror or exc}")
    prog = parse_source(source, filename=path)
    if want_module:
        if prog.get("module") is None:
            prog["module"] = want_module
        elif prog["module"] != want_module:
            raise DevxError(
                f"{path!r}: imported as module {want_module!r} but the "
                f"file declares `module {prog['module']}`")
    return prog


def load_programs(paths):
    """Load explicit files plus everything reachable through `import`
    declarations (breadth-first, cycle-safe, de-duplicated by path)."""
    programs = []
    seen = set()
    queue = [(path, None) for path in paths]
    while queue:
        path, want = queue.pop(0)
        rp = os.path.realpath(path)
        if rp in seen:
            continue
        seen.add(rp)
        prog = _load_one(path, want)
        programs.append(prog)
        for imp in (prog.get("imports") or []):
            target = _resolve_import(imp, prog.get("file"))
            if target is None:
                raise DevxError(
                    f"cannot resolve `import {imp}` from {prog.get('file')!r}: "
                    f"expected {'/'.join(imp.split('.'))}.devx nearby or in stdlib")
            queue.append((target, imp))
    return programs


def check_programs(paths):
    programs = load_programs(paths)
    checker = Checker(programs)
    checker.check()
    return programs, checker


def report_warnings(checker):
    if checker.diag.warnings:
        sys.stderr.write(checker.diag.render_warnings())


def split_program_args(argv):
    """Split DEVX source files from program args.

    Leading `.devx` paths are sources; everything after them is a
    program argument (an optional `--` separator is stripped).  This
    makes shebang execution `./prog.devx hello` work exactly like
    `devxc run prog.devx -- hello`.
    """
    files = []
    i = 0
    while i < len(argv) and argv[i].endswith(".devx"):
        files.append(argv[i])
        i += 1
    rest = argv[i:]
    if rest and rest[0] == "--":
        rest = rest[1:]
    if not files and "--" in argv:
        idx = argv.index("--")
        return argv[:idx], argv[idx + 1:]
    return files, rest


def _pop_debug_flags(argv):
    """Extract dev-backend debug options that appear before any `--`.

    Returns (remaining_argv, trace, breakpoints). Flags are removed even
    when they follow source files, so `devxc run prog.devx --trace` works;
    use `--` to pass literal `--trace`/`--break` to the program.
    """
    trace = False
    breaks = []
    out = []
    i = 0
    past_dd = False
    while i < len(argv):
        a = argv[i]
        if a == "--" and not past_dd:
            past_dd = True
            out.append(a)
            i += 1
        elif not past_dd and a == "--trace":
            trace = True
            i += 1
        elif not past_dd and a == "--break":
            if i + 1 >= len(argv):
                raise DevxError("`--break` needs a function name")
            breaks.append(argv[i + 1])
            i += 2
        elif not past_dd and a.startswith("--break="):
            breaks.append(a[len("--break="):])
            i += 1
        else:
            out.append(a)
            i += 1
    return out, trace, breaks


def cmd_run(argv):
    argv, trace, breaks = _pop_debug_flags(argv)
    files, prog_args = split_program_args(argv)
    if not files:
        sys.stderr.write("devxc: error: `run` needs at least one .devx file\n")
        return 2
    programs, checker = check_programs(files)
    report_warnings(checker)
    from interpreter import DebugQuit, Interpreter

    interp = Interpreter(checker.info(), program_args=prog_args)
    interp.trace = trace
    interp.breakpoints = set(breaks)
    try:
        result = interp.run_main()
    except DebugQuit:
        return 0
    if isinstance(result, int) and not isinstance(result, bool):
        return result
    return 0


def cmd_check(argv):
    if not argv:
        sys.stderr.write("devxc: error: `check` needs at least one .devx file\n")
        return 2
    _, checker = check_programs(argv)
    report_warnings(checker)
    print("ok")
    return 0


def cmd_build(argv):
    files = []
    out = None
    emit_c = None
    cc = os.environ.get("DEVX_CC", "gcc")
    opt = "-O2"
    i = 0
    while i < len(argv):
        arg = argv[i]
        if arg == "-o":
            i += 1
            if i >= len(argv):
                sys.stderr.write("devxc: error: `-o` needs an output path\n")
                return 2
            out = argv[i]
        elif arg == "--emit-c":
            i += 1
            if i >= len(argv):
                sys.stderr.write("devxc: error: `--emit-c` needs a path\n")
                return 2
            emit_c = argv[i]
        elif arg == "--cc":
            i += 1
            if i >= len(argv):
                sys.stderr.write("devxc: error: `--cc` needs a compiler name\n")
                return 2
            cc = argv[i]
        elif arg.startswith("-O"):
            opt = arg
        elif arg.startswith("-"):
            sys.stderr.write(f"devxc: error: unknown build option {arg!r}\n")
            return 2
        else:
            files.append(arg)
        i += 1
    if not files:
        sys.stderr.write("devxc: error: `build` needs at least one .devx file\n")
        return 2
    programs, checker = check_programs(files)
    report_warnings(checker)
    from cbackend import CBackend

    backend = CBackend(checker.info())
    c_source = backend.generate(programs, checker.instances)
    if emit_c:
        with open(emit_c, "w", encoding="utf-8") as fh:
            fh.write(c_source)
        print(f"wrote {emit_c}")
        if out is None:
            return 0
    if out is None:
        stem = os.path.splitext(os.path.basename(files[0]))[0]
        out = stem
    tmp = None
    c_path = emit_c
    if c_path is None:
        fd, c_path = tempfile.mkstemp(suffix=".c", prefix="devx_")
        tmp = c_path
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(c_source)
    cmd = [cc, opt, "-std=gnu11", "-Wall", "-Wno-unused-variable",
           "-Wno-unused-but-set-variable", "-Wno-unused-function",
           c_path, "-o", out, "-lm"]
    proc = subprocess.run(cmd, capture_output=True, text=True)
    if tmp is not None:
        try:
            os.unlink(tmp)
        except OSError:
            pass
    if proc.returncode != 0:
        sys.stderr.write(proc.stderr)
        sys.stderr.write("devxc: error: C compilation failed (see above; "
                         "this is a compiler bug — please report it with the "
                         ".devx source)\n")
        return 1
    print(f"built {out} ({cc} {opt})")
    return 0


def main(argv=None):
    sys.setrecursionlimit(60000)
    try:
        return _main(argv)
    except BrokenPipeError:
        devnull = os.open(os.devnull, os.O_WRONLY)
        os.dup2(devnull, sys.stdout.fileno())
        return 0
    except DevxError as exc:
        sys.stderr.write(f"devxc: error: {exc}\n")
        return 1
    except RecursionError:
        sys.stderr.write("devxc: error: maximum recursion depth exceeded\n")
        return 1


def _main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv:
        sys.stdout.write(HELP)
        return 0
    verb, rest = argv[0], argv[1:]
    if verb in ("--help", "-h", "help"):
        print(HELP)
        return 0
    if verb in ("--version", "-v", "version"):
        print(f"devxc {VERSION} (bootstrap)")
        return 0
    if verb == "run":
        return cmd_run(rest)
    if verb == "check":
        return cmd_check(rest)
    if verb == "build":
        return cmd_build(rest)
    if os.path.isfile(verb) and verb.endswith(".devx"):
        return cmd_run(argv)
    sys.stderr.write(f"devxc: error: unknown command {verb!r}\n\n{HELP}")
    return 2


if __name__ == "__main__":
    sys.exit(main())
