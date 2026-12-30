"""Command line interface for Aegis.

Usage:
    aegis run <file.aegis> [args...]   run a program
    aegis check <file.aegis>           parse + validate only
    aegis repl                         interactive interpreter
    aegis new <name>                   scaffold a new project
    aegis --version | --help
"""

import os
import sys

from errors import AegisError
from interpreter import UNIT, Interpreter, aegis_str
from parser import parse

VERSION = "0.1.0"

HELP = """Aegis — a safe, AI-friendly programming language for Linux.

Usage:
  aegis run <file.aegis> [args...]   Run a program (args after the file
                                     are available via args()).
  aegis check <file.aegis>           Parse and validate a file.
  aegis repl                         Start the interactive interpreter.
  aegis new <name>                   Create a new project folder.
  aegis --version                    Print the version.
  aegis --help                       Show this help.

Programs can also be executed directly on Linux:

  #!/usr/bin/env aegis
  print("hello from Aegis")
"""

NEW_MAIN = '''# __NAME__ — written in Aegis.
# Run it with:  aegis run main.aegis

fn greet(name: str) -> str {
    "Hello, ${name}! Welcome to Aegis."
}

fn main() {
    print(greet("world"))
    let mut total = 0
    for i in 0..5 {
        total = total + i
    }
    print("sum 0..5 = ${total}")
}

main()
'''


def _read_file(path):
    with open(path, "r", encoding="utf-8") as fh:
        return fh.read()


def cmd_run(argv):
    if not argv:
        print("error: `aegis run` needs a file (try `aegis run main.aegis`)",
              file=sys.stderr)
        return 2
    path = argv[0]
    rest = argv[1:]
    if rest and rest[0] == "--":
        rest = rest[1:]
    try:
        source = _read_file(path)
    except OSError as exc:
        print(f"error: cannot read {path!r}: {exc.strerror or exc}", file=sys.stderr)
        return 1
    interp = Interpreter()
    try:
        interp.run_source(source, args=rest)
    except AegisError as exc:
        print(f"aegis error: {exc}", file=sys.stderr)
        return 1
    except RecursionError:
        print("aegis error: maximum recursion depth exceeded", file=sys.stderr)
        return 1
    return 0


def cmd_check(argv):
    if not argv:
        print("error: `aegis check` needs a file", file=sys.stderr)
        return 2
    path = argv[0]
    try:
        source = _read_file(path)
    except OSError as exc:
        print(f"error: cannot read {path!r}: {exc.strerror or exc}", file=sys.stderr)
        return 1
    interp = Interpreter()
    try:
        program = parse(source)
        interp._validate(program)
    except AegisError as exc:
        print(f"aegis error: {exc}", file=sys.stderr)
        return 1
    print(f"ok: {path} is valid Aegis")
    return 0


def _needs_more(source):
    depth = 0
    in_str = False
    esc = False
    i = 0
    while i < len(source):
        ch = source[i]
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
        elif ch == '"':
            in_str = True
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
        i += 1
    return depth > 0


def cmd_repl(argv):
    interp = Interpreter()
    print(f"Aegis {VERSION} — type Aegis code, `exit` to quit.")
    print("Values are shown only for expressions; statements end with no output.")
    buffer = ""
    while True:
        try:
            prompt = "... " if buffer else "aegis> "
            line = input(prompt)
        except EOFError:
            print()
            break
        except KeyboardInterrupt:
            print()
            buffer = ""
            continue
        stripped = line.strip()
        if not buffer and stripped in ("exit", "quit"):
            break
        buffer = f"{buffer}\n{line}" if buffer else line
        if _needs_more(buffer):
            continue
        chunk, buffer = buffer, ""
        if not chunk.strip():
            continue
        try:
            result = interp.run_repl_chunk(chunk)
            if result is not UNIT:
                print(aegis_str(result))
        except AegisError as exc:
            print(f"error: {exc}", file=sys.stderr)
        except RecursionError:
            print("error: maximum recursion depth exceeded", file=sys.stderr)
    return 0


def cmd_new(argv):
    if not argv:
        print("error: `aegis new` needs a project name", file=sys.stderr)
        return 2
    name = argv[0]
    if not name.replace("-", "").replace("_", "").isalnum() or name[0].isdigit():
        print(f"error: invalid project name {name!r} "
              "(use letters, digits, '-' and '_', starting with a letter)",
              file=sys.stderr)
        return 1
    target = os.path.join(os.getcwd(), name)
    if os.path.exists(target):
        print(f"error: {name!r} already exists", file=sys.stderr)
        return 1
    os.makedirs(target)
    with open(os.path.join(target, "main.aegis"), "w", encoding="utf-8") as fh:
        fh.write(NEW_MAIN.replace("__NAME__", name))
    with open(os.path.join(target, "README.md"), "w", encoding="utf-8") as fh:
        fh.write(
            f"# {name}\n\n"
            "An Aegis project.\n\n"
            "Run it:\n\n"
            "```sh\n"
            "aegis run main.aegis\n"
            "```\n"
        )
    print(f"created {name}/main.aegis — run it with `aegis run {name}/main.aegis`")
    return 0


def main(argv=None):
    try:
        return _main(argv)
    except BrokenPipeError:
        # Downstream consumer closed the pipe (e.g. `| head`): exit quietly.
        devnull = os.open(os.devnull, os.O_WRONLY)
        os.dup2(devnull, sys.stdout.fileno())
        return 0


def _main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv:
        return cmd_repl([])
    verb, rest = argv[0], argv[1:]
    if verb in ("--help", "-h", "help"):
        print(HELP)
        return 0
    if verb in ("--version", "-v", "version"):
        print(f"aegis {VERSION}")
        return 0
    if verb == "run":
        return cmd_run(rest)
    if verb == "check":
        return cmd_check(rest)
    if verb == "repl":
        return cmd_repl(rest)
    if verb in ("new", "init"):
        return cmd_new(rest)
    # Shebang execution: `aegis /path/to/script.aegis args...` (the kernel
    # invokes the interpreter with the script as the first argument).
    if os.path.isfile(verb):
        return cmd_run(argv)
    print(f"error: unknown command {verb!r}\n", file=sys.stderr)
    print(HELP, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
