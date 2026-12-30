"""Companion tools: devx-build, devx-pkg, devx-fmt, devx-test, devx-lint, devx-doc.

devx-build: builds the project described by devx.toml in a directory.
devx-pkg:   local-only package handling (init/add/list plus a local
            file registry: publish/search/install/registry).  No network
            access exists in v0.1 by design; packages are directories
            vendored into the project (see DEVX_LANGUAGE_SPEC.md).
devx-test:  runs `fn test_*()` functions with the dev backend.
devx-lint:  style/correctness warnings over the checked AST.
devx-doc:   Markdown API docs from declarations + `//` comments.
devx-fmt:   leading-whitespace formatter (brace-depth based).  It only
            adjusts indentation, so it cannot change semantics.
"""

import os
import re
import shutil
import sys

try:
    import tomllib
except ModuleNotFoundError:  # pragma: no cover - Python 3.11+ has tomllib
    tomllib = None


# ----------------------------------------------------------------------
# devx.toml handling (flat schema: name, entry, sources, packages)
# ----------------------------------------------------------------------
def _toml_path(project_dir):
    return os.path.join(project_dir, "devx.toml")


def read_project(project_dir):
    path = _toml_path(project_dir)
    if not os.path.isfile(path):
        raise SystemExit(f"devx: no devx.toml in {project_dir!r}")
    with open(path, "rb") as fh:
        data = tomllib.load(fh) if tomllib else {}
    if tomllib is None:
        raise SystemExit("devx tools need Python 3.11+ (tomllib)")
    if "entry" not in data:
        raise SystemExit(f"devx: {path} has no `entry`")
    return data


def write_project(project_dir, data):
    lines = []
    for key in ("name", "entry"):
        if key in data:
            lines.append(f'{key} = "{data[key]}"')
    if "sources" in data:
        items = ", ".join(f'"{s}"' for s in data["sources"])
        lines.append(f"sources = [{items}]")
    if "packages" in data:
        items = ", ".join(f'"{s}"' for s in data["packages"])
        lines.append(f"packages = [{items}]")
    with open(_toml_path(project_dir), "w", encoding="utf-8") as fh:
        fh.write("\n".join(lines) + "\n")


def project_sources(project_dir, data):
    sources = list(data.get("sources") or [data["entry"]])
    resolved = []
    for src in sources:
        p = src if os.path.isabs(src) else os.path.join(project_dir, src)
        resolved.append(os.path.normpath(p))
    return resolved


# ----------------------------------------------------------------------
# devx-build
# ----------------------------------------------------------------------
def build_main(argv):
    if not argv:
        sys.stderr.write("usage: devx-build <project-dir> [-o <output>] [--emit-c <c-file>]\n")
        return 2
    project_dir = argv[0]
    rest = argv[1:]
    out = None
    emit_c = None
    i = 0
    while i < len(rest):
        if rest[i] == "-o" and i + 1 < len(rest):
            out = rest[i + 1]
            i += 2
        elif rest[i] == "--emit-c" and i + 1 < len(rest):
            emit_c = rest[i + 1]
            i += 2
        else:
            sys.stderr.write(f"devx-build: unknown option {rest[i]!r}\n")
            return 2
    data = read_project(project_dir)
    sources = project_sources(project_dir, data)
    if out is None and emit_c is None:
        out = os.path.join(project_dir, data.get("name", "program"))
    from cli import cmd_build

    build_argv = list(sources)
    if emit_c:
        build_argv += ["--emit-c", emit_c]
    if out:
        build_argv += ["-o", out]
    return cmd_build(build_argv)


# ----------------------------------------------------------------------
# devx-pkg (local packages only in v0.1)
# ----------------------------------------------------------------------
PKG_MAIN = '''module main
// __NAME__ — written in DEVX. Run: devxc run main.devx

fn main() -> void {
    print("hello from __NAME__")
}
'''


