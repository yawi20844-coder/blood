"""TITAN test suite (0.1 bootstrap).

Run from the titan/ directory:
    python3 -m unittest discover -s tests -t tests -v

Native (gcc) tests skip automatically when no C compiler is present.
"""

import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
SRC = ROOT / "compiler" / "src"
sys.path.insert(0, str(SRC))

from checker import Checker          # noqa: E402
from diag import TitanError          # noqa: E402
from interp import ExitSignal, Interpreter  # noqa: E402
from lexer import tokenize           # noqa: E402
from parser import parse_source      # noqa: E402
from typesys import mangle, sanitize, type_str  # noqa: E402

TITAN = str(ROOT / "titan")
GCC = shutil.which("gcc") or shutil.which("cc")


def check_sources(sources):
    """sources: list of (filename, source). Returns the Checker."""
    progs = [parse_source(src, filename=name) for name, src in sources]
    chk = Checker(progs)
    chk.check()
    return chk


def run_interp(sources, prog_args=()):
    chk = check_sources(sources)
    interp = Interpreter(chk.info(), prog_args)
    try:
        result = interp.run_main()
    except ExitSignal as exc:
        return exc.code, ""
    return result, None


def capture_main(sources, prog_args=()):
    """Run main() capturing stdout; returns (exit_code, stdout)."""
    import io
    from contextlib import redirect_stdout
    chk = check_sources(sources)
    interp = Interpreter(chk.info(), prog_args)
    buf = io.StringIO()
    code = 0
    with redirect_stdout(buf):
        try:
            result = interp.run_main()
            if isinstance(result, int) and not isinstance(result, bool):
                code = result
        except ExitSignal as exc:
            code = exc.code
    return code, buf.getvalue()


class TmpProject:
    def __init__(self, files):
        self.dir = tempfile.mkdtemp(prefix="titan-test-")
        self.paths = {}
        for name, text in files.items():
            path = os.path.join(self.dir, name)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(text)
            self.paths[name] = path

    def path(self, name):
        return self.paths[name]

    def cleanup(self):
        shutil.rmtree(self.dir, ignore_errors=True)


def cli(*args, cwd=None):
    return subprocess.run([TITAN, *args], capture_output=True, text=True,
                          cwd=cwd, timeout=120)


BASIC = '''module app
fun main() -> void {
    print("hello")
}
'''


class TestLexer(unittest.TestCase):
    def test_keywords_are_idents(self):
        toks = tokenize('fun main() -> void { let x = 1 }', "t.titan")
        kinds = [t.type for t in toks]
        self.assertIn("IDENT", kinds)
        values = [t.value for t in toks if t.type == "IDENT"]
        self.assertIn("fun", values)

    def test_string_interpolation_parts(self):
        toks = tokenize('let s = "a ${1 + 2} b"', "t.titan")
        strs = [t for t in toks if t.type == "STR"]
        self.assertEqual(len(strs), 1)
        parts = strs[0].value
        self.assertEqual(parts[0], ("lit", "a "))
        self.assertEqual(parts[1][0], "expr")
        self.assertEqual(parts[2], ("lit", " b"))

    def test_comments_skipped(self):
        toks = tokenize("let x = 1 // comment\nlet y = 2", "t.titan")
        values = [t.value for t in toks]
        self.assertNotIn("comment", values)

    def test_unterminated_string_fails(self):
        with self.assertRaises(TitanError):
            tokenize('let s = "abc', "t.titan")


class TestParser(unittest.TestCase):
    def test_module_and_imports(self):
        prog = parse_source("module a.b\nimport c.d\n", "t.titan")
        self.assertEqual(prog["module"], "a.b")
        self.assertEqual(prog["imports"], ["c.d"])

    def test_decls_and_defer(self):
        src = '''module app
pub record P { x: i64 }
pub enum E { A(i64), B }
pub const K: i64 = 3
fun main() -> void {
    defer print("x")
    let p = P { x: 1 }
}
'''
        prog = parse_source(src, "t.titan")
        kinds = [d["kind"] for d in prog["decls"]]
        self.assertEqual(kinds, ["record_decl", "enum_decl",
                                 "const_decl", "fun_decl"])
        main = prog["decls"][-1]
        self.assertEqual(main["body"]["body"][0]["kind"], "defer")

    def test_params_modes(self):
        prog = parse_source(
            "fun f(own a: i64, ref b: i64, mut ref c: i64) -> void { }",
            "t.titan")
        modes = [p["mode"] for p in prog["decls"][0]["params"]]
        self.assertEqual(modes, ["own", "ref", "mutref"])

    def test_bare_ctor_shorthand_parses(self):
        prog = parse_source(
            "fun f() -> void { let xs = [.Point, .Circle(1.0)] }",
            "t.titan")
        body = prog["decls"][0]["body"]["body"][0]
        elems = body["init"]["elements"]
        self.assertEqual([e["kind"] for e in elems],
                         ["ctor_shorthand", "ctor_shorthand"])
        self.assertEqual(elems[0]["args"], [])


