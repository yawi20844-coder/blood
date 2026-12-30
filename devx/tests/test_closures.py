"""Closure / first-class-function conformance tests.

Semantics under test (both backends must agree byte-for-byte):
  * Lambdas `fn(params) -> T => expr` and `fn(params) -> T { stmts }`
    are values of fat closure type {ctx, fn}; named functions used as
    values get ctx=NULL plus a generated thunk.
  * Captures are by-value snapshots taken at lambda creation. Writes
    through a written capture persist across calls of that closure
    (counter factories), but never alias the outer variable afterwards.
  * Writing a captured variable requires the outer binding to be `mut`.
  * Capturing a non-Copy value moves it out of the enclosing scope.
  * Unannotated lambda parameters are inferred from the expected fn
    type (higher-order parameters, Option.map, ...).
"""

import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from helpers import DEVXC, EXAMPLES, ROOT, check_source, run_source

GCC = shutil.which("gcc") or shutil.which("cc")
FNX = ROOT / "stdlib" / "fnx.devx"


def build_and_run(source, extra_files=()):
    """Build `source` natively and run the binary; return CompletedProcess."""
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


def run_interp_files(paths):
    cmd = [sys.executable, str(DEVXC), "run", *[str(p) for p in paths]]
    return subprocess.run(cmd, capture_output=True, text=True, timeout=120)


class ClosureConformanceMixin:
    def assert_both(self, source, expected_stdout, extra_files=()):
        interp = run_source(source, extra_files=extra_files)
        self.assertEqual(interp.returncode, 0, interp.stderr)
        self.assertEqual(interp.stdout, expected_stdout)
        native = build_and_run(source, extra_files=extra_files)
        self.assertEqual(native.returncode, 0, native.stderr)
        self.assertEqual(native.stdout, expected_stdout)
        self.assertEqual(native.stdout, interp.stdout)