def pkg_main(argv):
    if not argv:
        sys.stderr.write("usage: devx-pkg init <name> | add <path> | list | "
                         "publish <path> | search <term> | "
                         "install <name>[@<version>] | registry\n")
        return 2
    verb, rest = argv[0], argv[1:]
    if verb == "init":
        if not rest:
            sys.stderr.write("devx-pkg: `init` needs a name\n")
            return 2
        return _pkg_init(rest[0])
    if verb == "add":
        if not rest:
            sys.stderr.write("devx-pkg: `add` needs a package path\n")
            return 2
        return _pkg_add(rest[0])
    if verb == "list":
        return _pkg_list()
    if verb == "publish":
        if not rest:
            sys.stderr.write("devx-pkg: `publish` needs a package path\n")
            return 2
        return _pkg_publish(rest[0])
    if verb == "search":
        return _pkg_search(rest[0] if rest else "")
    if verb == "install":
        if not rest:
            sys.stderr.write("devx-pkg: `install` needs a package name\n")
            return 2
        return _pkg_install(rest[0])
    if verb == "registry":
        return _pkg_registry_list()
    sys.stderr.write(f"devx-pkg: unknown command {verb!r}\n")
    return 2


def _pkg_init(name):
    if not name.replace("-", "").replace("_", "").isalnum() or name[0].isdigit():
        sys.stderr.write(f"devx-pkg: invalid package name {name!r}\n")
        return 1
    if os.path.exists(name):
        sys.stderr.write(f"devx-pkg: {name!r} already exists\n")
        return 1
    os.makedirs(os.path.join(name, "src"))
    with open(os.path.join(name, "src", "main.devx"), "w", encoding="utf-8") as fh:
        fh.write(PKG_MAIN.replace("__NAME__", name))
    write_project(name, {"name": name, "entry": "src/main.devx",
                         "sources": ["src/main.devx"]})
    print(f"created {name}/ (devx.toml + src/main.devx)")
    return 0


def _pkg_add(path):
    project_dir = os.getcwd()
    data = read_project(project_dir)
    src = os.path.abspath(path)
    if not os.path.isdir(src):
        sys.stderr.write(f"devx-pkg: {path!r} is not a directory\n")
        return 1
    pkg_name = os.path.basename(src.rstrip(os.sep))
    vendor_root = os.path.join(project_dir, "vendor")
    dest = os.path.join(vendor_root, pkg_name)
    if os.path.exists(dest):
        sys.stderr.write(f"devx-pkg: {pkg_name!r} is already vendored\n")
        return 1
    os.makedirs(vendor_root, exist_ok=True)

    def ignore(_dir, names):
        return [n for n in names if n in (".git", "__pycache__")]

    shutil.copytree(src, dest, ignore=ignore)
    _register_vendor(project_dir, data, pkg_name, dest)
    print(f"added {pkg_name} -> vendor/{pkg_name} (local package)")
    return 0


def _pkg_list():
    data = read_project(os.getcwd())
    packages = data.get("packages", [])
    if not packages:
        print("no packages (local vendoring only in v0.1; try `devx-pkg add <path>`)")
        return 0
    for p in packages:
        print(p)
    return 0


# ----------------------------------------------------------------------
# devx-fmt
# ----------------------------------------------------------------------
def _line_brace_delta(line):
    """Net {/} delta of a line, ignoring strings and // comments."""
    depth = 0
    i = 0
    in_str = False
    interp = 0
    inner_str = False
    esc = False
    while i < len(line):
        ch = line[i]
        if in_str:
            if interp == 0:
                if esc:
                    esc = False
                elif ch == "\\":
                    esc = True
                elif ch == '"':
                    in_str = False
                elif ch == "$" and i + 1 < len(line) and line[i + 1] == "{":
                    interp = 1
                    i += 1
            else:
                if inner_str:
                    if esc:
                        esc = False
                    elif ch == "\\":
                        esc = True
                    elif ch == '"':
                        inner_str = False
                else:
                    if ch == '"':
                        inner_str = True
                    elif ch == "{":
                        interp += 1
                    elif ch == "}":
                        interp -= 1
        elif ch == '"':
            in_str = True
        elif ch == "/" and i + 1 < len(line) and line[i + 1] == "/":
            break
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
        i += 1
    return depth


