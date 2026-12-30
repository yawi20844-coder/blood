"""Interpreter (development backend) tests."""

import unittest

from helpers import run_example, run_source


class TestExamples(unittest.TestCase):
    def test_hello(self):
        result = run_example("hello.devx")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Hello #1 from DEVX!", result.stdout)
        self.assertIn("sum of squares 0..5 = 30", result.stdout)
        self.assertIn("grade 87 -> B", result.stdout)
        self.assertIn("loop result = 30", result.stdout)

    def test_bank(self):
        result = run_example("bank.devx")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("approved, new balance $8500", result.stdout)
        self.assertIn("rejected: insufficient funds", result.stdout)
        self.assertIn("rejected: amount must be positive", result.stdout)
        self.assertIn("final balance $8500", result.stdout)

    def test_lists_strings(self):
        result = run_example("lists_strings.devx")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("sorted: [1, 2, 3, 5, 8], len=5", result.stdout)
        self.assertIn("slice=[2, 3], contains 8: true", result.stdout)
        self.assertIn("pop -> 8, now len=4", result.stdout)
        self.assertIn("loud: ADA, BRIAN, CLEO", result.stdout)

    def test_generics(self):
        result = run_example("generics.devx")
        self.assertEqual(result.returncode, 0, result.stderr)
        lines = result.stdout.strip().splitlines()
        self.assertEqual(lines, ["42", "hello", "2.5", "7", "99",
                                 "[1, 2]", "[a, b]"])


class TestSemantics(unittest.TestCase):
    def run_ok(self, source, needle):
        result = run_source(source)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(needle, result.stdout)

    def test_recursion_depth_is_clean_error(self):
        result = run_source(
            "fn f(n: i64) -> i64 => f(n + 1)\n"
            "fn main() -> void { print(f(0)) }\n")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("call depth", result.stderr)

    def test_division_by_zero(self):
        result = run_source("fn main() -> void { print(1 / 0) }\n")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("division by zero", result.stderr)

    def test_index_out_of_bounds(self):
        result = run_source("fn main() -> void { let xs = [1]\n print(xs[5]) }\n")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("out of bounds", result.stderr)

    def test_unwrap_none(self):
        result = run_source(
            "fn main() -> void {\n let xs = [1]\n print(xs.get(9).unwrap())\n}\n")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("unwrap", result.stderr)

    def test_int_division_truncates(self):
        self.run_ok(
            "fn main() -> void {\n print(7 / 2)\n print(-7 / 2)\n print(7 % 3)\n}\n",
            "3\n-3\n1")

    def test_float_formatting(self):
        self.run_ok(
            "fn main() -> void {\n print(2.5)\n print(3.0)\n print(1.5 + 1.5)\n}\n",
            "2.5")

    def test_mut_ref_scalar_param(self):
        self.run_ok(
            "fn bump(mut ref x: i64) -> void { x = x + 1 }\n"
            "fn main() -> void {\n let mut n = 41\n bump(n)\n print(n)\n}\n",
            "42")

    def test_struct_defaults(self):
        self.run_ok(
            "type P { x: i64, y: i64 = 9 }\n"
            "fn main() -> void {\n let p = P { x: 1 }\n print(p.y)\n}\n",
            "9")

    def test_string_interpolation_nested_string(self):
        self.run_ok(
            'fn main() -> void {\n print("outer ${"inner".upper()} end")\n}\n',
            "outer INNER end")

    def test_match_guards(self):
        self.run_ok(
            "fn f(x: i64) -> str {\n"
            " match x {\n"
            "  v if v > 10 => \"big\",\n"
            "  _ => \"small\",\n"
            " }\n"
            "}\nfn main() -> void { print(f(20)) }\n",
            "big")

    def test_enum_payload_match(self):
        self.run_ok(
            "enum Shape { Circle(f64), Empty }\n"
            "fn area(s: Shape) -> f64 {\n"
            " match s {\n"
            "  Shape.Circle(r) => 3.0 * r * r,\n"
            "  Shape.Empty => 0.0,\n"
            " }\n"
            "}\nfn main() -> void { print(area(Shape.Circle(1.0)) > 2.9) }\n",
            "true")


if __name__ == "__main__":
    unittest.main()
