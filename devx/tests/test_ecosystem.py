"""Ecosystem milestone tests: assertions, stdlib modules, dev-backend
debugging flags, and evaluation-order conformance regressions.

Regression context:
  * assert/assert_eq/assert_ne must behave identically on both backends.
  * stdlib modules (collections/strx/sortx/stats/mathx) must run
    byte-identically under interpreter and native build.
  * C leaves sibling-subexpression evaluation order unspecified; DEVX
    defines left-to-right. The native backend must sequence effectful
    operands (interpolation parts, call args, binary operands, index
    parts) so the backends agree.
  * String *contents* that look like operators (`"-"`, `")"`) must never
    be mistaken for syntax by the parser.
"""

import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from helpers import DEVXC, EXAMPLES, ROOT, check_source, run_source

GCC = shutil.which("gcc") or shutil.which("cc")
STDLIB = [ROOT / "stdlib" / name for name in (
    "collections.devx", "strx.devx", "sortx.devx", "stats.devx", "mathx.devx")]


def build_native_files(paths):
    tmp = tempfile.mkdtemp()
    out = Path(tmp) / "prog"
    cmd = [sys.executable, str(DEVXC), "build",
           *[str(p) for p in paths], "-o", str(out)]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=180)
    return proc, out


def run_interp_files(paths, args=(), stdin=None):
    cmd = [sys.executable, str(DEVXC), "run",
           *[str(p) for p in paths], "--", *args]
    return subprocess.run(cmd, capture_output=True, text=True,
                          timeout=120, input=stdin)


class TestAssertsInterpreter(unittest.TestCase):
    def test_assert_pass(self):
        src = """
fn main() -> i64 {
    assert(1 < 2)
    assert_eq(2 + 2, 4)
    assert_ne(2 + 2, 5)
    assert_eq("devx", "devx")
    0
}
"""
        proc = run_source(src)
        self.assertEqual(proc.returncode, 0, proc.stderr)

    def test_assert_eq_fail_message_and_exit(self):
        src = """
fn main() -> void {
    assert_eq(1, 2)
}
"""
        proc = run_source(src)
        self.assertEqual(proc.returncode, 1)
        self.assertIn("assertion failed: 1 != 2", proc.stderr)

    def test_assert_with_message(self):
        src = """
fn main() -> void {
    assert(false, "budget exceeded")
}
"""
        proc = run_source(src)
        self.assertEqual(proc.returncode, 1)
        self.assertIn("budget exceeded", proc.stderr)

    def test_assert_eq_type_mismatch_rejected(self):
        src = """
fn main() -> void {
    assert_eq(1, "one")
}
"""
        proc = check_source(src)
        self.assertEqual(proc.returncode, 1)
        self.assertIn("same type", proc.stderr)


@unittest.skipUnless(GCC, "gcc required for native backend tests")
class TestAssertsNative(unittest.TestCase):
    def _build_and_run(self, src):
        with tempfile.TemporaryDirectory() as tmp:
            prog = Path(tmp) / "prog.devx"
            prog.write_text(src, encoding="utf-8")
            proc, exe = build_native_files([prog])
            self.assertEqual(proc.returncode, 0, proc.stderr)
            return subprocess.run([str(exe)], capture_output=True,
                                  text=True, timeout=60)

    def test_native_assert_pass(self):
        proc = self._build_and_run("""
fn main() -> void {
    assert_eq(6 * 7, 42)
    print("assertions passed")
}
""")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("assertions passed", proc.stdout)

    def test_native_assert_eq_fail(self):
        proc = self._build_and_run("""
fn main() -> void {
    assert_eq(1, 2)
}
""")
        self.assertEqual(proc.returncode, 1)
        self.assertIn("assertion failed: 1 != 2", proc.stderr)


class TestStdlibConformance(unittest.TestCase):
    def test_ecosystem_example_interpreter(self):
        proc = run_interp_files([EXAMPLES / "ecosystem.devx"] + STDLIB)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("ecosystem demo ok", proc.stdout)

    @unittest.skipUnless(GCC, "gcc required for native backend tests")
    def test_ecosystem_example_native_matches(self):
        interp = run_interp_files([EXAMPLES / "ecosystem.devx"] + STDLIB)
        self.assertEqual(interp.returncode, 0, interp.stderr)
        proc, exe = build_native_files([EXAMPLES / "ecosystem.devx"] + STDLIB)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        native = subprocess.run([str(exe)], capture_output=True,
                                text=True, timeout=60)
        self.assertEqual(native.returncode, 0, native.stderr)
        self.assertEqual(native.stdout, interp.stdout)


ORDER_PROGRAM = """
type Counter {
    n: i64,
}
fn Counter.bump(mut ref c: Counter) -> i64 {
    c.n += 1
    c.n
}
fn Counter.peek(ref c: Counter) -> i64 {
    c.n
}
fn pair(a: i64, b: i64) -> i64 {
    a * 10 + b
}
fn main() -> void {
    let mut c = Counter { n: 0 }
    // Interpolation parts must evaluate left-to-right: bump, then peek.
    print("bump=${c.bump()}, peek=${c.peek()}")
    // Call arguments likewise: left (bump -> 2) then right (peek -> 2).
    print(pair(c.bump(), c.peek()))
    // Binary operands likewise.
    print(c.bump() + c.peek() * 100)
}
"""