class TestCheckerPass(unittest.TestCase):
    def test_basic(self):
        chk = check_sources([("a.titan", BASIC)])
        self.assertTrue(chk.entry_name.endswith("main"))

    def test_modules_visibility_pub(self):
        util = '''module util
pub fun double(x: i64) -> i64 => x * 2
fun secret(x: i64) -> i64 => x + 1
pub record Point { x: i64, y: i64 }
'''
        app = '''module app
import util
fun main() -> void {
    let p: util.Point = util.Point { x: 1, y: 2 }
    print(util.double(p.x))
}
'''
        check_sources([("u.titan", util), ("m.titan", app)])

    def test_generics_inference(self):
        src = '''module app
fun id<T>(x: T) -> T => x
fun main() -> void {
    print(id(41) + 1)
}
'''
        check_sources([("a.titan", src)])

    def test_match_exhaustive(self):
        src = '''module app
enum C { R(i64), G }
fun main() -> void {
    let c: C = .R(3)
    let n = match c { .R(v) => v, .G => 0 }
    print(n)
}
'''
        check_sources([("a.titan", src)])

    def test_ref_params(self):
        src = '''module app
fun bump(mut ref x: i64) -> void { x += 1 }
fun main() -> void {
    let mut n: i64 = 1
    bump(n)
    print(n)
}
'''
        check_sources([("a.titan", src)])

    def test_copy_match_binds_do_not_move(self):
        src = '''module app
record P { x: i64, y: i64 }
fun main() -> void {
    let p = P { x: 1, y: 2 }
    let s = match p { P { x, y: _ } => x, _ => 0 }
    print(p.x + s)
}
'''
        check_sources([("a.titan", src)])


class TestCheckerFail(unittest.TestCase):
    def assert_rejected(self, src, *substrings, files=None):
        sources = files or [("a.titan", src)]
        with self.assertRaises(TitanError) as cm:
            check_sources(sources)
        msg = str(cm.exception)
        for sub in substrings:
            self.assertIn(sub, msg)

    def test_type_mismatch(self):
        self.assert_rejected(
            'module app\nfun main() -> void { let x: i64 = "s" }',
            "expected i64, got str")

    def test_use_after_move(self):
        src = '''module app
record P { x: i64 }
fun take(p: P) -> i64 => p.x
fun main() -> void {
    let p = P { x: 1 }
    let a = take(p)
    print(take(p))
}
'''
        self.assert_rejected(src, "use of moved value")

    def test_private_access(self):
        util = "module util\nfun helper(x: i64) -> i64 => x\n"
        app = '''module app
import util
fun main() -> void { print(util.helper(1)) }
'''
        self.assert_rejected(None, "private",
                             files=[("u.titan", util), ("m.titan", app)])

    def test_unknown_name(self):
        self.assert_rejected(
            "module app\nfun main() -> void { print(nope) }",
            "unknown variable or type")

    def test_non_exhaustive_match(self):
        src = '''module app
enum C { R(i64), G }
fun main() -> void {
    let c: C = .G
    let n = match c { .R(v) => v }
    print(n)
}
'''
        self.assert_rejected(src, "non-exhaustive")

    def test_ref_arg_must_be_variable(self):
        src = '''module app
fun bump(mut ref x: i64) -> void { x += 1 }
fun main() -> void { bump(41) }
'''
        self.assert_rejected(src, "must be a variable")

    def test_immutable_assignment(self):
        src = '''module app
fun main() -> void {
    let x = 1
    x = 2
}
'''
        self.assert_rejected(src, "immutable")

    def test_wrong_arity(self):
        src = '''module app
fun f(a: i64) -> i64 => a
fun main() -> void { print(f(1, 2)) }
'''
        self.assert_rejected(src, "expects 1 argument")


