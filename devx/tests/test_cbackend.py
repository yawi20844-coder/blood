"""Production-backend (C -> native) conformance tests.

Every example must produce byte-identical stdout on the interpreter
(dev backend) and the native binary (prod backend).  Runtime safety
checks (division by zero, bounds) must also hold natively.
"""

import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from helpers import DEVXC, EXAMPLES, ROOT, run_source

GCC = shutil.which("gcc") or shutil.which("cc")


def build_native(source_path, extra=()):
    tmp = tempfile.mkdtemp()
    out = Path(tmp) / "prog"
    cmd = [sys.executable, str(DEVXC), "build", str(source_path),
           *[str(p) for p in extra], "-o", str(out)]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=180)
    return proc, out


def run_interp(source_path, args=(), extra=()):
    cmd = [sys.executable, str(DEVXC), "run", str(source_path),
           *[str(p) for p in extra], "--", *args]
    return subprocess.run(cmd, capture_output=True, text=True, timeout=120)


class TestConformance(unittest.TestCase):
    def assert_conforms(self, name, args=()):
        interp = run_interp(EXAMPLES / name, args)
        self.assertEqual(interp.returncode, 0, interp.stderr)
        proc, exe = build_native(EXAMPLES / name)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        native = subprocess.run([str(exe), *args], capture_output=True,
                                text=True, timeout=60)
        self.assertEqual(native.returncode, 0, native.stderr)
        self.assertEqual(native.stdout, interp.stdout,
                         f"stdout mismatch for {name}")

    @unittest.skipUnless(GCC, "needs gcc/cc")
    def test_hello(self):
        self.assert_conforms("hello.devx")

    @unittest.skipUnless(GCC, "needs gcc/cc")
    def test_bank(self):
        self.assert_conforms("bank.devx")

    @unittest.skipUnless(GCC, "needs gcc/cc")
    def test_lists_strings(self):
        self.assert_conforms("lists_strings.devx")

    @unittest.skipUnless(GCC, "needs gcc/cc")
    def test_generics(self):
        self.assert_conforms("generics.devx")

    @unittest.skipUnless(GCC, "needs gcc/cc")
    def test_wordcount(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "sample.txt"
            target.write_text("the quick brown fox\njumps over\n",
                              encoding="utf-8")
            self.assert_conforms("wordcount.devx", args=(str(target),))

    @unittest.skipUnless(GCC, "needs gcc/cc")
    def test_project_multi_file(self):
        interp = run_interp(EXAMPLES / "project" / "src" / "main.devx",
                            extra=(EXAMPLES / "project" / "src" / "util.devx",
                                   ROOT / "stdlib" / "mathx.devx"))
        self.assertEqual(interp.returncode, 0, interp.stderr)
        proc, exe = build_native(EXAMPLES / "project" / "src" / "main.devx",
                                 extra=(EXAMPLES / "project" / "src" / "util.devx",
                                        ROOT / "stdlib" / "mathx.devx"))
        self.assertEqual(proc.returncode, 0, proc.stderr)
        native = subprocess.run([str(exe)], capture_output=True, text=True,
                                timeout=60)
        self.assertEqual(native.stdout, interp.stdout)


class TestNativeSafety(unittest.TestCase):
    def build_source(self, source):
        with tempfile.TemporaryDirectory() as tmp:
            prog = Path(tmp) / "prog.devx"
            prog.write_text(source, encoding="utf-8")
            proc, exe = build_native(prog)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            return subprocess.run([str(exe)], capture_output=True, text=True,
                                  timeout=60)

    @unittest.skipUnless(GCC, "needs gcc/cc")
    def test_native_division_by_zero(self):
        native = self.build_source("fn main() -> void { print(1 / 0) }\n")
        self.assertNotEqual(native.returncode, 0)
        self.assertIn("division by zero", native.stderr)

    @unittest.skipUnless(GCC, "needs gcc/cc")
    def test_native_index_out_of_bounds(self):
        native = self.build_source(
            "fn main() -> void {\n let xs = [1]\n print(xs[9])\n}\n")
        self.assertNotEqual(native.returncode, 0)
        self.assertIn("out of bounds", native.stderr)

    @unittest.skipUnless(GCC, "needs gcc/cc")
    def test_native_unwrap_none(self):
        native = self.build_source(
            "fn main() -> void {\n let xs = [1]\n print(xs.get(9).unwrap())\n}\n")
        self.assertNotEqual(native.returncode, 0)
        self.assertIn("unwrap", native.stderr)

    @unittest.skipUnless(GCC, "needs gcc/cc")
    def test_emit_c(self):
        with tempfile.TemporaryDirectory() as tmp:
            c_path = Path(tmp) / "out.c"
            proc = subprocess.run(
                [sys.executable, str(DEVXC), "build",
                 str(EXAMPLES / "hello.devx"), "--emit-c", str(c_path)],
                capture_output=True, text=True, timeout=120)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            text = c_path.read_text(encoding="utf-8")
            self.assertIn("devx_main", text)
            self.assertIn("int main(", text)

    @unittest.skipUnless(GCC, "needs gcc/cc")
    def test_shebang_execution(self):
        with tempfile.TemporaryDirectory() as tmp:
            prog = Path(tmp) / "s.devx"
            prog.write_text('#!/usr/bin/env devxc\n'
                            'fn main() -> void { print("direct") }\n',
                            encoding="utf-8")
            env_path = str(DEVXC.parent)
            import os
            env = dict(os.environ)
            env["PATH"] = env_path + os.pathsep + env.get("PATH", "")
            proc = subprocess.run([sys.executable, str(DEVXC), str(prog)],
                                  capture_output=True, text=True, timeout=60,
                                  env=env)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertIn("direct", proc.stdout)


class TestTools(unittest.TestCase):
    def test_fmt_roundtrip(self):
        src = ("fn main() -> void {\n"
               "if true {\n"
               "print(1)\n"
               "}\n"
               "}\n")
        with tempfile.TemporaryDirectory() as tmp:
            prog = Path(tmp) / "f.devx"
            prog.write_text(src, encoding="utf-8")
            fmt = ROOT / "devx-fmt"
            proc = subprocess.run([sys.executable, str(fmt), str(prog)],
                                  capture_output=True, text=True, timeout=60)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertIn("    print(1)", proc.stdout)
            check = subprocess.run([sys.executable, str(fmt), "--check", str(prog)],
                                   capture_output=True, text=True, timeout=60)
            self.assertEqual(check.returncode, 1)

    def test_pkg_init_and_build(self):
        with tempfile.TemporaryDirectory() as tmp:
            pkg = ROOT / "devx-pkg"
            made = subprocess.run([sys.executable, str(pkg), "init", "demo"],
                                  cwd=tmp, capture_output=True, text=True,
                                  timeout=60)
            self.assertEqual(made.returncode, 0, made.stderr)
            build = ROOT / "devx-build"
            built = subprocess.run([sys.executable, str(build), "demo"],
                                   cwd=tmp, capture_output=True, text=True,
                                   timeout=120)
            self.assertEqual(built.returncode, 0, built.stderr)
            exe = Path(tmp) / "demo" / "demo"
            if exe.exists():
                ran = subprocess.run([str(exe)], capture_output=True,
                                     text=True, timeout=60)
                self.assertIn("hello from demo", ran.stdout)


if __name__ == "__main__":
    unittest.main()