class TestEvaluationOrder(unittest.TestCase):
    EXPECTED = "bump=1, peek=1\n22\n303\n"

    def test_interpreter_left_to_right(self):
        proc = run_source(ORDER_PROGRAM)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stdout, self.EXPECTED)

    @unittest.skipUnless(GCC, "gcc required for native backend tests")
    def test_native_left_to_right(self):
        with tempfile.TemporaryDirectory() as tmp:
            prog = Path(tmp) / "prog.devx"
            prog.write_text(ORDER_PROGRAM, encoding="utf-8")
            proc, exe = build_native_files([prog])
            self.assertEqual(proc.returncode, 0, proc.stderr)
            native = subprocess.run([str(exe)], capture_output=True,
                                    text=True, timeout=60)
            self.assertEqual(native.returncode, 0, native.stderr)
            self.assertEqual(native.stdout, self.EXPECTED)


class TestStringContentsAreNotSyntax(unittest.TestCase):
    SRC = """
fn join2(a: str, b: str) -> str {
    a + "-" + b
}
fn main() -> void {
    print("${join2("a", "b")}")
    print(") (- ][ fn")
    assert_eq(") (", ") (")
    print("ok")
}
"""

    def test_interpreter(self):
        proc = run_source(self.SRC)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stdout, "a-b\n) (- ][ fn\nok\n")

    @unittest.skipUnless(GCC, "gcc required for native backend tests")
    def test_native(self):
        with tempfile.TemporaryDirectory() as tmp:
            prog = Path(tmp) / "prog.devx"
            prog.write_text(self.SRC, encoding="utf-8")
            proc, exe = build_native_files([prog])
            self.assertEqual(proc.returncode, 0, proc.stderr)
            native = subprocess.run([str(exe)], capture_output=True,
                                    text=True, timeout=60)
            self.assertEqual(native.stdout, "a-b\n) (- ][ fn\nok\n")


class TestDebugFlags(unittest.TestCase):
    SRC = """
fn add(a: i64, b: i64) -> i64 {
    a + b
}
fn main() -> void {
    print(add(2, 3))
}
"""

    def _run_with(self, extra, stdin=None):
        with tempfile.TemporaryDirectory() as tmp:
            prog = Path(tmp) / "prog.devx"
            prog.write_text(self.SRC, encoding="utf-8")
            cmd = [sys.executable, str(DEVXC), "run", str(prog), *extra]
            return subprocess.run(cmd, capture_output=True, text=True,
                                  timeout=60, input=stdin)

    def test_trace(self):
        proc = self._run_with(["--trace"])
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("call add(2, 3)", proc.stderr)
        self.assertIn("return add = 5", proc.stderr)
        self.assertEqual(proc.stdout, "5\n")

    def test_breakpoint_print_and_continue(self):
        proc = self._run_with(["--break", "add"], stdin="p a\np b\nc\n")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("breakpoint at add", proc.stderr)
        self.assertIn("a = 2", proc.stderr)
        self.assertIn("b = 3", proc.stderr)
        self.assertEqual(proc.stdout, "5\n")

    def test_breakpoint_quit(self):
        proc = self._run_with(["--break=add"], stdin="q\n")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stdout, "")


if __name__ == "__main__":
    unittest.main()


class TestEmptyListElementType(unittest.TestCase):
    """Regression: `let xs: [str] = []` must emit a str-list constructor in
    C, not an i64 one (the checker failed to stamp elem_ty on empty lists
    with an expected type; the backend fell back to i64)."""

    SRC = """
fn main() -> void {
    let mut xs: [str] = []
    xs.push("a")
    xs.push("b")
    print(xs.len())
    print(xs[0] + xs[1])
}
"""

    @unittest.skipUnless(GCC, "gcc required for native backend tests")
    def test_native_conforms(self):
        with tempfile.TemporaryDirectory() as tmp:
            prog = Path(tmp) / "prog.devx"
            prog.write_text(self.SRC, encoding="utf-8")
            proc, exe = build_native_files([prog])
            self.assertEqual(proc.returncode, 0, proc.stderr)
            native = subprocess.run([str(exe)], capture_output=True,
                                    text=True, timeout=60)
            self.assertEqual(native.returncode, 0, native.stderr)
            self.assertEqual(native.stdout, "2\nab\n")

    @unittest.skipUnless(GCC, "gcc required for native backend tests")
    def test_emitted_c_uses_str_list_ctor(self):
        with tempfile.TemporaryDirectory() as tmp:
            prog = Path(tmp) / "prog.devx"
            prog.write_text(self.SRC, encoding="utf-8")
            cfile = Path(tmp) / "prog.c"
            proc = subprocess.run(
                [sys.executable, str(DEVXC), "build", str(prog),
                 "--emit-c", str(cfile)],
                capture_output=True, text=True, timeout=120)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            csrc = cfile.read_text(encoding="utf-8")
            self.assertIn("devx_list_str_new()", csrc)
            self.assertNotIn("devx_list_i64_new()", csrc)
