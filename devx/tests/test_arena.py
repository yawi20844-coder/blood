"""Arena conformance + escape-rule tests (v0.6.0).

Semantics under test (both backends must agree byte-for-byte):
  * `arena { ... }` scopes native allocations: mark on entry,
    rewind on exit. Interpreter executes the block plainly; the
    checker enforces identical escape rules for both backends.
  * Copy scalars computed inside may be assigned out; heap values
    declared inside may not escape (assignment to outer var,
    mutating method on outer receiver, ref/mutref argument), and
    `return`/`break`/`continue` may not cross the boundary.
  * Measured (native): a 3000-iteration string-churn loop peaks at
    ~10 MB RSS with the arena vs ~842 MB leaking (devx bench notes).
Regressions covered:
  * Plain-function ref/mutref args were passed by value in C where
    the callee expects a pointer (segfault); now `_gen_address`.
  * Checker helper name `_root_name` collided with a pre-existing
    one returning the root node (renamed `_arena_root_name`).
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


class ArenaConformanceMixin:
    def assert_both(self, source, expected_stdout):
        interp = run_source(source)
        self.assertEqual(interp.returncode, 0, interp.stderr)
        self.assertEqual(interp.stdout, expected_stdout)
        native = build_and_run(source)
        self.assertEqual(native.returncode, 0, native.stderr)
        self.assertEqual(native.stdout, expected_stdout)
        self.assertEqual(native.stdout, interp.stdout)


@unittest.skipUnless(GCC, "gcc required for native backend tests")
class TestArenaConformance(ArenaConformanceMixin, unittest.TestCase):
    def test_basic_and_nested(self):
        src = """
fn main() -> void {
    arena {
        let mut acc = ""
        for s in ["x", "yy", "zzz"] {
            acc = acc + s
        }
        print(acc)
        arena {
            let deep = [1, 2, 3]
            print(deep[0] + deep[1] + deep[2])
        }
        print(len(acc))
    }
}
"""
        self.assert_both(src, "xyyzzz\n6\n6\n")

    def test_scalar_results_escape(self):
        src = """
fn word_stats(words: [str]) -> i64 {
    let mut chars = 0
    arena {
        let joined = str_join(words)
        chars = len(joined)
    }
    return chars
}

fn main() -> void {
    print(word_stats(["alpha", "beta", "gamma"]))
}
"""
        self.assert_both(src, "14\n")

    def test_loop_rewind(self):
        src = """
fn main() -> void {
    let mut sink = 0
    let mut i = 0
    while i < 5 {
        arena {
            let mut s = ""
            let mut j = 0
            while j < 50 {
                s = s + "0123456789"
                j = j + 1
            }
            let v = len(s)
            sink = sink + v
        }
        i = i + 1
    }
    print(sink)
}
"""
        self.assert_both(src, "2500\n")

    def test_ref_scalar_and_own_param_inside(self):
        # Includes the ref-call codegen regression (segfault pre-fix).
        src = """
fn get(ref x: i64) -> i64 => x + 1

fn sum(xs: [i64]) -> i64 {
    let mut t = 0
    for x in xs { t = t + x }
    return t
}

fn main() -> void {
    arena {
        let v = 41
        print(get(v))
        let xs = [10, 20, 12]
        print(sum(xs))
    }
}
"""
        self.assert_both(src, "42\n42\n")

    def test_arena_example(self):
        proc = subprocess.run(
            [sys.executable, str(DEVXC), "run",
             str(EXAMPLES / "arena.devx")],
            capture_output=True, text=True, timeout=120)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertTrue(proc.stdout.endswith("arena ok\n"))
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "prog"
            build = subprocess.run(
                [sys.executable, str(DEVXC), "build",
                 str(EXAMPLES / "arena.devx"), "-o", str(out)],
                capture_output=True, text=True, timeout=180)
            self.assertEqual(build.returncode, 0, build.stderr)
            native = subprocess.run([str(out)], capture_output=True,
                                    text=True, timeout=60)
        self.assertEqual(native.returncode, 0, native.stderr)
        self.assertEqual(native.stdout, proc.stdout)


class TestArenaEscapeErrors(unittest.TestCase):
    def test_return_crossing(self):
        src = """
fn f() -> i64 {
    arena {
        let xs = [1, 2, 3]
        return xs[0]
    }
    return 0
}
fn main() -> void { print(f()) }
"""
        proc = check_source(src)
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("cannot cross an arena boundary", proc.stderr)

    def test_assign_heap_local_to_outer(self):
        src = """
fn main() -> void {
    let mut outer = "start"
    arena {
        let local = "scratch-data"
        outer = local
    }
    print(outer)
}
"""
        proc = check_source(src)
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("arena escape", proc.stderr)

    def test_push_local_into_outer_list(self):
        src = """
fn main() -> void {
    let mut xs = ["keep"]
    arena {
        let s = "scratch"
        xs.push(s)
    }
    print(xs)
}
"""
        proc = check_source(src)
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("arena escape", proc.stderr)

    def test_break_crossing(self):
        src = """
fn main() -> void {
    let mut i = 0
    while i < 3 {
        arena {
            break
        }
        i = i + 1
    }
    print(i)
}
"""
        proc = check_source(src)
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("cannot cross an arena boundary", proc.stderr)

    def test_ref_param_heap_local(self):
        src = """
fn get(ref x: str) -> i64 => len(x)
fn main() -> void {
    arena {
        let v = "scratch"
        print(get(v))
    }
}
"""
        proc = check_source(src)
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("arena-local value cannot be passed", proc.stderr)

    def test_mutating_method_stores_local(self):
        src = """
type Box { s: str }
fn Box.put(mut ref b: Box, v: str) -> void { b.s = v }
fn main() -> void {
    let mut b = Box { s: "old" }
    arena {
        let local = "scratch"
        b.put(local)
    }
    print(b.s)
}
"""
        proc = check_source(src)
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("arena escape", proc.stderr)


if __name__ == "__main__":
    unittest.main()