def format_source(source):
    out = []
    depth = 0
    for raw in source.split("\n"):
        stripped = raw.strip()
        if stripped == "":
            out.append("")
            continue
        delta = _line_brace_delta(stripped)
        leading_close = stripped.startswith("}")
        effective = depth - 1 if leading_close else depth
        if effective < 0:
            effective = 0
        out.append("    " * effective + stripped)
        depth = max(0, depth + delta)
    text = "\n".join(out)
    if not text.endswith("\n"):
        text += "\n"
    return text


def fmt_main(argv):
    write = False
    check = False
    files = []
    for arg in argv:
        if arg == "-w":
            write = True
        elif arg == "--check":
            check = True
        elif arg.startswith("-"):
            sys.stderr.write(f"devx-fmt: unknown option {arg!r}\n")
            return 2
        else:
            files.append(arg)
    if len(files) != 1:
        sys.stderr.write("usage: devx-fmt [-w | --check] <file.devx>\n")
        return 2
    path = files[0]
    try:
        with open(path, "r", encoding="utf-8") as fh:
            source = fh.read()
    except OSError as exc:
        sys.stderr.write(f"devx-fmt: cannot read {path!r}: {exc.strerror or exc}\n")
        return 1
    formatted = format_source(source)
    if check:
        if formatted != source:
            sys.stderr.write(f"devx-fmt: {path} is not formatted\n")
            return 1
        return 0
    if write:
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(formatted)
        return 0
    sys.stdout.write(formatted)
    return 0



# ----------------------------------------------------------------------
# devx-pkg local registry (offline, file-based)
# ----------------------------------------------------------------------
def _copy_ignore(_dir, names):
    return [n for n in names if n in (".git", "__pycache__")]


def _registry_dir():
    return (os.environ.get("DEVX_REGISTRY")
            or os.path.join(os.path.expanduser("~"), ".devx", "registry"))


def _registry_entries():
    root = _registry_dir()
    entries = []
    if os.path.isdir(root):
        for name in sorted(os.listdir(root)):
            ndir = os.path.join(root, name)
            if os.path.isdir(ndir):
                for ver in sorted(os.listdir(ndir)):
                    if os.path.isdir(os.path.join(ndir, ver)):
                        entries.append((name, ver))
    return entries


def _register_vendor(project_dir, data, pkg_name, dest):
    """Add a vendored package's sources to devx.toml (shared by add/install)."""
    entry = "src/main.devx"
    pkg_toml = os.path.join(dest, "devx.toml")
    if os.path.isfile(pkg_toml) and tomllib is not None:
        with open(pkg_toml, "rb") as fh:
            pkg_data = tomllib.load(fh)
        entry = pkg_data.get("entry", entry)
        for src in pkg_data.get("sources", []):
            vendored = f"vendor/{pkg_name}/{src}"
            if vendored not in data.setdefault("sources", [data["entry"]]):
                data["sources"].append(vendored)
    else:
        vendored = f"vendor/{pkg_name}/{entry}"
        if vendored not in data.setdefault("sources", [data["entry"]]):
            data["sources"].append(vendored)
    data.setdefault("packages", [])
    if pkg_name not in data["packages"]:
        data["packages"].append(pkg_name)
    write_project(project_dir, data)


def _pkg_publish(path):
    src = os.path.abspath(path)
    if not os.path.isdir(src):
        sys.stderr.write(f"devx-pkg: {path!r} is not a directory\n")
        return 1
    name = os.path.basename(src.rstrip(os.sep))
    version = "0.1.0"
    toml = os.path.join(src, "devx.toml")
    if os.path.isfile(toml) and tomllib is not None:
        with open(toml, "rb") as fh:
            data = tomllib.load(fh)
        name = data.get("name", name)
        version = data.get("version", version)
    dest = os.path.join(_registry_dir(), name, version)
    if os.path.exists(dest):
        sys.stderr.write(f"devx-pkg: {name}@{version} is already published\n")
        return 1
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    shutil.copytree(src, dest, ignore=_copy_ignore)
    print(f"published {name}@{version} -> {dest}")
    return 0


