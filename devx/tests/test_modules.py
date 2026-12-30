"""Module system tests: `module`, `import`, `pub`, qualified access.

Semantics under test (interpreter and native backend must agree):
  * Every top-level declaration has a full dotted identity
    (`util.Point`, `util.double`); `pub` gates cross-module access.
  * The CLI auto-loads `import`s (sibling files, dotted directory
    trees, and the built-in stdlib directory); cycles are safe.
  * Cross-module forms: qualified types/consts/fns/enum ctors,
    struct literals, patterns, type-qualified methods, and bare
    names resolved through `pub` + `import`.
  * Private or un-imported access is a checker error; a file whose
    declared module does not match the import path is a load error.
"""

import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from helpers import DEVXC, EXAMPLES, ROOT

GCC = shutil.which("gcc") or shutil.which("cc")

UTIL = """\
module util

pub type Point { x: i64, y: i64 }

pub enum Color { Red(i64), Green, Blue }

pub const LIMIT: i64 = 100

pub fn double(x: i64) -> i64 => x * 2

pub fn make(x: i64, y: i64) -> Point => Point { x: x, y: y }

pub fn Point.neg(p: Point) -> Point => Point { x: -p.x, y: -p.y }

fn helper(x: i64) -> i64 => x + 1
"""


def write_files(tmp, files):
    paths = {}
    for rel, text in files.items():
        p = Path(tmp) / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
        paths[rel] = p
    return paths


def run_cli(args, cwd=None):
    return subprocess.run([sys.executable, str(DEVXC), *args],
                          capture_output=True, text=True, timeout=180,
                          cwd=cwd)


class ModuleConformanceMixin:
    def assert_both(self, files, entry, expected_stdout):
        with tempfile.TemporaryDirectory() as tmp:
            paths = write_files(tmp, files)
            interp = run_cli(["run", str(paths[entry])])
            self.assertEqual(interp.returncode, 0, interp.stderr)
            self.assertEqual(interp.stdout, expected_stdout)
            if GCC:
                out = Path(tmp) / "prog"
                built = run_cli(["build", str(paths[entry]), "-o", str(out)])
                self.assertEqual(built.returncode, 0, built.stderr)
                native = subprocess.run([str(out)], capture_output=True,
                                        text=True, timeout=60)
                self.assertEqual(native.returncode, 0, native.stderr)
                self.assertEqual(native.stdout, expected_stdout)

    def assert_check_fails(self, files, entry, needle, extra=()):
        with tempfile.TemporaryDirectory() as tmp:
            paths = write_files(tmp, files)
            cli_files = [str(paths[entry])] + [str(paths[e]) for e in extra]
            proc = run_cli(["check", *cli_files])
            self.assertNotEqual(proc.returncode, 0, proc.stdout)
            self.assertIn(needle, proc.stderr)