class TestInterp(unittest.TestCase):
    def run_src(self, src, prog_args=()):
        return capture_main([("a.titan", src)], prog_args)

    def test_hello(self):
        code, out = self.run_src(BASIC)
        self.assertEqual((code, out), (0, "hello\n"))

    def test_defer_lifo_and_on_return(self):
        src = '''module app
fun helper() -> i64 {
    defer print("first-registered")
    defer print("second-registered")
    return 7
}
fun main() -> void {
    print(helper())
    print("end")
}
'''
        code, out = self.run_src(src)
        self.assertEqual(out, "second-registered\nfirst-registered\n"
                              "7\nend\n")

    def test_match_and_records(self):
        src = '''module app
record P { x: i64, y: i64 }
enum C { R(i64), G }
fun main() -> void {
    let p = P { x: 3, y: 4 }
    let c: C = .R(9)
    let n = match c { .R(v) => v, .G => 0 }
    print(p)
    print(n + p.x)
}
'''
        code, out = self.run_src(src)
        self.assertEqual(out, "P { x: 3, y: 4 }\n12\n")

    def test_lists(self):
        src = '''module app
fun main() -> void {
    let mut xs: [i64] = [1, 2, 3]
    xs.push(4)
    print(len(xs))
    print(xs.pop())
    print(xs.get(0))
    print(sep_ids(xs))
}
fun sep_ids(xs: [i64]) -> str {
    let mut s = ""
    for x in xs {
        s += "${x} "
    }
    s
}
'''
        code, out = self.run_src(src)
        self.assertEqual(out, "4\nSome(4)\nSome(1)\n1 2 3 \n")

    def test_while_break_continue(self):
        src = '''module app
fun main() -> void {
    let mut i: i64 = 0
    let mut total: i64 = 0
    while i < 10 {
        i += 1
        if i == 3 {
            continue
        }
        if i == 6 {
            break
        }
        total += i
    }
    print(total)
}
'''
        code, out = self.run_src(src)
        self.assertEqual(out, "12\n")  # 1+2+4+5

    def test_string_ops_and_slice(self):
        src = '''module app
fun main() -> void {
    let s = "hello world"
    print(s[0..5])
    print(s.upper())
    print(len(s))
    print("${s}!")
}
'''
        code, out = self.run_src(src)
        self.assertEqual(out, "hello\nHELLO WORLD\n11\nhello world!\n")

    def test_mut_ref_param(self):
        src = '''module app
fun inc(mut ref x: i64) -> void { x += 1 }
fun main() -> void {
    let mut n: i64 = 41
    inc(n)
    print(n)
}
'''
        code, out = self.run_src(src)
        self.assertEqual(out, "42\n")

    def test_result_option(self):
        src = '''module app
fun div(a: i64, b: i64) -> Result<i64, str> {
    if b == 0 {
        return .Err("div0")
    }
    .Ok(a / b)
}
fun main() -> void {
    print(div(10, 2))
    print(div(1, 0).unwrap_or(-1))
    let o: Option<i64> = .Some(5)
    print(o.unwrap_or(0))
}
'''
        code, out = self.run_src(src)
        self.assertEqual(out, "Ok(5)\n-1\n5\n")

    def test_args_builtin(self):
        src = '''module app
fun main() -> void {
    for a in args() {
        print(a)
    }
}
'''
        code, out = self.run_src(src, ("one", "two"))
        self.assertEqual(out, "one\ntwo\n")

    def test_exit_code(self):
        src = "module app\nfun main() -> void { exit(3) }\n"
        code, out = self.run_src(src)
        self.assertEqual(code, 3)

    def test_tuple(self):
        src = '''module app
fun main() -> void {
    let (a, b) = (3, 4)
    print(a * a + b * b)
}
'''
        code, out = self.run_src(src)
        self.assertEqual(out, "25\n")

    def test_generics_run(self):
        src = '''module app
fun id<T>(x: T) -> T => x
fun main() -> void {
    print(id(41) + 1)
    print(id("ok"))
}
'''
        code, out = self.run_src(src)
        self.assertEqual(out, "42\nok\n")