def _pkg_search(term):
    hits = [(n, v) for n, v in _registry_entries()
            if term.lower() in n.lower()]
    if not hits:
        print("no matching packages in the local registry "
              f"({_registry_dir()})")
        return 0
    for n, v in hits:
        print(f"{n}@{v}")
    return 0


def _pkg_registry_list():
    entries = _registry_entries()
    if not entries:
        print(f"local registry is empty ({_registry_dir()}); "
              "publish a package with `devx-pkg publish <path>`")
        return 0
    for n, v in entries:
        print(f"{n}@{v}")
    return 0


def _pkg_install(spec):
    name, _, version = spec.partition("@")
    if not name:
        sys.stderr.write(f"devx-pkg: invalid package spec {spec!r}\n")
        return 1
    versions = sorted(v for n, v in _registry_entries() if n == name)
    if not versions:
        sys.stderr.write(f"devx-pkg: {name!r} is not in the local registry "
                         "(try `devx-pkg publish <path>` first)\n")
        return 1
    if version and version not in versions:
        sys.stderr.write(f"devx-pkg: {name}@{version} not found "
                         f"(available: {', '.join(versions)})\n")
        return 1
    version = version or versions[-1]
    src = os.path.join(_registry_dir(), name, version)
    project_dir = os.getcwd()
    data = read_project(project_dir)
    dest = os.path.join(project_dir, "vendor", name)
    if os.path.exists(dest):
        sys.stderr.write(f"devx-pkg: {name!r} is already vendored\n")
        return 1
    os.makedirs(os.path.join(project_dir, "vendor"), exist_ok=True)
    shutil.copytree(src, dest, ignore=_copy_ignore)
    _register_vendor(project_dir, data, name, dest)
    print(f"installed {name}@{version} -> vendor/{name}")
    return 0


# ----------------------------------------------------------------------
# devx-test: run zero-parameter `test_*` functions with the dev backend
# ----------------------------------------------------------------------
def test_main(argv):
    """devx-test [files...] [--filter <substr>] [--list]

    All files are checked together as one program. Every function named
    `test_*` with no required parameters runs in a fresh interpreter; a
    test fails if it raises (e.g. a failed assert) or returns a non-zero
    i64. With no files, tests/*.devx under the cwd is used.
    """
    files = []
    name_filter = None
    list_only = False
    i = 0
    while i < len(argv):
        a = argv[i]
        if a == "--list":
            list_only = True
            i += 1
        elif a == "--filter" and i + 1 < len(argv):
            name_filter = argv[i + 1]
            i += 2
        elif a.startswith("--filter="):
            name_filter = a[len("--filter="):]
            i += 1
        elif a.endswith(".devx"):
            files.append(a)
            i += 1
        else:
            sys.stderr.write(f"devx-test: unknown option {a!r}\n")
            return 2
    if not files:
        tdir = os.path.join(os.getcwd(), "tests")
        if os.path.isdir(tdir):
            files = [os.path.join(tdir, n)
                     for n in sorted(os.listdir(tdir)) if n.endswith(".devx")]
        if not files:
            sys.stderr.write("usage: devx-test <file.devx>... "
                             "[--filter <substr>] [--list]\n")
            return 2
    from cli import check_programs, report_warnings
    from diag import DevxError
    from interpreter import DebugQuit, Interpreter

    try:
        _, checker = check_programs(files)
    except DevxError as exc:
        sys.stderr.write(f"devx-test: error: {exc}\n")
        return 1
    report_warnings(checker)
    info = checker.info()
    by_name = {}
    for key, decl in info["fns"].items():
        if key == decl["name"]:
            by_name[decl["name"]] = decl
    tests = sorted(
        nm for nm, decl in by_name.items()
        if nm.rsplit(".", 1)[-1].startswith("test_")
        and not decl.get("type_params")
        and not [p for p in decl["params"] if p["default"] is None])
    if name_filter is not None:
        tests = [t for t in tests if name_filter in t]
    if list_only:
        for t in tests:
            print(t)
        return 0
    if not tests:
        sys.stderr.write("devx-test: no test functions found (need "
                         "`fn test_*()` with no required parameters)\n")
        return 1
    passed = failed = 0
    for name in tests:
        interp = Interpreter(info)
        try:
            result = interp.call_function(by_name[name], [], None)
        except DebugQuit:
            failed += 1
            print(f"{name.rsplit('.', 1)[-1]} ... FAIL (debugger quit)")
            continue
        except DevxError as exc:
            failed += 1
            print(f"{name.rsplit('.', 1)[-1]} ... FAIL ({exc})")
            continue
        except Exception as exc:
            failed += 1
            print(f"{name.rsplit('.', 1)[-1]} ... ERROR ({type(exc).__name__}: {exc})")
            continue
        if (isinstance(result, int) and not isinstance(result, bool)
                and result != 0):
            failed += 1
            print(f"{name.rsplit('.', 1)[-1]} ... FAIL (returned {result})")
        else:
            passed += 1
            print(f"{name.rsplit('.', 1)[-1]} ... ok")
    print(f"{passed} passed, {failed} failed")
    return 1 if failed else 0


