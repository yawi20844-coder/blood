"""Growable string builder + linear-time join tests.

Semantics under test (both backends must agree byte-for-byte):
  * `str_join([str]) -> str` is a builtin primitive implemented in
    O(total length) on both backends (one pass, no per-append copying).
  * `stdlib/strb.devx` `Builder` collects fragments and joins once;
    `to_string` borrows (does not consume), so appending may continue.
  * `stdlib/strx.devx` join/reverse/pad use the linear primitives.
  * A user function shadows a builtin of the same name identically on
    both backends (regression: the interpreter used to let the builtin
    win while the checker/native backend used the user function).
"""

import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from helpers import DEVXC, ROOT, check_source, run_source

GCC = shutil.which("gcc") or shutil.which("cc")
STRB = ROOT / "stdlib" / "strb.devx"
STRX = ROOT / "stdlib" / "strx.devx"


def build_and_run(source, extra_files=()):
    with tempfile.TemporaryDirectory() as tmp:
        prog = Path(tmp) / "prog.devx"
        prog.write_text(source, encoding="utf-8")
        out = Path(tmp) / "prog"
        files = [str(prog)] + [str(p) for p in extra_files]
        proc = subprocess.run(
            [sys.executable, str(DEVXC), "build", *files, "-o", str(out)],
            capture_output=True, text=True, timeout=180)
        if proc.returncode != 0:
            return proc
        return subprocess.run([str(out)], capture_output=True, text=True,
                              timeout=60)


class StrbConformanceMixin:
    def assert_both(self, source, expected_stdout, extra_files=()):
        interp = run_source(source, extra_files=extra_files)
        self.assertEqual(interp.returncode, 0, interp.stderr)
        self.assertEqual(interp.stdout, expected_stdout)
        native = build_and_run(source, extra_files=extra_files)
        self.assertEqual(native.returncode, 0, native.stderr)
        self.assertEqual(native.stdout, expected_stdout)
        self.assertEqual(native.stdout, interp.stdout)


@unittest.skipUnless(GCC, "gcc required for native backend tests")
class TestStrBuilderConformance(StrbConformanceMixin, unittest.TestCase):
    def test_builder_basic_and_reuse(self):
        src = """
import std.strb
fn main() -> void {
    let mut b = Builder.new()
    b.push_str("hello")
    b.push_str(" ")
    b.push_str("world")
    print(b.len())
    print(b.to_string())
    b.push_str("!")
    print(b.to_string())
}
"""
        self.assert_both(src, "3\nhello world\nhello world!\n",
                         extra_files=[STRB])

    def test_builder_empty(self):
        src = """
import std.strb
fn main() -> void {
    print("[" + Builder.new().to_string() + "]")
}
"""
        self.assert_both(src, "[]\n", extra_files=[STRB])

    def test_builder_many_fragments(self):
        src = """
import std.strb
fn main() -> void {
    let mut b = Builder.new()
    let mut i: i64 = 0
    while i < 2000 {
        b.push_str("ab")
        i += 1
    }
    print(b.len())
    print(b.to_string().len())
}
"""
        self.assert_both(src, "2000\n4000\n", extra_files=[STRB])

    def test_str_join_builtin(self):
        src = """
fn main() -> void {
    print(str_join(["a", "b", "c"]))
    print(str_join(["only"]))
    let empty: [str] = []
    print("[" + str_join(empty) + "]")
}
"""
        self.assert_both(src, "abc\nonly\n[]\n")

    def test_strx_helpers_still_correct(self):
        src = """
import std.strx
fn main() -> void {
    print(join_strs(["x", "y", "z"], "-"))
    print(join_strs(["one"], "-"))
    print("[" + join_strs([], "-") + "]")
    print(reverse_str("abcde"))
    print("[" + pad_left("hi", 5) + "]")
    print("[" + pad_right("hi", 5) + "]")
    print("[" + pad_left("toolong", 3) + "]")
    print("[" + pad_right("hi", 2) + "]")
}
"""
        self.assert_both(
            src,
            "x-y-z\none\n[]\nedcba\n[   hi]\n[hi   ]\n[toolong]\n[hi]\n",
            extra_files=[STRX])

    def test_user_function_shadows_builtin(self):
        src = """
fn str_join(xs: [str]) -> str {
    "custom"
}

fn main() -> void {
    print(str_join(["a", "b"]))
}
"""
        self.assert_both(src, "custom\n")


class TestStrJoinCheckerErrors(unittest.TestCase):
    def test_str_join_rejects_non_list(self):
        src = """
fn main() -> void {
    print(str_join(5))
}
"""
        proc = check_source(src)
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("expected [str], got i64", proc.stderr)

    def test_str_join_arity(self):
        src = """
fn main() -> void {
    print(str_join())
}
"""
        proc = check_source(src)
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("str_join expects 1 argument(s), got 0", proc.stderr)


if __name__ == "__main__":
    unittest.main()
