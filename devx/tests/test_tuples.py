"""Tuple conformance tests (v0.4.0).

Semantics under test (both backends must agree byte-for-byte):
  * Literals `(a, b, ...)`, 1-tuples `(a,)`, indexes `t.0`, flat
    destructuring `let (a, b) = t`.
  * Tuples are immutable values and `Copy` iff every element is.
  * Chained indexes `(1, (2, 3)).1.0` — the lexer must not read
    `1.0` as a float after a `.` (regression).
  * Generic inference through tuple parameters (`fst<T>(p: (T, i64))`)
    binds the concrete element type, not the type variable.
"""

import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from helpers import DEVXC, EXAMPLES, check_source, run_source

GCC = shutil.which("gcc") or shutil.which("cc")


def build_and_run(source):
    with tempfile.TemporaryDirectory() as tmp:
        prog = Path(tmp) / "prog.devx"
        prog.write_text(source, encoding="utf-8")
        out = Path(tmp) / "prog"
        proc = subprocess.run(
            [sys.executable, str(DEVXC), "build", str(prog), "-o", str(out)],
            capture_output=True, text=True, timeout=180)
        if proc.returncode != 0:
            return proc
        return subprocess.run([str(out)], capture_output=True, text=True,
                              timeout=60)


class TupleConformanceMixin:
    def assert_both(self, source, expected_stdout):
        interp = run_source(source)
        self.assertEqual(interp.returncode, 0, interp.stderr)
        self.assertEqual(interp.stdout, expected_stdout)
        native = build_and_run(source)
        self.assertEqual(native.returncode, 0, native.stderr)
        self.assertEqual(native.stdout, expected_stdout)
        self.assertEqual(native.stdout, interp.stdout)


@unittest.skipUnless(GCC, "gcc required for native backend tests")
class TestTupleConformance(TupleConformanceMixin, unittest.TestCase):
    def test_literal_index_and_print(self):
        src = """
fn main() -> void {
    let t = (1, "two", 3.5)
    print(t.0)
    print(t.1)
    print(t.2)
    print(t)
}
"""
        self.assert_both(src, "1\ntwo\n3.5\n(1, two, 3.5)\n")

    def test_destructure(self):
        src = """
fn main() -> void {
    let (a, b, c) = (10, 20, 30)
    print(a + b + c)
    let point = (3, 4)
    let (x, y) = point
    print(x * 10 + y)
}
"""
        self.assert_both(src, "60\n34\n")

    def test_fn_params_and_returns(self):
        src = """
fn swap(p: (i64, str)) -> (str, i64) {
    (p.1, p.0)
}

fn midpoint(a: i64, b: i64) -> (i64, i64) {
    ((a + b) / 2, b - a)
}

fn main() -> void {
    print(swap((7, "seven")))
    print(midpoint(10, 20))
}
"""
        self.assert_both(src, "(seven, 7)\n(15, 10)\n")

    def test_nested_and_chained_index(self):
        src = """
fn main() -> void {
    print((1, (2, 3)).1.0)
    print((1, (2, 3)).1.1)
    let grid = [(1, 2), (3, 4)]
    print(grid[1].0)
    print(grid)
}
"""
        self.assert_both(src, "2\n3\n3\n[(1, 2), (3, 4)]\n")

    def test_one_tuple(self):
        src = """
fn main() -> void {
    let one = (42,)
    print(one.0)
    print(one)
}
"""
        self.assert_both(src, "42\n(42,)\n")

    def test_struct_field_and_generic(self):
        src = """
type Holder {
    pair: (i64, str),
    n: i64,
}

fn fst<T>(p: (T, i64)) -> T {
    p.0
}

fn main() -> void {
    let h = Holder { pair: (5, "five"), n: 1 }
    print(h.pair.1)
    print(fst(("x", 9)))
    print(fst((2.5, 9)))
}
"""
        self.assert_both(src, "five\nx\n2.5\n")

    def test_tuple_capture(self):
        src = """
fn main() -> void {
    let base = (100, 200)
    let get = fn() -> i64 => base.0 + base.1
    print(get())
}
"""
        self.assert_both(src, "300\n")

    def test_equality(self):
        src = """
fn main() -> void {
    print((1, "a") == (1, "a"))
    print((1, "a") == (1, "b"))
    print((1, "a") != (1, "b"))
    print((1, (2, 3)) == (1, (2, 3)))
}
"""
        self.assert_both(src, "true\nfalse\ntrue\ntrue\n")

    def test_annotated_widening(self):
        src = """
fn main() -> void {
    let w: (f64, i64) = (1.5, 2)
    print(w)
    let (a, b): (f64, i64) = (2.5, 3)
    print(a)
    print(b)
}
"""
        self.assert_both(src, "(1.5, 2)\n2.5\n3\n")

    def test_tuples_example(self):
        proc = subprocess.run(
            [sys.executable, str(DEVXC), "run",
             str(EXAMPLES / "tuples.devx")],
            capture_output=True, text=True, timeout=120)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertTrue(proc.stdout.endswith("tuples ok\n"))
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "prog"
            build = subprocess.run(
                [sys.executable, str(DEVXC), "build",
                 str(EXAMPLES / "tuples.devx"), "-o", str(out)],
                capture_output=True, text=True, timeout=180)
            self.assertEqual(build.returncode, 0, build.stderr)
            native = subprocess.run([str(out)], capture_output=True,
                                    text=True, timeout=60)
        self.assertEqual(native.returncode, 0, native.stderr)
        self.assertEqual(native.stdout, proc.stdout)


class TestTupleCheckerErrors(unittest.TestCase):
    def test_index_out_of_range(self):
        src = """
fn main() -> void {
    let t = (1, 2)
    print(t.2)
}
"""
        proc = check_source(src)
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("out of range", proc.stderr)

    def test_named_field_on_tuple(self):
        src = """
fn main() -> void {
    let t = (1, 2)
    print(t.x)
}
"""
        proc = check_source(src)
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("tuple fields are indexes", proc.stderr)

    def test_destructure_arity_mismatch(self):
        src = """
fn main() -> void {
    let (a, b, c) = (1, 2)
    print(a)
}
"""
        proc = check_source(src)
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("cannot destructure", proc.stderr)

    def test_destructure_non_tuple(self):
        src = """
fn main() -> void {
    let (a, b) = 5
    print(a)
}
"""
        proc = check_source(src)
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("cannot destructure", proc.stderr)

    def test_tuple_element_assignment_rejected(self):
        src = """
fn main() -> void {
    let mut t = (1, 2)
    t.0 = 9
    print(t.0)
}
"""
        proc = check_source(src)
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("immutable", proc.stderr)

    def test_void_element_rejected(self):
        src = """
fn main() -> void {
    let t = (print("x"), 1)
    print(t.1)
}
"""
        proc = check_source(src)
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("cannot be void", proc.stderr)

    def test_nested_destructure_not_supported(self):
        src = """
fn main() -> void {
    let t = (1, (2, 3))
    let (a, (b, c)) = t
    print(a)
}
"""
        proc = check_source(src)
        self.assertNotEqual(proc.returncode, 0)
        self.assertTrue(proc.stderr.strip())


if __name__ == "__main__":
    unittest.main()