# ----------------------------------------------------------------------
# devx-lint: style/correctness warnings over the checked AST
# ----------------------------------------------------------------------
_PASCAL = re.compile(r"^[A-Z][A-Za-z0-9]*$")
_SNAKE = re.compile(r"^[a-z][a-z0-9_]*$")
_UPPER = re.compile(r"^[A-Z][A-Z0-9]*(_[A-Z0-9]+)*$")


def _lint_todo(path, text):
    out = []
    for i, line in enumerate(text.splitlines(), 1):
        idx = line.find("//")
        if idx < 0:
            continue
        tail = line[idx + 2:]
        for marker in ("TODO", "FIXME", "HACK", "XXX"):
            pos = tail.find(marker)
            if pos >= 0:
                out.append((path, i, idx + 2 + pos + 1, "todo-comment",
                            f"{marker} comment left in source"))
                break
    return out


def _lint_fn_scopes(decl, warn):
    """Scoped unused-variable / unnecessary-mut / unused-parameter checks.

    Walks the checked AST mirroring block scoping. Assignment targets mark
    a binding written (compound ops also read); name expressions mark read.
    """
    scopes = []

    def finish():
        for name, rec in scopes[-1].items():
            if name.startswith("_"):
                continue
            if not rec["read"]:
                code = ("unused-parameter" if rec["kind"] == "param"
                        else "unused-variable")
                what = "parameter" if rec["kind"] == "param" else "variable"
                warn(rec["node"], code, f"{what} {name!r} is never read")
            elif (rec["kind"] == "let" and rec["mutable"]
                    and not rec["written"]):
                warn(rec["node"], "unnecessary-mut",
                     f"variable {name!r} is declared `let mut` "
                     "but never mutated")

    def push():
        scopes.append({})

    def pop():
        finish()
        scopes.pop()

    def declare(name, node, mutable, kind):
        if name:
            scopes[-1][name] = {"read": False, "written": False,
                                "mutable": bool(mutable), "kind": kind,
                                "node": node}

    def find(name):
        for sc in reversed(scopes):
            if name in sc:
                return sc[name]
        return None

    def pattern_bindings(pat, acc):
        if isinstance(pat, dict):
            if pat.get("kind") == "binding" and pat.get("name"):
                acc.append(pat)
            for v in pat.values():
                pattern_bindings(v, acc)
        elif isinstance(pat, list):
            for e in pat:
                pattern_bindings(e, acc)

    def walk_any(v):
        if isinstance(v, dict):
            walk_expr(v)
        elif isinstance(v, (list, tuple)):
            for e in v:
                walk_any(e)

    def walk_children(node):
        for k, v in node.items():
            if k in ("resolved", "file", "line", "col"):
                continue
            walk_any(v)

    def walk_block(node):
        stmts = node.get("body") if isinstance(node, dict) else node
        push()
        for stmt in stmts or []:
            walk_stmt(stmt)
        pop()

    def walk_stmt(node):
        if not isinstance(node, dict):
            return
        kind = node.get("kind")
        if kind == "let":
            walk_expr(node.get("init"))
            declare(node.get("name"), node, node.get("mutable"), "let")
        elif kind == "for":
            walk_expr(node.get("iterable"))
            push()
            declare(node.get("var"), node, node.get("mutable"), "let")
            body = node.get("body") or {}
            stmts = body.get("body") if isinstance(body, dict) else body
            for stmt in stmts or []:
                walk_stmt(stmt)
            pop()
        elif kind == "while":
            walk_expr(node.get("cond"))
            walk_block(node.get("body"))
        elif kind == "return":
            walk_expr(node.get("value"))
        elif kind == "break":
            walk_expr(node.get("value"))
        elif kind == "exprstmt":
            walk_expr(node.get("value"))
        else:
            walk_expr(node)

    def walk_expr(node):
        if not isinstance(node, dict):
            return
        kind = node.get("kind")
        if kind == "block":
            walk_block(node)
        elif kind == "name":
            rec = find(node.get("name"))
            if rec is not None:
                rec["read"] = True
        elif kind == "assign":
            target = node.get("target") or {}
            tkind = target.get("kind")
            if tkind == "name":
                rec = find(target.get("name"))
                if rec is not None:
                    if node.get("op") != "=":
                        rec["read"] = True
                    rec["written"] = True
            elif tkind == "field":
                walk_expr(target.get("receiver"))
            elif tkind == "index":
                walk_expr(target.get("container"))
                walk_expr(target.get("index"))
            walk_expr(node.get("value"))
        elif kind == "if":
            walk_expr(node.get("cond"))
            walk_block(node.get("then"))
            other = node.get("otherwise")
            if isinstance(other, dict):
                if other.get("kind") == "block":
                    walk_block(other)
                else:
                    walk_expr(other)
        elif kind == "match":
            walk_expr(node.get("scrutinee"))
            for arm in node.get("arms") or []:
                binds = []
                pattern_bindings(arm.get("pattern"), binds)
                push()
                for b in binds:
                    declare(b.get("name"), b, False, "let")
                walk_expr(arm.get("guard"))
                walk_expr(arm.get("value"))
                pop()
        elif kind == "loop":
            walk_block(node.get("body"))
        elif kind in ("let", "for", "while", "return", "break", "continue",
                      "exprstmt"):
            walk_stmt(node)
        else:
            walk_children(node)

    push()
    for p in decl.get("params", []):
        declare(p.get("name"), decl, p.get("mutable"), "param")
    if decl.get("body_is_expr"):
        walk_expr(decl.get("body"))
    else:
        walk_block(decl.get("body"))
    pop()


