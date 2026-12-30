"""Tests for the ecosystem companion tools: devx-test, devx-lint, devx-doc,
and the devx-pkg local registry (publish/search/install). All offline.
"""

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from helpers import ROOT

DEVX_TEST = ROOT / "devx-test"
DEVX_LINT = ROOT / "devx-lint"
DEVX_DOC = ROOT / "devx-doc"
DEVX_PKG = ROOT / "devx-pkg"
DEVXC = ROOT / "devxc"


def run_tool(tool, args, cwd=None, env=None):
    full_env = dict(os.environ)
    if env:
        full_env.update(env)
    return subprocess.run([sys.executable, str(tool), *args],
                          capture_output=True, text=True, timeout=120,
                          cwd=cwd, env=full_env)


def write(tmp, name, text):
    p = Path(tmp) / name
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")
    return p


class TestDevxTest(unittest.TestCase):
    SRC = """
module main

fn helper(x: i64) -> i64 {
    x + 1
}

fn test_passes() -> void {
    assert_eq(helper(1), 2)
}

fn test_fails() -> void {
    assert_eq(helper(1), 99)
}

fn main() -> void { }
"""

    def test_pass_fail_and_exit_codes(self):
        with tempfile.TemporaryDirectory() as tmp:
            prog = write(tmp, "t.devx", self.SRC)
            proc = run_tool(DEVX_TEST, [str(prog)])
            self.assertEqual(proc.returncode, 1, proc.stderr)
            self.assertIn("test_passes ... ok", proc.stdout)
            self.assertIn("test_fails ... FAIL", proc.stdout)
            self.assertIn("1 passed, 1 failed", proc.stdout)

    def test_filter(self):
        with tempfile.TemporaryDirectory() as tmp:
            prog = write(tmp, "t.devx", self.SRC)
            proc = run_tool(DEVX_TEST, [str(prog), "--filter", "passes"])
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertIn("1 passed, 0 failed", proc.stdout)

    def test_list(self):
        with tempfile.TemporaryDirectory() as tmp:
            prog = write(tmp, "t.devx", self.SRC)
            proc = run_tool(DEVX_TEST, [str(prog), "--list"])
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertIn("test_fails", proc.stdout)
            self.assertIn("test_passes", proc.stdout)

    def test_no_tests_found(self):
        with tempfile.TemporaryDirectory() as tmp:
            prog = write(tmp, "t.devx", "fn main() -> void { }\n")
            proc = run_tool(DEVX_TEST, [str(prog)])
            self.assertEqual(proc.returncode, 1)


class TestDevxLint(unittest.TestCase):
    SRC = """
module main
// TODO: clean this up

const max_size: i64 = 3

fn BadName(unused_param: i64) -> i64 {
    let unused_var = 5
    let mut never_mutated = 7
    never_mutated
}

fn main() -> void {
    print(BadName(1))
}
"""

    def test_warnings_reported(self):
        with tempfile.TemporaryDirectory() as tmp:
            prog = write(tmp, "linty.devx", self.SRC)
            proc = run_tool(DEVX_LINT, [str(prog)])
            self.assertEqual(proc.returncode, 0, proc.stderr)
            for code in ("todo-comment", "const-name", "fn-name",
                         "unused-parameter", "unused-variable",
                         "unnecessary-mut"):
                self.assertIn(f"warning[{code}]", proc.stdout)

    def test_deny_warnings_exit_code(self):
        with tempfile.TemporaryDirectory() as tmp:
            prog = write(tmp, "linty.devx", self.SRC)
            proc = run_tool(DEVX_LINT, [str(prog), "--deny-warnings"])
            self.assertEqual(proc.returncode, 1)

    def test_clean_program_has_no_warnings(self):
        with tempfile.TemporaryDirectory() as tmp:
            prog = write(tmp, "clean.devx", """
module main

fn add(a: i64, b: i64) -> i64 {
    a + b
}

fn main() -> void {
    print(add(1, 2))
}
""")
            proc = run_tool(DEVX_LINT, [str(prog)])
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertIn("0 lint warning(s)", proc.stdout)


class TestDevxDoc(unittest.TestCase):
    SRC = """
module main

// A 2D point.
type Point {
    x: i64,
    y: i64,
}

/// How fast to run.
enum Speed {
    Slow,
    Fast(i64),
}

const MAX_STEPS: i64 = 255

// Squared distance from the origin.
fn Point.dist2(ref p: Point) -> i64 {
    p.x * p.x + p.y * p.y
}

fn main() -> void { }
"""

    def test_markdown_output(self):
        with tempfile.TemporaryDirectory() as tmp:
            prog = write(tmp, "docy.devx", self.SRC)
            proc = run_tool(DEVX_DOC, [str(prog)])
            self.assertEqual(proc.returncode, 0, proc.stderr)
            out = proc.stdout
            self.assertIn("# DEVX API", out)
            self.assertIn("### `Point`", out)
            self.assertIn("A 2D point.", out)
            self.assertIn("- `x`: `i64`", out)
            self.assertIn("### `Speed`", out)
            self.assertIn("- `Fast`(`i64`)", out)
            self.assertIn("`MAX_STEPS` = `255`", out)
            self.assertIn("### `Point.dist2(ref p: Point) -> i64`", out)
            self.assertIn("Squared distance from the origin.", out)


class TestPkgRegistry(unittest.TestCase):
    LIB = """
module main

fn plus_one(x: i64) -> i64 {
    x + 1
}
"""

    def test_publish_search_install_roundtrip(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            registry = root / "registry"
            lib = root / "mylib"
            write(root, "mylib/src/main.devx", self.LIB)
            write(root, "mylib/devx.toml",
                  'name = "mylib"\nversion = "1.2.0"\n'
                  'entry = "src/main.devx"\nsources = ["src/main.devx"]\n')
            env = {"DEVX_REGISTRY": str(registry)}

            pub = run_tool(DEVX_PKG, ["publish", str(lib)], env=env)
            self.assertEqual(pub.returncode, 0, pub.stderr)
            self.assertIn("published mylib@1.2.0", pub.stdout)

            again = run_tool(DEVX_PKG, ["publish", str(lib)], env=env)
            self.assertEqual(again.returncode, 1)

            search = run_tool(DEVX_PKG, ["search", "my"], env=env)
            self.assertEqual(search.returncode, 0, search.stderr)
            self.assertIn("mylib@1.2.0", search.stdout)

            listing = run_tool(DEVX_PKG, ["registry"], env=env)
            self.assertIn("mylib@1.2.0", listing.stdout)

            app = root / "app"
            write(root, "app/src/main.devx",
                  "module main\n\nfn main() -> void {\n"
                  "    print(plus_one(41))\n}\n")
            write(root, "app/devx.toml",
                  'name = "app"\nentry = "src/main.devx"\n'
                  'sources = ["src/main.devx"]\n')
            inst = run_tool(DEVX_PKG, ["install", "mylib"],
                            cwd=str(app), env=env)
            self.assertEqual(inst.returncode, 0, inst.stderr)
            self.assertTrue((app / "vendor" / "mylib" / "src" / "main.devx")
                            .is_file())

            run = subprocess.run(
                [sys.executable, str(DEVXC), "run", "src/main.devx",
                 "vendor/mylib/src/main.devx"],
                capture_output=True, text=True, timeout=60, cwd=str(app))
            self.assertEqual(run.returncode, 0, run.stderr)
            self.assertEqual(run.stdout, "42\n")


if __name__ == "__main__":
    unittest.main()