@unittest.skipUnless(GCC, "gcc required for native backend tests")
class TestModulesConformance(ModuleConformanceMixin, unittest.TestCase):
    def test_qualified_access(self):
        main = """\
module app
import util

fn main() -> void {
    let p: util.Point = util.Point { x: 3, y: 4 }
    let q = util.make(10, 20)
    let c: util.Color = util.Color.Red(9)
    let c2 = match c { util.Color.Red(n) => n, _ => 0 }
    let green: util.Color = util.Color.Green
    print(p)
    let neg = util.Point.neg(p)
    print(q.x + q.y)
    print(util.double(neg.x) + util.LIMIT + c2 + len([1, 2]))
    print(green)
    print(neg)
}
"""
        self.assert_both(
            {"util.devx": UTIL, "main.devx": main}, "main.devx",
            "Point { x: 3, y: 4 }\n30\n105\nColor.Green\n"
            "Point { x: -3, y: -4 }\n")

    def test_bare_names_via_import(self):
        main = """\
module app
import util

fn main() -> void {
    let p: Point = make(6, 7)
    print(double(p.x) + LIMIT)
    print(p)
}
"""
        self.assert_both({"util.devx": UTIL, "main.devx": main},
                         "main.devx", "112\nPoint { x: 6, y: 7 }\n")

    def test_stdlib_import_autoloads(self):
        main = """\
module app
import std.mathx

fn main() -> void {
    print(clamp_i64(150, 0, 100))
    print(gcd(48, 36))
}
"""
        self.assert_both({"main.devx": main}, "main.devx", "100\n12\n")

    def test_import_cycle(self):
        a = """\
module a
import b

pub fn fa(x: i64) -> i64 => x + 1
pub fn go(x: i64) -> i64 => b.fb(fa(x))
"""
        b = """\
module b
import a

pub fn fb(x: i64) -> i64 => x * 10
pub fn back(x: i64) -> i64 => a.fa(fb(x))
"""
        main = """\
module app
import a
import b

fn main() -> void {
    print(a.go(4))
    print(b.back(4))
}
"""
        self.assert_both({"a.devx": a, "b.devx": b, "main.devx": main},
                         "main.devx", "50\n41\n")

    def test_dotted_module_path(self):
        deep = """\
module a.b

pub fn triple(x: i64) -> i64 => x * 3
"""
        main = """\
module app
import a.b

fn main() -> void {
    print(a.b.triple(14))
}
"""
        self.assert_both({"a/b.devx": deep, "main.devx": main},
                         "main.devx", "42\n")

    def test_generic_cross_module(self):
        util = """\
module util

pub fn id<T>(x: T) -> T => x
"""
        main = """\
module app
import util

fn main() -> void {
    print(util.id(41) + 1)
    print(util.id("hi"))
}
"""
        self.assert_both({"util.devx": util, "main.devx": main},
                         "main.devx", "42\nhi\n")

    def test_ctor_shorthand_qualified(self):
        main = """\
module app
import util

fn main() -> void {
    let c: util.Color = .Red(3)
    print(c)
}
"""
        self.assert_both({"util.devx": UTIL, "main.devx": main},
                         "main.devx", "Color.Red(3)\n")

    def test_project_example(self):
        interp = run_cli(["run",
                          str(EXAMPLES / "project" / "src" / "main.devx")])
        self.assertEqual(interp.returncode, 0, interp.stderr)
        expected = ("HELLO DEVX\nsum = 10\nclamped = 100\n"
                    "5! = 120, gcd(48, 36) = 12\n")
        self.assertEqual(interp.stdout, expected)
        if GCC:
            with tempfile.TemporaryDirectory() as tmp:
                out = Path(tmp) / "prog"
                built = run_cli(["build",
                                 str(EXAMPLES / "project" / "src" / "main.devx"),
                                 "-o", str(out)])
                self.assertEqual(built.returncode, 0, built.stderr)
                native = subprocess.run([str(out)], capture_output=True,
                                        text=True, timeout=60)
                self.assertEqual(native.stdout, expected)


class TestModuleErrors(ModuleConformanceMixin, unittest.TestCase):
    def test_private_fn_rejected(self):
        main = """\
module app
import util

fn main() -> void { print(util.helper(1)) }
"""
        self.assert_check_fails({"util.devx": UTIL, "main.devx": main},
                                "main.devx", "private")

    def test_private_type_rejected(self):
        util = UTIL.replace("pub type Point", "type Point")
        main = """\
module app
import util

fn main() -> void {
    let p: util.Point = util.Point { x: 1, y: 2 }
    print(p.x)
}
"""
        self.assert_check_fails({"util.devx": util, "main.devx": main},
                                "main.devx", "private")

    def test_missing_import_rejected(self):
        # util.devx is loaded (listed explicitly) but main never imports it.
        main = """\
module app

fn main() -> void { print(util.double(1)) }
"""
        self.assert_check_fails({"util.devx": UTIL, "main.devx": main},
                                "main.devx", "import util", extra=["util.devx"])

    def test_unloaded_module_rejected(self):
        # util.devx is neither imported nor listed: the name is unknown.
        main = """\
module app

fn main() -> void { print(util.double(1)) }
"""
        self.assert_check_fails({"main.devx": main},
                                "main.devx", "unknown variable 'util'")

    def test_bare_private_name_rejected_with_hint(self):
        main = """\
module app
import util

fn main() -> void { print(helper(1)) }
"""
        self.assert_check_fails({"util.devx": UTIL, "main.devx": main},
                                "main.devx", "belongs to module 'util'")

    def test_private_method_rejected(self):
        # Point.secret is not `pub` in UTIL (Point.neg is); calling it
        # on a value from another module must be rejected.
        util = UTIL.replace("pub fn Point.neg", "fn Point.neg")
        main = """\
module app
import util

fn main() -> void {
    let p = util.Point { x: 1, y: 2 }
    print(p.neg())
}
"""
        self.assert_check_fails({"util.devx": util, "main.devx": main},
                                "main.devx", "private")

    def test_module_name_mismatch_rejected(self):
        util = UTIL.replace("module util", "module other")
        main = """\
module app
import util

fn main() -> void { print(util.double(1)) }
"""
        self.assert_check_fails({"util.devx": util, "main.devx": main},
                                "main.devx", "declares `module other`")

    def test_duplicate_type_rejected(self):
        a = "module dup\n\npub type T { x: i64 }\n"
        main = """\
module app
import dup

fn main() -> void {
    let t: dup.T = dup.T { x: 1 }
    print(t.x)
}
"""
        self.assert_check_fails(
            {"a.devx": a, "dup.devx": a, "main.devx": main},
            "main.devx", "already declared", extra=["a.devx"])


if __name__ == "__main__":
    unittest.main()