def _lint_warnings(programs):
    out = []

    def warn(node, code, message):
        if isinstance(node, dict):
            out.append((node.get("file"), node.get("line"),
                        node.get("col"), code, message))
        else:
            out.append((None, None, None, code, message))

    used = set()

    def walk_all(v):
        if isinstance(v, dict):
            k = v.get("kind")
            if k in ("call", "method"):
                r = v.get("resolved") or {}
                if r.get("name"):
                    used.add(r["name"])
                if r.get("fn"):
                    used.add(r["fn"])
            elif k == "name" and v.get("name"):
                used.add(v["name"])
            for x in v.values():
                walk_all(x)
        elif isinstance(v, (list, tuple)):
            for x in v:
                walk_all(x)

    for prog in programs:
        walk_all(prog)

    for prog in programs:
        for decl in prog.get("decls", []):
            kind = decl.get("kind")
            name = decl.get("name", "")
            if kind == "struct_decl":
                if not _PASCAL.match(name):
                    warn(decl, "type-name",
                         f"type {name!r} should be PascalCase")
            elif kind == "enum_decl":
                if not _PASCAL.match(name):
                    warn(decl, "type-name",
                         f"enum {name!r} should be PascalCase")
                for var in decl.get("variants", []):
                    vname = var.get("name", "")
                    if not _PASCAL.match(vname):
                        warn(decl, "variant-name",
                             f"variant {vname!r} of {name!r} "
                             "should be PascalCase")
            elif kind == "const_decl":
                if not _UPPER.match(name):
                    warn(decl, "const-name",
                         f"constant {name!r} should be UPPER_SNAKE_CASE")
            elif kind == "fn_decl":
                short = name.split(".")[-1]
                if not _SNAKE.match(short):
                    warn(decl, "fn-name",
                         f"function {name!r} should be snake_case")
                if decl.get("return_type") is None:
                    warn(decl, "missing-return-type",
                         f"function {name!r} has no `-> T` annotation "
                         "(return type is inferred)")
                if ("." not in name and name != "main"
                        and not name.startswith("test_")
                        and name not in used):
                    warn(decl, "unused-function",
                         f"function {name!r} is never called")
                _lint_fn_scopes(decl, warn)
    return out


