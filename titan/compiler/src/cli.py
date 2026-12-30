"""titan — the TITAN compiler driver (CLI).

Commands (TITAN_SPEC.md §8):
    titan run <file.titan> [more.titan] [-- args...]   interpret
    titan check <file.titan> [more.titan]              parse + type-check
    titan build <file.titan> [more.titan] -o <prog>    native build (C)
    titan build <file.titan> --emit-c <file.c>         emit C only
    titan test [file.titan ...] [--filter <substr>]    run test_* fns
    titan new <name>                                   scaffold a project
    titan lint <file.titan> [more.titan]               check + warnings
    titan fmt <file.titan> ...                         whitespace normalize (v1)
    titan clean                                        placeholder (see docs)
    titan <file.titan> [args...]                       implicit run

Imports auto-load: `import a.b` resolves sibling `a/b.titan` (or
`a/b/main.titan`) near the importing file, walking ancestors, then
the flat stdlib directory (`std.mathx` -> std/mathx.titan).
"""

import os
import subprocess
import sys
import tempfile

from checker import Checker
from diag import TitanError
from parser import parse_source

VERSION = "0.1.0"

HELP = """titan — the TITAN compiler (v0.1).

Usage:
  titan run <file.titan> [more.titan] [-- args...]
  titan check <file.titan> [more.titan]
  titan build <file.titan> [more.titan] -o <program> [--emit-c <file.c>] [-O<0..2>]
  titan test [file.titan ...] [--filter <substr>] [--list]
  titan new <name>
  titan lint <file.titan> [more.titan]
  titan fmt <file.titan> ...
  titan clean
  titan <file.titan> [args...]        (implicit run)

Options:
  --cc <compiler>   C compiler (default: $TITAN_CC or gcc)
  -O<level>         Optimization level for the C compiler (default -O2)
"""


def _stdlib_dir():
    here = os.path.dirname(os.path.abspath(__file__))
    return os.path.normpath(os.path.join(here, "..", "..", "std"))


def _resolve_import(module, from_file):
    rel = module.replace(".", os.sep)
    segs = module.split(".")
    cands = []
    base = os.path.dirname(os.path.abspath(from_file)) if from_file \
        else os.getcwd()
    dirs = []
    d = base
    while True:
        dirs.append(d)
        parent = os.path.dirname(d)
        if parent == d:
            break
        d = parent
    for dd in dirs:
        cands.append(os.path.join(dd, rel + ".titan"))
        cands.append(os.path.join(dd, rel, segs[-1] + ".titan"))
        cands.append(os.path.join(dd, rel, "main.titan"))
    cands.append(os.path.join(_stdlib_dir(), segs[-1] + ".titan"))
    cands.append(os.path.join(_stdlib_dir(), rel + ".titan"))
    for c in cands:
        if os.path.isfile(c):
            return c
    return None


def _load_one(path, want_module=None):
    try:
        with open(path, "r", encoding="utf-8") as fh:
            source = fh.read()
    except OSError as exc:
        raise TitanError(f"cannot read {path!r}: {exc.strerror or exc}")
    prog = parse_source(source, filename=path)
    if want_module:
        if prog.get("module") is None:
            prog["module"] = want_module
        elif prog["module"] != want_module:
            raise TitanError(
                f"{path!r}: imported as module {want_module!r} but the "
                f"file declares `module {prog['module']}`")
    return prog


def load_programs(paths):
    """Load explicit files plus everything reachable via `import`
    (breadth-first, cycle-safe, de-duplicated by real path)."""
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
                raise TitanError(
                    f"cannot resolve `import {imp}` from "
                    f"{prog.get('file')!r}: expected "
                    f"{'/'.join(imp.split('.'))}.titan nearby or in stdlib")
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
    files = []
    i = 0
    while i < len(argv) and argv[i].endswith(".titan"):
        files.append(argv[i])
        i += 1
    rest = argv[i:]
    if rest and rest[0] == "--":
        rest = rest[1:]
    if not files and "--" in argv:
        idx = argv.index("--")
        return argv[:idx], argv[idx + 1:]
    return files, rest


def cmd_run(argv):
    files, prog_args = split_program_args(argv)
    if not files:
        sys.stderr.write("usage: titan run <file.titan> [more.titan] "
                         "[-- args...]\n")
        return 2
    _programs, checker = check_programs(files)
    report_warnings(checker)
    from interp import ExitSignal, Interpreter
    interp = Interpreter(checker.info(), prog_args)
    try:
        result = interp.run_main()
    except ExitSignal as exc:
        return exc.code
    if isinstance(result, int) and not isinstance(result, bool):
        return result
    return 0