@unittest.skipUnless(GCC, "gcc required for native backend tests")
class TestClosureConformance(ClosureConformanceMixin, unittest.TestCase):
    def test_counter_factory_captures_persist(self):
        src = """
fn make_counter(start: i64) -> fn() -> i64 {
    let mut n = start
    fn() -> i64 {
        n += 1
        n
    }
}

fn main() -> void {
    let c1 = make_counter(10)
    let c2 = make_counter(100)
    print(c1())
    print(c1())
    print(c2())
}
"""
        self.assert_both(src, "11\n12\n101\n")

    def test_capture_is_snapshot(self):
        src = """
fn main() -> void {
    let mut factor = 2
    let scale = fn(x: i64) -> i64 => x * factor
    factor = 10
    print(scale(5))
}
"""
        self.assert_both(src, "10\n")

    def test_immediate_invocation(self):
        src = """
fn main() -> void {
    print((fn(x: i64) -> i64 => x * x)(9))
}
"""
        self.assert_both(src, "81\n")

    def test_parameter_capture_factory(self):
        src = """
fn make_adder(k: i64) -> fn(i64) -> i64 {
    fn(x: i64) -> i64 => x + k
}

fn main() -> void {
    let add5 = make_adder(5)
    print(add5(37))
}
"""
        self.assert_both(src, "42\n")

    def test_per_iteration_captures(self):
        src = """
fn main() -> void {
    let mut fns: [fn() -> i64] = []
    for i in 0..3 {
        let base = i * 10
        fns.push(fn() -> i64 => base + i)
    }
    print(fns[0]())
    print(fns[1]())
    print(fns[2]())
}
"""
        self.assert_both(src, "0\n11\n22\n")

    def test_struct_field_closure_call(self):
        src = """
type Greeter {
    greet: fn(str) -> str,
}

fn main() -> void {
    let g = Greeter { greet: fn(name: str) -> str => "hi " + name }
    print(g.greet("ada"))
}
"""
        self.assert_both(src, "hi ada\n")

    def test_struct_field_write_capture(self):
        src = """
type Counter {
    n: i64,
}

fn main() -> void {
    let mut c = Counter { n: 0 }
    let bump = fn() -> i64 { c.n += 1; c.n }
    print(bump())
    print(bump())
}
"""
        self.assert_both(src, "1\n2\n")

    def test_index_write_capture(self):
        src = """
fn main() -> void {
    let mut xs = [10, 20, 30]
    let set0 = fn(v: i64) -> i64 { xs[0] = v; xs[0] }
    print(set0(99))
    print(set0(7))
}
"""
        self.assert_both(src, "99\n7\n")

    def test_inner_shadow_is_not_a_capture(self):
        src = """
fn main() -> void {
    let x = 5
    let f = fn() -> i64 => { let x = 99; x }
    print(f())
    print(x)
}
"""
        self.assert_both(src, "99\n5\n")

    def test_mut_param_block_lambda(self):
        src = """
fn main() -> void {
    let g = fn(mut acc: i64) -> i64 { acc += 10; acc * 2 }
    print(g(5))
}
"""
        self.assert_both(src, "30\n")

    def test_closure_variable_reassignment(self):
        src = """
fn main() -> void {
    let mut h = fn() -> i64 => 1
    h = fn() -> i64 => 2
    print(h())
}
"""
        self.assert_both(src, "2\n")

    def test_option_map_capturing_lambda(self):
        src = """
fn main() -> void {
    let factor = 10
    let opt = Option.Some(3)
    print(opt.map(fn(v) => v + factor))
}
"""
        self.assert_both(src, "Some(13)\n")

    def test_named_function_as_value(self):
        src = """
fn inc(x: i64) -> i64 {
    x + 1
}

fn apply(f: fn(i64) -> i64, x: i64) -> i64 {
    f(x)
}

fn main() -> void {
    print(apply(inc, 41))
}
"""
        self.assert_both(src, "42\n")

    def test_capture_struct_value(self):
        src = """
type Acc {
    total: i64,
}

fn main() -> void {
    let a = Acc { total: 10 }
    let get = fn() -> i64 => a.total
    print(get())
}
"""
        self.assert_both(src, "10\n")

    def test_fnx_stdlib_higher_order(self):
        src = """
import fnx
fn main() -> void {
    let xs = [1, 2, 3, 4]
    print(map_i64(xs.clone(), fn(x: i64) -> i64 => x * 3))
    print(filter_i64(xs.clone(), fn(x) => x % 2 == 1))
    print(fold_i64(xs, 100, fn(acc, x) => acc - x))
    let mut seen: [i64] = []
    let record = fn(x: i64) -> i64 { seen.push(x); print(seen.len()); x }
    repeat_apply(record, 9, 3)
    print("done")
}
"""
        self.assert_both(src, "[3, 6, 9, 12]\n[1, 3]\n90\n1\n2\n3\ndone\n",
                         extra_files=[FNX])

    def test_closures_example(self):
        files = [EXAMPLES / "closures.devx", FNX]
        interp = run_interp_files(files)
        self.assertEqual(interp.returncode, 0, interp.stderr)
        self.assertTrue(interp.stdout.endswith("closures ok\n"))
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "prog"
            proc = subprocess.run(
                [sys.executable, str(DEVXC), "build",
                 *[str(p) for p in files], "-o", str(out)],
                capture_output=True, text=True, timeout=180)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            native = subprocess.run([str(out)], capture_output=True,
                                    text=True, timeout=60)
        self.assertEqual(native.returncode, 0, native.stderr)
        self.assertEqual(native.stdout, interp.stdout)


class TestClosureCheckerErrors(unittest.TestCase):
    def test_write_capture_requires_mut(self):
        src = """
fn main() -> void {
    let n = 1
    let bad = fn() -> i64 { n = 2; n }
    print(bad())
}
"""
        proc = check_source(src)
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("captured variable", proc.stderr)

    def test_mutating_method_capture_requires_mut(self):
        src = """
fn main() -> void {
    let xs = [1, 2]
    let bad = fn() -> void { xs.push(3) }
    print(bad())
}
"""
        proc = check_source(src)
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("captured variable", proc.stderr)

    def test_noncopy_capture_moves(self):
        src = """
fn main() -> void {
    let xs = [1, 2, 3]
    let g = fn() -> i64 => xs.len()
    print(g())
    print(xs.len())
}
"""
        proc = check_source(src)
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("moved", proc.stderr)

    def test_unannotated_param_needs_expected_type(self):
        src = """
fn main() -> void {
    let f = fn(x) => x + 1
    print(f(1))
}
"""
        proc = check_source(src)
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("needs a type annotation", proc.stderr)

    def test_ref_param_rejected(self):
        src = """
fn main() -> void {
    let f = fn(ref x: i64) -> i64 => x
    print(f(1))
}
"""
        proc = check_source(src)
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("lambda", proc.stderr)

    def test_arity_mismatch_with_expected_type(self):
        src = """
fn apply1(f: fn(i64) -> i64, x: i64) -> i64 {
    f(x)
}

fn main() -> void {
    print(apply1(fn(a: i64, b: i64) -> i64 => a + b, 1))
}
"""
        proc = check_source(src)
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("expected function type", proc.stderr)


if __name__ == "__main__":
    unittest.main()