def lint_main(argv):
    deny = False
    files = []
    for a in argv:
        if a == "--deny-warnings":
            deny = True
        elif a.endswith(".devx"):
            files.append(a)
        else:
            sys.stderr.write(f"devx-lint: unknown option {a!r}\n")
            return 2
    if not files:
        if os.path.isfile(_toml_path(os.getcwd())):
            files = project_sources(os.getcwd(), read_project(os.getcwd()))
        else:
            sys.stderr.write("usage: devx-lint <file.devx>... "
                             "[--deny-warnings]\n")
            return 2
    from cli import check_programs
    from diag import DevxError

    texts = {}
    for pth in files:
        try:
            with open(pth, encoding="utf-8") as fh:
                texts[pth] = fh.read()
        except OSError as exc:
            sys.stderr.write(f"devx-lint: cannot read {pth!r}: {exc}\n")
            return 2
    try:
        programs, _checker = check_programs(files)
    except DevxError as exc:
        sys.stderr.write(f"devx-lint: error: {exc}\n")
        return 1
    warnings = _lint_warnings(programs)
    for pth, text in texts.items():
        warnings.extend(_lint_todo(pth, text))
    warnings.sort(key=lambda w: (w[0] or "", w[1] or 0, w[2] or 0, w[3]))
    for f, ln, cl, code, msg in warnings:
        print(f"{f}:{ln}:{cl}: warning[{code}]: {msg}")
    print(f"{len(warnings)} lint warning(s)")
    return 1 if (deny and warnings) else 0


# ----------------------------------------------------------------------
# devx-doc: Markdown API docs from declarations + preceding // comments
# ----------------------------------------------------------------------
def _doc_comment(lines, decl_line):
    docs = []
    i = decl_line - 2
    while i >= 0:
        stripped = lines[i].strip()
        if not stripped.startswith("//"):
            break
        text = stripped[2:]
        if text.startswith("/"):
            text = text[1:]
        if text.startswith(" "):
            text = text[1:]
        docs.append(text)
        i -= 1
    docs.reverse()
    return "\n".join(docs)


def _fn_signature(decl):
    from typesys import type_str

    modes = {"own": "", "ref": "ref ", "mutref": "mut ref ", "move": "move "}
    params = []
    for p in decl.get("params", []):
        prefix = modes.get(p.get("mode", "own"), "")
        if p.get("mutable") and p.get("mode") == "own":
            prefix = "mut " + prefix
        params.append(f"{prefix}{p['name']}: {type_str(p['ty'])}")
    sig = decl["name"]
    if decl.get("type_params"):
        sig += "<" + ", ".join(decl["type_params"]) + ">"
    sig += "(" + ", ".join(params) + ")"
    if decl.get("return_type") is not None:
        sig += f" -> {type_str(decl['return_type'])}"
    return sig


