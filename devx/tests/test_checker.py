"""Static-checker tests: safety properties must be enforced at compile
time (check), before anything runs."""

import unittest

from helpers import check_source


class TestCheckerRejections(unittest.TestCase):
    def assert_rejected(self, source, needle):
        result = check_source(source)
        self.assertNotEqual(result.returncode, 0, "checker should have rejected")
        self.assertIn(needle, result.stderr)

    def test_immutable_assignment(self):
        self.assert_rejected(
            "fn main() -> void {\n let x = 5\n x = 6\n}\n", "immutable")

    def test_immutable_list_push(self):
        self.assert_rejected(
            "fn main() -> void {\n let xs = [1]\n xs.push(2)\n}\n", "immutable")

    def test_type_mismatch_annotation(self):
        self.assert_rejected(
            'fn main() -> void {\n let x: i64 = "s"\n}\n', "type mismatch")

    def test_non_bool_condition(self):
        self.assert_rejected(
            "fn main() -> void {\n if 1 { print(1) }\n}\n", "expected bool")

    def test_missing_return(self):
        self.assert_rejected(
            "fn f() -> i64 {\n let x = 1\n}\nfn main() -> void {}\n",
            "without returning")

    def test_non_exhaustive_match(self):
        self.assert_rejected(
            "enum Mode { A, B }\n"
            "fn f(e: Mode) -> i64 {\n"
            " match e { Mode.A => 1 }\n"
            "}\nfn main() -> void {}\n",
            "not exhaustive")

    def test_unknown_variable(self):
        self.assert_rejected(
            "fn main() -> void {\n print(nope)\n}\n", "unknown variable")

    def test_unknown_field(self):
        self.assert_rejected(
            "type Point { x: i64 }\n"
            "fn main() -> void {\n let p = Point { x: 1 }\n print(p.y)\n}\n",
            "has no field")

    def test_missing_struct_field(self):
        self.assert_rejected(
            "type Point { x: i64, y: i64 }\n"
            "fn main() -> void {\n let p = Point { x: 1 }\n}\n",
            "missing field")

    def test_use_after_move(self):
        self.assert_rejected(
            "fn take(xs: [i64]) -> i64 => xs.len()\n"
            "fn main() -> void {\n"
            " let xs = [1, 2]\n"
            " print(take(xs))\n"
            " print(xs.len())\n"
            "}\n",
            "moved")

    def test_clone_prevents_move_error(self):
        result = check_source(
            "fn take(xs: [i64]) -> i64 => xs.len()\n"
            "fn main() -> void {\n"
            " let xs = [1, 2]\n"
            " print(take(xs.clone()))\n"
            " print(xs.len())\n"
            "}\n")
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_mut_ref_requires_mutable(self):
        self.assert_rejected(
            "type Point { x: i64 }\n"
            "fn Point.inc(mut ref p: Point) -> void { p.x = p.x + 1 }\n"
            "fn main() -> void {\n let p = Point { x: 1 }\n p.inc()\n}\n",
            "immutable")

    def test_wrong_arg_count(self):
        self.assert_rejected(
            "fn f(a: i64) -> i64 => a\n"
            "fn main() -> void { print(f(1, 2)) }\n",
            "expects")

    def test_break_outside_loop_is_parse_error(self):
        result = check_source("fn main() -> void {\n break\n}\n")
        self.assertNotEqual(result.returncode, 0)

    def test_exhaustive_match_with_wildcard_ok(self):
        result = check_source(
            "enum Mode { A, B }\n"
            "fn f(e: Mode) -> i64 {\n match e { Mode.A => 1, _ => 2 }\n}\n"
            "fn main() -> void { print(f(Mode.B)) }\n")
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_generic_inference_failure(self):
        self.assert_rejected(
            "fn make<T>() -> [T] => []\n"
            "fn main() -> void { let xs = make() }\n",
            "cannot infer")


class TestLexerParser(unittest.TestCase):
    def test_parse_error_has_location(self):
        result = check_source("fn main( -> void {}\n")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("line", result.stderr)

    def test_unterminated_string(self):
        result = check_source('fn main() -> void { print("abc) }\n')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("unterminated", result.stderr)


if __name__ == "__main__":
    unittest.main()