def cmd_check(argv):
    files = [a for a in argv if a.endswith(".titan")]
    if not files:
        sys.stderr.write("usage: titan check <file.titan> [more.titan]\n")
        return 2
    _programs, checker = check_programs(files)
    report_warnings(checker)
    return 0


def cmd_build(argv):
    files = []
    out = None
    emit_c = None
    cc = os.environ.get("TITAN_CC", "gcc")
    opt = "-O2"
    i = 0
    while i < len(argv):
        a = argv[i]
        if a == "-o" and i + 1 < len(argv):
            out = argv[i + 1]
            i += 2
        elif a == "--emit-c" and i + 1 < len(argv):
            emit_c = argv[i + 1]
            i += 2
        elif a == "--cc" and i + 1 < len(argv):
            cc = argv[i + 1]
            i += 2
        elif a.startswith("-O"):
            opt = a
            i += 1
        elif a.endswith(".titan"):
            files.append(a)
            i += 1
        else:
            sys.stderr.write(f"titan build: unknown argument {a!r}\n")
            return 2
    if not files or (out is None and emit_c is None):
        sys.stderr.write("usage: titan build <file.titan> [more.titan] "
                         "-o <program> | --emit-c <file.c>\n")
        return 2
    programs, checker = check_programs(files)
    report_warnings(checker)
    from cbackend import CBackend
    backend = CBackend(checker.info())
    c_source = backend.generate(programs, checker.instances)
    if emit_c:
        with open(emit_c, "w", encoding="utf-8") as fh:
            fh.write(c_source)
        sys.stderr.write(f"wrote {emit_c}\n")
        return 0
    tmp = None
    try:
        with tempfile.NamedTemporaryFile("w", suffix=".c", delete=False) as fh:
            fh.write(c_source)
            tmp = fh.name
        proc = subprocess.run([cc, opt, "-std=c11", "-o", out, tmp],
                              capture_output=True, text=True)
        if proc.returncode != 0:
            sys.stderr.write(proc.stdout)
            sys.stderr.write(proc.stderr)
            raise TitanError("C compilation failed (see above; this is a "
                             "compiler bug — please report it with the "
                             ".titan source)")
    finally:
        if tmp and os.path.exists(tmp):
            os.unlink(tmp)
    sys.stderr.write(f"built {out} ({cc} {opt})\n")
    return 0


def cmd_test(argv):
    files = []
    name_filter = None
    list_only = False
    i = 0
    while i < len(argv):
        a = argv[i]
        if a == "--filter" and i + 1 < len(argv):
            name_filter = argv[i + 1]
            i += 2
        elif a == "--list":
            list_only = True
            i += 1
        elif a.endswith(".titan"):
            files.append(a)
            i += 1
        else:
            sys.stderr.write(f"titan test: unknown argument {a!r}\n")
            return 2
    if not files:
        tdir = os.path.join(os.getcwd(), "tests")
        if os.path.isdir(tdir):
            files = [os.path.join(tdir, n) for n in sorted(os.listdir(tdir))
                     if n.endswith(".titan")]
        if not files:
            sys.stderr.write("usage: titan test <file.titan>... "
                             "[--filter <substr>] [--list]\n")
            return 2
    _programs, checker = check_programs(files)
    report_warnings(checker)
    info = checker.info()
    by_name = {}
    for key, decl in info["fns"].items():
        if key == decl["name"] and not decl.get("type_params"):
            short = key.rsplit(".", 1)[-1]
            if short.startswith("test_") \
                    and not [p for p in decl["params"]
                             if p["default"] is None]:
                by_name[key] = decl
    tests = sorted(by_name)
    if name_filter is not None:
        tests = [t for t in tests if name_filter in t]
    if list_only:
        for t in tests:
            print(t)
        return 0
    if not tests:
        sys.stderr.write("titan test: no test functions found (need "
                         "`fun test_*()` with no required parameters)\n")
        return 1
    from interp import ExitSignal, Interpreter
    passed = failed = 0
    for name in tests:
        interp = Interpreter(info)
        disp = name.rsplit(".", 1)[-1]
        try:
            result = interp.call_function(by_name[name], [], None)
        except ExitSignal as exc:
            failed += 1
            print(f"{disp} ... FAIL (exit {exc.code})")
            continue
        except TitanError as exc:
            failed += 1
            print(f"{disp} ... FAIL ({exc})")
            continue
        except Exception as exc:  # noqa: BLE001 - report, don't crash runner
            failed += 1
            print(f"{disp} ... ERROR ({type(exc).__name__}: {exc})")
            continue
        if isinstance(result, int) and not isinstance(result, bool) \
                and result != 0:
            failed += 1
            print(f"{disp} ... FAIL (returned {result})")
        else:
            passed += 1
            print(f"{disp} ... ok")
    print(f"{passed} passed, {failed} failed")
    return 1 if failed else 0