class TestStdlib(unittest.TestCase):
    def run_with_std(self, main_src):
        files = [("main.titan", main_src),
                 ("collections.titan",
                  (ROOT / "std" / "collections.titan").read_text()),
                 ("math.titan",
                  (ROOT / "std" / "math.titan").read_text()),
                 ("strings.titan",
                  (ROOT / "std" / "strings.titan").read_text()),
                 ("core.titan",
                  (ROOT / "std" / "core.titan").read_text())]
        # module names must match file-declared modules
        renamed = []
        for name, src in files:
            if name == "collections.titan":
                pass
            renamed.append((name, src))
        return capture_main(renamed)

    def test_collections_math(self):
        src = '''module app
import collections
import math
fun main() -> void {
    let xs: [i64] = [3, 1, 4, 1, 5, 9, 2, 6]
    print(collections.sum_i64(xs))
    print(collections.max_i64(xs))
    print(collections.min_i64(xs))
    print(collections.contains_i64(xs, 9))
    print(collections.count_gt(xs, 4))
    print(math.gcd(48, 36))
    print(math.pow_i(2, 10))
    print(math.factorial(6))
    print(math.isqrt(17))
}
'''
        code, out = self.run_with_std(src)
        self.assertEqual(out, "31\n9\n1\ntrue\n3\n12\n1024\n720\n4\n")

    def test_strings_core(self):
        src = '''module app
import strings
import core
fun main() -> void {
    print(strings.repeat("ab", 3))
    let parts: [str] = ["a", "b", "c"]
    print(strings.join(parts, "-"))
    print(strings.starts_with("titan", "ti"))
    print(strings.ends_with("titan", "an"))
    print(strings.count_char("banana", "a"))
    print(core.clamp_i64(150, 0, 100))
    print(core.abs_i64(-7))
}
'''
        code, out = self.run_with_std(src)
        self.assertEqual(out, "ababab\na-b-c\ntrue\ntrue\n3\n100\n7\n")


@unittest.skipUnless(GCC, "gcc required for native tests")
class TestNative(unittest.TestCase):
    def build_and_run(self, files, entry):
        proj = TmpProject(files)
        try:
            exe = os.path.join(proj.dir, "prog")
            proc = cli("build", proj.path(entry), "-o", exe, cwd=proj.dir)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            run = subprocess.run([exe], capture_output=True, text=True,
                                 timeout=60)
            return run.returncode, run.stdout
        finally:
            proj.cleanup()

    def test_native_matches_interp(self):
        src = '''module app
record P { x: i64, y: i64 }
enum C { R(i64), G }
fun fib(n: i64) -> i64 {
    if n < 2 { return n }
    fib(n - 1) + fib(n - 2)
}
fun main() -> void {
    defer print("cleanup")
    let p = P { x: 3, y: 4 }
    let c: C = .R(9)
    let n = match c { .R(v) => v, .G => 0 }
    print(p)
    print(fib(15))
    print(n + p.x)
    let mut xs: [i64] = [1, 2, 3]
    xs.push(4)
    print(xs.pop())
    print("pi~${3.14159 * 2.0}")
}
'''
        files = {"main.titan": src}
        code_i, out_i = capture_main([("main.titan", src)])
        code_n, out_n = self.build_and_run(files, "main.titan")
        self.assertEqual(code_n, 0)
        self.assertEqual(out_i, out_n)
        self.assertIn("cleanup\n", out_n)

    def test_native_stdlib_import(self):
        files = {
            "main.titan": '''module app
import math
fun main() -> void {
    print(math.gcd(1071, 462))
}
''',
        }
        code, out = self.build_and_run(files, "main.titan")
        self.assertEqual((code, out), (0, "21\n"))

    def test_native_string_compound_assign(self):
        files = {
            "main.titan": '''module app
import strings
fun main() -> void {
    print(strings.repeat("ab", 3))
    let mut s = "x"
    s += "y"
    print(s)
}
''',
        }
        code_i, out_i = capture_main(
            [("main.titan", files["main.titan"]),
             ("strings.titan",
              (ROOT / "std" / "strings.titan").read_text())])
        code_n, out_n = self.build_and_run(files, "main.titan")
        self.assertEqual((code_n, out_n), (0, "ababab\nxy\n"))
        self.assertEqual(out_i, out_n)

    def test_native_examples(self):
        for name in ("hello.titan", "fib.titan", "match.titan"):
            src = (ROOT / "examples" / name).read_text()
            code_n, out_n = self.build_and_run({name: src}, name)
            code_i, out_i = capture_main([(name, src)])
            self.assertEqual(out_i, out_n, name)
            self.assertEqual(code_n, 0, name)


