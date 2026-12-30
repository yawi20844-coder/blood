"""Tuple/list pattern conformance tests (v0.5.0).

Semantics under test (both backends must agree byte-for-byte):
  * Tuple patterns `(a, b)` destructure like `let (a, b) = t`.
  * List patterns `[]`, `[x]`, `[h, ..t]`, `[..all]` match by exact
    length or prefix + tail; `..rest` binds a new list.
  * Nested patterns mix freely: tuples in lists, lists in tuples,
    tuple payloads in `Some(...)`.
  * Coverage: an all-binding/wildcard tuple pattern and `[..rest]`
    cover their whole type (no `_` arm required).
Regressions covered:
  * Bare constructor patterns crashed the checker (`name` vs
    `variant` key mismatch in the parser).
  * `Option<tuple>` None-constructor generated `o.val = 0;` for a
    struct payload (now compound-literal zero-init); type-definition
    order missed tuple deps of option/result/named (hash-seed flaky);
    result-eq generated a stray `a.val == a.val &&` prefix.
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


class PatternConformanceMixin:
    def assert_both(self, source, expected_stdout):
        interp = run_source(source)
        self.assertEqual(interp.returncode, 0, interp.stderr)
        self.assertEqual(interp.stdout, expected_stdout)
        native = build_and_run(source)
        self.assertEqual(native.returncode, 0, native.stderr)
        self.assertEqual(native.stdout, expected_stdout)
        self.assertEqual(native.stdout, interp.stdout)


@unittest.skipUnless(GCC, "gcc required for native backend tests")
class TestPatternConformance(PatternConformanceMixin, unittest.TestCase):
    def test_tuple_patterns(self):
        src = """
fn main() -> void {
    let p = (1, "two", true)
    print(match p { (1, s, _) => s, _ => "no" })
    print(match (5, 5) { (a, b) if a == b => a, _ => -1 })
    print(match (5, 6) { (a, b) if a == b => a, _ => -1 })
}
"""
        self.assert_both(src, "two\n5\n-1\n")

    def test_tuple_pattern_covers_all(self):
        # (a, b) with only bindings needs no `_` arm.
        src = """
fn main() -> void {
    print(match (3, 4) { (a, b) => a + b })
}
"""
        self.assert_both(src, "7\n")

    def test_list_patterns(self):
        src = """
fn classify(xs: [i64]) -> str {
    match xs {
        [] => "empty",
        [x] => "one",
        [a, b, ..rest] => "two+",
        _ => "other",
    }
}

fn main() -> void {
    print(classify([]))
    print(classify([7]))
    print(classify([7, 8]))
    print(classify([7, 8, 9, 10]))
    print(match [1, 2, 3, 4] { [h, ..t] => h + len(t), _ => 0 })
}
"""
        self.assert_both(src, "empty\none\ntwo+\ntwo+\n4\n")

    def test_rest_binds_tail_list(self):
        src = """
fn main() -> void {
    let xs = [10, 20, 30, 40]
    print(match xs { [h, ..t] => t, _ => [0] })
    print(match xs { [..all] => all, _ => [0] })
}
"""
        # xs is Copy? lists are not Copy; matching twice would move.
        # (kept single-match below instead)
        src = """
fn main() -> void {
    print(match [10, 20, 30, 40] { [h, ..t] => t, _ => [0] })
    print(match [10, 20, 30, 40] { [..all] => len(all) })
}
"""
        self.assert_both(src, "[20, 30, 40]\n4\n")

    def test_nested_patterns(self):
        src = """
fn main() -> void {
    print(match ((1, 2), [10, 20, 30]) {
        ((a, b), [x, ..ys]) => a + b + x + len(ys),
        _ => 0,
    })
    print(match [(1, 2), (3, 4)] { [(a, b), ..] => a + b, _ => 0 })
    let opts: [Option<i64>] = [Some(1), None]
    print(match opts { [Some(x), None, ..] => x, _ => 0 })
}
"""
        self.assert_both(src, "15\n3\n1\n")

    def test_bare_ctor_tuple_payload(self):
        # Regression: bare `Some((a, b))` pattern + Option<tuple>
        # native codegen (compound-literal zero-init).
        src = """
fn main() -> void {
    let r: Option<(i64, i64)> = Some((3, 4))
    print(match r { Some((a, b)) => a * b, None => 0 })
    let n: Option<(i64, i64)> = None
    print(match n { Some((a, b)) => a * b, None => 0 })
    let w: Result<(i64, str), str> = Ok((7, "seven"))
    print(w.unwrap().1)
    let w2: Result<(i64, str), str> = Ok((7, "seven"))
    print(w == w2)
}
"""
        self.assert_both(src, "12\n0\nseven\ntrue\n")

    def test_parenthesized_pattern(self):
        src = """
fn main() -> void {
    print(match 42 { (x) => x + 1 })
    print(match (9,) { (y,) => y, _ => 0 })
}
"""
        self.assert_both(src, "43\n9\n")

    def test_patterns_example(self):
        proc = subprocess.run(
            [sys.executable, str(DEVXC), "run",
             str(EXAMPLES / "patterns.devx")],
            capture_output=True, text=True, timeout=120)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertTrue(proc.stdout.endswith("patterns ok\n"))
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "prog"
            build = subprocess.run(
                [sys.executable, str(DEVXC), "build",
                 str(EXAMPLES / "patterns.devx"), "-o", str(out)],
                capture_output=True, text=True, timeout=180)
            self.assertEqual(build.returncode, 0, build.stderr)
            native = subprocess.run([str(out)], capture_output=True,
                                    text=True, timeout=60)
        self.assertEqual(native.returncode, 0, native.stderr)
        self.assertEqual(native.stdout, proc.stdout)


class TestPatternCheckerErrors(unittest.TestCase):
    def test_tuple_arity(self):
        src = """
fn main() -> void {
    print(match (1, 2) { (a, b, c) => a, _ => 0 })
}
"""
        proc = check_source(src)
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("tuple pattern expects 2", proc.stderr)

    def test_tuple_pattern_on_non_tuple(self):
        src = """
fn main() -> void {
    print(match 5 { (a, b) => a, _ => 0 })
}
"""
        proc = check_source(src)
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("non-tuple", proc.stderr)

    def test_list_pattern_on_non_list(self):
        src = """
fn main() -> void {
    print(match 5 { [a, ..b] => a, _ => 0 })
}
"""
        proc = check_source(src)
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("non-list", proc.stderr)

    def test_rest_must_be_last(self):
        src = """
fn main() -> void {
    print(match [1, 2] { [..xs, x] => x, _ => 0 })
}
"""
        proc = check_source(src)
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("expected ']'", proc.stderr)

    def test_duplicate_binding_rejected(self):
        src = """
fn main() -> void {
    print(match (1, 2) { (a, a) => a, _ => 0 })
}
"""
        proc = check_source(src)
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("already declared", proc.stderr)


if __name__ == "__main__":
    unittest.main()