NEW_MAIN = '''module main

fun main() -> void {
    print("hello from @@NAME@@")
}
'''

TOML = '''# TITAN project file.
name = "{name}"
entry = "main.titan"
'''


def cmd_new(argv):
    if not argv:
        sys.stderr.write("usage: titan new <name>\n")
        return 2
    name = argv[0]
    if os.path.exists(name):
        sys.stderr.write(f"titan new: {name!r} already exists\n")
        return 1
    os.makedirs(name)
    with open(os.path.join(name, "main.titan"), "w", encoding="utf-8") as fh:
        fh.write(NEW_MAIN.replace("@@NAME@@", name))
    with open(os.path.join(name, "titan.toml"), "w", encoding="utf-8") as fh:
        fh.write(TOML.replace("{name}", name))
    print(f"created {name}/ (titan.toml + main.titan)")
    return 0


def cmd_lint(argv):
    files = [a for a in argv if a.endswith(".titan")]
    if not files:
        sys.stderr.write("usage: titan lint <file.titan> [more.titan]\n")
        return 2
    _programs, checker = check_programs(files)
    report_warnings(checker)
    return 1 if checker.diag.warnings else 0


def cmd_fmt(argv):
    files = [a for a in argv if a.endswith(".titan")]
    if not files:
        sys.stderr.write("usage: titan fmt <file.titan> ...\n")
        return 2
    for path in files:
        with open(path, "r", encoding="utf-8") as fh:
            text = fh.read()
        # TITAN 0.1 formatter: whitespace normalization only (the full
        # indentation formatter is milestone M10; see ROADMAP.md).
        lines = [ln.rstrip() for ln in text.split("\n")]
        while lines and lines[-1] == "":
            lines.pop()
        new_text = "\n".join(lines) + "\n"
        _load_check(path, new_text)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(new_text)
    return 0


def _load_check(path, text):
    parse_source(text, filename=path)


def cmd_clean(argv):
    # Removes conventional build outputs in the current directory tree
    # root only (v0.1: no build database yet).
    removed = 0
    for entry in sorted(os.listdir(".")):
        if os.path.isfile(entry) and not entry.endswith(
                (".titan", ".toml", ".md", ".py", ".sh", ".yml", ".h", ".c")) \
                and not entry.startswith("."):
            try:
                os.unlink(entry)
                removed += 1
            except OSError:
                pass
    sys.stderr.write(f"titan clean: removed {removed} build artifact(s)\n")
    return 0


_NOT_YET = {
    "doc": "documentation generation (milestone M10)",
    "bench": "benchmark runner (use benchmarks/bench.py directly in 0.1)",
    "add": "dependency additions (milestone M10)",
    "update": "dependency updates (milestone M10)",
    "debug": "the interactive debugger (milestone M10)",
    "profile": "the profiler (milestone M11)",
}

COMMANDS = {
    "run": cmd_run,
    "check": cmd_check,
    "build": cmd_build,
    "test": cmd_test,
    "new": cmd_new,
    "lint": cmd_lint,
    "fmt": cmd_fmt,
    "clean": cmd_clean,
}


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    try:
        if not argv or argv[0] in ("-h", "--help"):
            sys.stdout.write(HELP)
            return 0 if argv else 2
        if argv[0] in ("--version", "-V"):
            print(f"titan {VERSION} (bootstrap)")
            return 0
        cmd = argv[0]
        if cmd in COMMANDS:
            return COMMANDS[cmd](argv[1:])
        if cmd in _NOT_YET:
            sys.stderr.write(f"titan {cmd}: not implemented in TITAN 0.1 "
                             f"({ _NOT_YET[cmd] })\n")
            return 2
        if cmd.endswith(".titan"):
            return cmd_run(argv)
        sys.stderr.write(f"titan: unknown command {cmd!r}\n\n{HELP}")
        return 2
    except TitanError as exc:
        sys.stderr.write(f"{exc}\n")
        return 1
    except BrokenPipeError:
        return 1


if __name__ == "__main__":
    sys.exit(main())