class TestCLI(unittest.TestCase):
    def test_version(self):
        proc = cli("--version")
        self.assertEqual(proc.returncode, 0)
        self.assertIn("titan 0.1.0", proc.stdout)

    def test_run_and_check(self):
        proj = TmpProject({"main.titan": BASIC})
        try:
            run = cli("run", proj.path("main.titan"), cwd=proj.dir)
            self.assertEqual((run.returncode, run.stdout), (0, "hello\n"))
            chk = cli("check", proj.path("main.titan"), cwd=proj.dir)
            self.assertEqual(chk.returncode, 0, chk.stderr)
        finally:
            proj.cleanup()

    def test_check_failure_exit_code(self):
        proj = TmpProject({"bad.titan":
                           "module app\nfun main() -> void { print(nope) }\n"})
        try:
            chk = cli("check", proj.path("bad.titan"), cwd=proj.dir)
            self.assertEqual(chk.returncode, 1)
            self.assertIn("unknown variable or type", chk.stderr)
        finally:
            proj.cleanup()

    def test_new_scaffold_runs(self):
        with tempfile.TemporaryDirectory() as td:
            proc = cli("new", "demo", cwd=td)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            run = cli("run", os.path.join(td, "demo", "main.titan"),
                      cwd=os.path.join(td, "demo"))
            self.assertEqual(run.returncode, 0, run.stderr)
            self.assertIn("hello from demo", run.stdout)

    def test_test_command(self):
        src = '''module t
fun test_math() -> void {
    if 1 + 1 != 2 {
        exit(1)
    }
}
fun test_fail() -> void {
    exit(2)
}
'''
        proj = TmpProject({"t.titan": src})
        try:
            proc = cli("test", proj.path("t.titan"), cwd=proj.dir)
            self.assertEqual(proc.returncode, 1)
            self.assertIn("1 passed, 1 failed", proc.stdout)
            listed = cli("test", proj.path("t.titan"), "--list",
                         cwd=proj.dir)
            self.assertIn("test_math", listed.stdout)
        finally:
            proj.cleanup()

    def test_run_with_args(self):
        src = '''module app
fun main() -> void {
    for a in args() {
        print("arg:${a}")
    }
}
'''
        proj = TmpProject({"main.titan": src})
        try:
            proc = cli("run", proj.path("main.titan"), "--", "x", "y",
                       cwd=proj.dir)
            self.assertEqual(proc.stdout, "arg:x\narg:y\n")
        finally:
            proj.cleanup()

    def test_fmt_normalizes(self):
        proj = TmpProject({"main.titan": BASIC + "   \n\n"})
        try:
            path = proj.path("main.titan")
            proc = cli("fmt", path, cwd=proj.dir)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            text = pathlib.Path(path).read_text()
            self.assertFalse(any(ln.endswith(" ") or ln.endswith("\t")
                                 for ln in text.split("\n")))
        finally:
            proj.cleanup()

    def test_implicit_run(self):
        proj = TmpProject({"main.titan": BASIC})
        try:
            proc = cli(proj.path("main.titan"), cwd=proj.dir)
            self.assertEqual((proc.returncode, proc.stdout), (0, "hello\n"))
        finally:
            proj.cleanup()


class TestTypesys(unittest.TestCase):
    def test_sanitize_and_mangle(self):
        self.assertEqual(sanitize("util.Point"), "util_Point")
        self.assertIn("list", mangle(("list", ("i64",))))
        self.assertEqual(type_str(("i64",)), "i64")


class TestExamples(unittest.TestCase):
    def test_examples_run(self):
        expected = {
            "hello.titan": "sum 1..4 = 10\n",
            "fib.titan": "fib(15) = 610\n",
            "match.titan": "point area=0.0\n",
        }
        for name, tail in expected.items():
            src = (ROOT / "examples" / name).read_text()
            code, out = capture_main([(name, src)])
            self.assertEqual(code, 0, name)
            self.assertTrue(out.endswith(tail), (name, out))

    def test_project_example(self):
        path = str(ROOT / "examples" / "project" / "src" / "main.titan")
        proc = cli("run", path)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("sum = 60", proc.stdout)
        self.assertIn("gcd(48, 36) = 12", proc.stdout)


if __name__ == "__main__":
    unittest.main()
