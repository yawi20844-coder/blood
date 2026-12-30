"""End-to-end tests for the Aegis interpreter.

Run with:  python3 -m unittest discover -s tests -v
       or: make test
"""

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
AEGIS = ROOT / "aegis"
EXAMPLES = ROOT / "examples"


def run_source(source, args=()):
    with tempfile.TemporaryDirectory() as tmp:
        prog = Path(tmp) / "prog.aegis"
        prog.write_text(source, encoding="utf-8")
        return subprocess.run(
            [sys.executable, str(AEGIS), "run", str(prog), *args],
            capture_output=True, text=True, timeout=60,
        )


def run_example(name, args=()):
    return subprocess.run(
        [sys.executable, str(AEGIS), "run", str(EXAMPLES / name), *args],
        capture_output=True, text=True, timeout=120,
    )


class TestBasics(unittest.TestCase):
    def test_hello_example(self):
        result = run_example("hello.aegis")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Hello #1 from Aegis!", result.stdout)
        self.assertIn("doubled: [2, 4, 6, 8, 10, 12]", result.stdout)
        self.assertIn("grade 87 -> B", result.stdout)

    def test_fizzbuzz(self):
        result = run_example("fizzbuzz.aegis")
        self.assertEqual(result.returncode, 0, result.stderr)
        lines = result.stdout.strip().splitlines()
        self.assertEqual(len(lines), 15)
        self.assertEqual(lines[2], "Fizz")
        self.assertEqual(lines[4], "Buzz")
        self.assertEqual(lines[14], "FizzBuzz")

    def test_recursion_and_closures(self):
        result = run_source(
            'fn fib(n: int) -> int {\n'
            '    if n < 2 { return n }\n'
            '    fib(n - 1) + fib(n - 2)\n'
            '}\n'
            'let add5 = fn(x) => x + 5\n'
            'print(fib(10))\n'
            'print(add5(37))\n'
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip().splitlines(), ["55", "42"])

    def test_string_interpolation_and_escapes(self):
        result = run_source(
            'let name = "Ada"\n'
            'print("hi ${name.upper()} $$ done")\n'
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("hi ADA $$ done", result.stdout)

    def test_struct_defaults_and_methods(self):
        result = run_source(
            'type Point { x: f64, y: f64 = 9.0 }\n'
            'fn Point.norm(p: Point) -> f64 => sqrt(p.x * p.x + p.y * p.y)\n'
            'let p = Point { x: 3.0 }\n'
            'print(p.y)\n'
            'print(Point.norm(p) > 9.4)\n'
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("9.0", result.stdout)
        self.assertIn("true", result.stdout)

    def test_option_basics(self):
        result = run_source(
            'print(Some(5).unwrap_or(0))\n'
            'print(None.unwrap_or(7))\n'
            'print([1].get(9).is_none())\n'
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip().splitlines(), ["5", "7", "true"])

    def test_loop_break_value(self):
        result = run_source(
            'let mut total = 0\n'
            'let r = loop {\n'
            '    total = total + 1\n'
            '    if total >= 3 { break total * 10 }\n'
            '}\n'
            'print(r)\n'
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("30", result.stdout)

    def test_int_widens_to_float(self):
        result = run_source('let x: float = 3\nprint(x)\n')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("3.0", result.stdout)


class TestSafety(unittest.TestCase):
    def assert_rejected(self, source, needle):
        result = run_source(source)
        self.assertNotEqual(result.returncode, 0, "program should have failed")
        self.assertIn(needle, result.stderr)

    def test_immutable_assignment_rejected(self):
        self.assert_rejected('let x = 5\nx = 6\n', "immutable")

    def test_immutable_push_rejected(self):
        self.assert_rejected('let xs = [1]\nxs.push(2)\n', "immutable")

    def test_index_out_of_bounds(self):
        self.assert_rejected('print([1, 2][9])\n', "out of bounds")

    def test_division_by_zero(self):
        self.assert_rejected('print(1 / 0)\n', "division by zero")

    def test_unknown_variable(self):
        self.assert_rejected('print(nope)\n', "unknown variable")

    def test_unwrap_none_is_an_error_not_a_crash(self):
        self.assert_rejected('print(None.unwrap())\n', "unwrap")

    def test_type_annotation_enforced(self):
        self.assert_rejected('let x: int = "hello"\n', "expected int")

    def test_non_bool_condition_rejected(self):
        self.assert_rejected('if 1 { print("x") }\n', "must be a bool")

    def test_break_outside_loop_is_parse_error(self):
        self.assert_rejected('break\n', "outside a loop")

    def test_tensor_shape_mismatch(self):
        self.assert_rejected(
            'let a = tensor([[1.0, 2.0]])\n'
            'let b = tensor([[1.0], [2.0], [3.0]])\n'
            'print(a @ b)\n',
            "shape mismatch",
        )

    def test_match_must_have_a_catch_all(self):
        self.assert_rejected(
            'let x = match 3 {\n 1 => "one",\n 2 => "two",\n}\n',
            "no match arm",
        )


class TestAI(unittest.TestCase):
    def test_tensor_ops(self):
        result = run_source(
            'let a = tensor([[1.0, 2.0], [3.0, 4.0]])\n'
            'let b = tensor([[5.0], [6.0]])\n'
            'print(a.shape())\n'
            'print((a @ b).to_list())\n'
            'print(a.transpose().to_list())\n'
            'print(a.sigmoid().sum() > 0.0)\n'
            'let probs = tensor([1.0, 9.0, 2.0]).softmax()\n'
            'print(argmax(probs))\n'
            'print(abs(probs.sum() - 1.0) < 0.000001)\n'
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("[2, 2]", result.stdout)
        self.assertIn("[[17.0], [39.0]]", result.stdout)
        self.assertIn("[[1.0, 3.0], [2.0, 4.0]]", result.stdout)
        self.assertIn("1", result.stdout.splitlines())

    def test_linreg_example_converges(self):
        result = run_example("neural_linreg.aegis")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("learned:", result.stdout)
        self.assertIn("(truth:", result.stdout)

    def test_softmax_classifier_example(self):
        result = run_example("softmax_classifier.aegis")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("training accuracy: 1.0", result.stdout)
        self.assertIn("(0,1)-ish -> 2, (1,0)-ish -> 1, (0,0)-ish -> 0", result.stdout)

    def test_bank_example(self):
        result = run_example("safe_bank.aegis")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("approved, new balance $8500", result.stdout)
        self.assertIn("rejected: insufficient funds", result.stdout)

    def test_wordcount_example(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "sample.txt"
            target.write_text("the quick brown fox\njumps over\n", encoding="utf-8")
            result = run_example("wordcount.aegis", args=(str(target),))
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("5 words, 2 lines, 31 chars", result.stdout)


class TestCli(unittest.TestCase):
    def test_check_command(self):
        ok = subprocess.run(
            [sys.executable, str(AEGIS), "check", str(EXAMPLES / "hello.aegis")],
            capture_output=True, text=True, timeout=60,
        )
        self.assertEqual(ok.returncode, 0, ok.stderr)
        self.assertIn("ok:", ok.stdout)

    def test_new_scaffolds_runnable_project(self):
        with tempfile.TemporaryDirectory() as tmp:
            made = subprocess.run(
                [sys.executable, str(AEGIS), "new", "myapp"],
                cwd=tmp, capture_output=True, text=True, timeout=60,
            )
            self.assertEqual(made.returncode, 0, made.stderr)
            ran = subprocess.run(
                [sys.executable, str(AEGIS), "run", str(Path(tmp) / "myapp" / "main.aegis")],
                capture_output=True, text=True, timeout=60,
            )
            self.assertEqual(ran.returncode, 0, ran.stderr)
            self.assertIn("Hello, world!", ran.stdout)

    def test_repl_evaluates_and_remembers(self):
        result = subprocess.run(
            [sys.executable, str(AEGIS), "repl"],
            input="let xs = [3, 1, 2]\nxs.map(fn(x) => x * 10)\nexit\n",
            capture_output=True, text=True, timeout=60,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("[30, 10, 20]", result.stdout)

    def test_implicit_run_for_shebang(self):
        # `aegis script.aegis` (what the kernel does for shebang files)
        # must behave like `aegis run script.aegis`.
        with tempfile.TemporaryDirectory() as tmp:
            prog = Path(tmp) / "s.aegis"
            prog.write_text('print("via shebang")\n', encoding="utf-8")
            result = subprocess.run(
                [sys.executable, str(AEGIS), str(prog)],
                capture_output=True, text=True, timeout=60,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("via shebang", result.stdout)

    def test_version(self):
        result = subprocess.run(
            [sys.executable, str(AEGIS), "--version"],
            capture_output=True, text=True, timeout=60,
        )
        self.assertEqual(result.returncode, 0)
        self.assertIn("aegis", result.stdout)


if __name__ == "__main__":
    unittest.main()