def _const_value(node):
    if not isinstance(node, dict):
        return "<expr>"
    kind = node.get("kind")
    if kind in ("int", "float", "bool"):
        return str(node.get("value"))
    if kind == "str":
        parts = node.get("parts") or []
        if len(parts) == 1 and parts[0].get("kind") == "lit":
            return '"' + parts[0].get("text", "") + '"'
    return "<expr>"


def doc_main(argv):
    files = []
    out_path = None
    i = 0
    while i < len(argv):
        a = argv[i]
        if a == "-o" and i + 1 < len(argv):
            out_path = argv[i + 1]
            i += 2
        elif a.endswith(".devx"):
            files.append(a)
            i += 1
        else:
            sys.stderr.write(f"devx-doc: unknown option {a!r}\n")
            return 2
    if not files:
        if os.path.isfile(_toml_path(os.getcwd())):
            files = project_sources(os.getcwd(), read_project(os.getcwd()))
        else:
            sys.stderr.write("usage: devx-doc <file.devx>... [-o <file.md>]\n")
            return 2
    from parser import parse_source
    from typesys import type_str

    structs, enums, consts, fns = [], [], [], []
    for path in files:
        try:
            with open(path, encoding="utf-8") as fh:
                text = fh.read()
        except OSError as exc:
            sys.stderr.write(f"devx-doc: cannot read {path!r}: {exc}\n")
            return 2
        lines = text.splitlines()
        prog = parse_source(text, filename=path)
        for decl in prog["decls"]:
            entry = (decl, _doc_comment(lines, decl.get("line") or 1))
            kind = decl.get("kind")
            if kind == "struct_decl":
                structs.append(entry)
            elif kind == "enum_decl":
                enums.append(entry)
            elif kind == "const_decl":
                consts.append(entry)
            elif kind == "fn_decl":
                fns.append(entry)

    md = ["# DEVX API", "",
          "<!-- Generated by devx-doc. Signatures omit default values; "
          "documentation text comes from `//` comments immediately above "
          "each declaration. -->", ""]

    if structs:
        md.append("## Types\n")
        for decl, doc in structs:
            md.append(f"### `{decl['name']}`\n")
            if doc:
                md.append(doc + "\n")
            for f in decl.get("fields", []):
                md.append(f"- `{f['name']}`: `{type_str(f['ty'])}`")
            md.append("")
    if enums:
        md.append("## Enums\n")
        for decl, doc in enums:
            md.append(f"### `{decl['name']}`\n")
            if doc:
                md.append(doc + "\n")
            for var in decl.get("variants", []):
                payload = var.get("payload") or []
                if payload:
                    types = ", ".join(f"`{type_str(t)}`" for t in payload)
                    md.append(f"- `{var['name']}`({types})")
                else:
                    md.append(f"- `{var['name']}`")
            md.append("")
    if consts:
        md.append("## Constants\n")
        for decl, doc in consts:
            md.append(f"### `{decl['name']}` = `{_const_value(decl.get('value'))}`\n")
            if doc:
                md.append(doc + "\n")
            md.append("")
    if fns:
        md.append("## Functions\n")
        for decl, doc in fns:
            md.append(f"### `{_fn_signature(decl)}`\n")
            if doc:
                md.append(doc + "\n")
            md.append("")

    text = "\n".join(md)
    if not text.endswith("\n"):
        text += "\n"
    if out_path:
        with open(out_path, "w", encoding="utf-8") as fh:
            fh.write(text)
        print(f"wrote {out_path}")
    else:
        sys.stdout.write(text)
    return 0


def main(mode, argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if mode == "build":
        return build_main(argv)
    if mode == "pkg":
        return pkg_main(argv)
    if mode == "fmt":
        return fmt_main(argv)
    if mode == "test":
        return test_main(argv)
    if mode == "lint":
        return lint_main(argv)
    if mode == "doc":
        return doc_main(argv)
    raise AssertionError(mode)
