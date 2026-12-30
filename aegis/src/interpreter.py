"""Tree-walking interpreter for Aegis.

Safety model (enforced at runtime in v0.1, with a static checker on
the roadmap):

  * No null. Absence is `Option`: `None` or `Some(value)`.
  * Immutable by default. Reassigning or mutating a `let` binding is
    an error; mutation requires an explicit `let mut`.
  * Bounds-checked indexing. Out-of-range access is a clean error.
  * No division by zero, no overflow of inputs, no shape mismatches.
  * No `eval`, no shell, no FFI, no pointers. The only I/O builtins
    are explicit functions (`read_text`, `write_text`, `env`, ...).
  * Integer/float/string ops are type-checked; mixing types is an
    error with a clear message, not a silent coercion (except the
    single deliberate one: `int` widens to `float`).
"""

import json
import math
import os
import sys

from errors import AegisError, ParseError, SafeRuntimeError
from parser import parse, parse_expression
from tensor import Tensor

sys.setrecursionlimit(20000)
MAX_CALL_DEPTH = 500
MAX_ALLOC = 1_000_000


# ----------------------------------------------------------------------
# Values
# ----------------------------------------------------------------------
class UnitVal:
    def __repr__(self):
        return "()"


UNIT = UnitVal()


class OptionVal:
    __slots__ = ("some", "value")

    def __init__(self, some, value=None):
        self.some = some
        self.value = value


NONE = OptionVal(False)


class RangeVal:
    __slots__ = ("start", "stop", "inclusive")

    def __init__(self, start, stop, inclusive):
        self.start = start
        self.stop = stop
        self.inclusive = inclusive

    def to_list(self):
        if self.start <= self.stop:
            step = 1
            end = self.stop + 1 if self.inclusive else self.stop
        else:
            step = -1
            end = self.stop - 1 if self.inclusive else self.stop
        return list(range(self.start, end, step))


class StructVal:
    __slots__ = ("type_name", "fields")

    def __init__(self, type_name, fields):
        self.type_name = type_name
        self.fields = fields  # dict, insertion-ordered


class EnumVal:
    __slots__ = ("type_name", "variant", "args")

    def __init__(self, type_name, variant, args):
        self.type_name = type_name
        self.variant = variant
        self.args = args


class StructTypeVal:
    __slots__ = ("name", "field_defs")

    def __init__(self, name, field_defs):
        self.name = name
        self.field_defs = field_defs  # list of {name, type, default}


class EnumTypeVal:
    __slots__ = ("name", "variants")

    def __init__(self, name, variants):
        self.name = name
        self.variants = variants  # dict variant -> payload count


class EnumCtorVal:
    __slots__ = ("type_name", "variant")

    def __init__(self, type_name, variant):
        self.type_name = type_name
        self.variant = variant


class FnVal:
    __slots__ = ("name", "params", "body", "body_is_expr", "return_type", "env")

    def __init__(self, name, params, body, body_is_expr, return_type, env):
        self.name = name
        self.params = params
        self.body = body
        self.body_is_expr = body_is_expr
        self.return_type = return_type
        self.env = env


class BuiltinVal:
    __slots__ = ("name", "func")

    def __init__(self, name, func):
        self.name = name
        self.func = func  # func(interp, args, node) -> value


class BoundMethodVal:
    __slots__ = ("receiver", "method_name", "fn")

    def __init__(self, receiver, method_name, fn):
        self.receiver = receiver
        self.method_name = method_name
        self.fn = fn


# ----------------------------------------------------------------------
# Control-flow signals
# ----------------------------------------------------------------------
class ReturnSignal(Exception):
    def __init__(self, value):
        self.value = value


class BreakSignal(Exception):
    def __init__(self, value):
        self.value = value


class ContinueSignal(Exception):
    pass


# ----------------------------------------------------------------------
# Environments
# ----------------------------------------------------------------------
class Binding:
    __slots__ = ("value", "mutable")

    def __init__(self, value, mutable):
        self.value = value
        self.mutable = mutable


class Env:
    def __init__(self, parent=None):
        self.parent = parent
        self.vars = {}

    def declare(self, name, value, mutable=False):
        self.vars[name] = Binding(value, mutable)

    def find_binding(self, name):
        env = self
        while env is not None:
            if name in env.vars:
                return env.vars[name]
            env = env.parent
        return None

    def get(self, name, node):
        binding = self.find_binding(name)
        if binding is None:
            raise SafeRuntimeError(f"unknown variable {name!r}", node["line"], node["col"])
        return binding.value

    def set_checked(self, name, value, node):
        binding = self.find_binding(name)
        if binding is None:
            raise SafeRuntimeError(f"unknown variable {name!r}", node["line"], node["col"])
        if not binding.mutable:
            raise SafeRuntimeError(
                f"cannot assign to immutable variable {name!r} "
                f"(declare it with `let mut {name}` to allow assignment)",
                node["line"], node["col"],
            )
        binding.value = value


# ----------------------------------------------------------------------
# Value helpers
# ----------------------------------------------------------------------
def is_number(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def type_name(v):
    if v is UNIT:
        return "unit"
    if isinstance(v, bool):
        return "bool"
    if isinstance(v, int):
        return "int"
    if isinstance(v, float):
        return "float"
    if isinstance(v, str):
        return "str"
    if isinstance(v, list):
        return "list"
    if isinstance(v, Tensor):
        return "tensor"
    if isinstance(v, OptionVal):
        return "Option"
    if isinstance(v, StructVal):
        return v.type_name
    if isinstance(v, EnumVal):
        return v.type_name
    if isinstance(v, dict):
        return "object"
    if isinstance(v, (FnVal, BuiltinVal, BoundMethodVal)):
        return "fn"
    if isinstance(v, RangeVal):
        return "range"
    if isinstance(v, (StructTypeVal, EnumTypeVal, EnumCtorVal)):
        return "type"
    return type(v).__name__


def aegis_str(v):
    if v is UNIT:
        return "()"
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, float):
        if math.isfinite(v) and v == int(v) and abs(v) < 1e15:
            return f"{v:.1f}"
        return repr(v)
    if isinstance(v, int):
        return str(v)
    if isinstance(v, str):
        return v
    if isinstance(v, list):
        return "[" + ", ".join(aegis_str(x) for x in v) + "]"
    if isinstance(v, dict):
        inner = ", ".join(f"{k}: {aegis_str(val)}" for k, val in v.items())
        return "{" + inner + "}"
    if isinstance(v, Tensor):
        return f"tensor({v.data!r})"
    if isinstance(v, OptionVal):
        return f"Some({aegis_str(v.value)})" if v.some else "None"
    if isinstance(v, StructVal):
        inner = ", ".join(f"{k}: {aegis_str(val)}" for k, val in v.fields.items())
        return f"{v.type_name} {{ {inner} }}"
    if isinstance(v, EnumVal):
        if v.args:
            return f"{v.type_name}.{v.variant}({', '.join(aegis_str(a) for a in v.args)})"
        return f"{v.type_name}.{v.variant}"
    if isinstance(v, (FnVal, BuiltinVal)):
        return f"<fn {v.name}>"
    if isinstance(v, BoundMethodVal):
        return f"<fn {v.method_name}>"
    if isinstance(v, RangeVal):
        return f"{v.start}..{v.stop}"
    return str(v)


def aegis_equal(a, b):
    if is_number(a) and is_number(b):
        return a == b
    if type(a) is not type(b):
        # Structs/enums/options compare structurally below; mismatched
        # concrete types are simply unequal.
        if isinstance(a, list) and isinstance(b, list):
            pass
        else:
            return False
    if isinstance(a, list):
        return len(a) == len(b) and all(aegis_equal(x, y) for x, y in zip(a, b))
    if isinstance(a, dict):
        return a.keys() == b.keys() and all(aegis_equal(a[k], b[k]) for k in a)
    if isinstance(a, Tensor):
        return a.equals(b)
    if isinstance(a, OptionVal):
        if a.some != b.some:
            return False
        return aegis_equal(a.value, b.value) if a.some else True
    if isinstance(a, StructVal):
        return (
            a.type_name == b.type_name
            and a.fields.keys() == b.fields.keys()
            and all(aegis_equal(a.fields[k], b.fields[k]) for k in a.fields)
        )
    if isinstance(a, EnumVal):
        return (
            a.type_name == b.type_name
            and a.variant == b.variant
            and len(a.args) == len(b.args)
            and all(aegis_equal(x, y) for x, y in zip(a.args, b.args))
        )
    return a == b


def flatten_numbers(v):
    if isinstance(v, Tensor):
        return v.flat()
    out = []
    def rec(x):
        if isinstance(x, list):
            for item in x:
                rec(item)
        elif is_number(x):
            out.append(float(x))
        else:
            raise ValueError("not a number")
    if isinstance(v, list):
        rec(v)
    elif is_number(v):
        out.append(float(v))
    else:
        raise ValueError("not a number")
    return out


# ----------------------------------------------------------------------
# Interpreter
# ----------------------------------------------------------------------
class Interpreter:
    def __init__(self):
        self.global_env = Env()
        self.struct_types = {}
        self.enum_types = {}
        self.call_depth = 0
        self.program_args = []
        self._install_builtins()

    # -- public entry points -------------------------------------------
    def run_source(self, source, args=None):
        if args is not None:
            self.program_args = list(args)
        program = parse(source)
        self._validate(program)
        result = UNIT
        try:
            for stmt in program["body"]:
                result = self.exec_stmt(stmt, self.global_env)
        except ReturnSignal:
            raise SafeRuntimeError("`return` outside a function", 1, 1)
        except (BreakSignal, ContinueSignal):
            raise SafeRuntimeError("`break`/`continue` outside a loop", 1, 1)
        return result

    def run_repl_chunk(self, source):
        """Execute REPL input; return the value to display (or UNIT)."""
        program = parse(source)
        self._validate(program)
        result = UNIT
        for stmt in program["body"]:
            result = self.exec_stmt(stmt, self.global_env)
        return result

    def _validate(self, node, in_loop=False, in_fn=False):
        if isinstance(node, list):
            for item in node:
                self._validate(item, in_loop, in_fn)
            return
        if not isinstance(node, dict) or "kind" not in node:
            return
        kind = node["kind"]
        line, col = node.get("line"), node.get("col")
        if kind in ("break", "continue") and not in_loop:
            raise ParseError(f"`{kind}` outside a loop", line, col)
        if kind == "return" and not in_fn:
            raise ParseError("`return` outside a function", line, col)
        for key, val in node.items():
            if key == "body" and kind in ("while", "for", "loop"):
                self._validate(val, True, in_fn)
            elif key == "body" and kind in ("fn_decl", "lambda"):
                self._validate(val, False, True)
            else:
                self._validate(val, in_loop, in_fn)

    # -- statements -------------------------------------------------------
    def exec_stmt(self, node, env):
        kind = node["kind"]
        if kind == "let":
            value = self.eval(node["init"], env)
            if node.get("type"):
                value = self._check_type(value, node["type"], node)
            env.declare(node["name"], value, mutable=node["mutable"])
            return UNIT
        if kind == "fn_decl":
            fn = FnVal(node["name"], node["params"], node["body"],
                       node.get("body_is_expr", False),
                       node.get("return_type"), env)
            env.declare(node["name"], fn, mutable=False)
            return UNIT
        if kind == "struct_decl":
            if node["name"] in self.struct_types:
                raise SafeRuntimeError(f"type {node['name']!r} is already declared",
                                       node["line"], node["col"])
            self.struct_types[node["name"]] = StructTypeVal(node["name"], node["fields"])
            return UNIT
        if kind == "enum_decl":
            if node["name"] in self.enum_types:
                raise SafeRuntimeError(f"type {node['name']!r} is already declared",
                                       node["line"], node["col"])
            variants = {v["name"]: len(v["payload"]) for v in node["variants"]}
            self.enum_types[node["name"]] = EnumTypeVal(node["name"], variants)
            return UNIT
        if kind == "exprstmt":
            return self.eval(node["value"], env)
        if kind == "return":
            value = self.eval(node["value"], env) if node["value"] is not None else UNIT
            raise ReturnSignal(value)
        if kind == "break":
            value = self.eval(node["value"], env) if node["value"] is not None else UNIT
            raise BreakSignal(value)
        if kind == "continue":
            raise ContinueSignal()
        if kind == "while":
            while True:
                cond = self.eval(node["cond"], env)
                self._require_bool(cond, "while condition", node)
                if not cond:
                    break
                try:
                    self.exec_block(node["body"], env)
                except ContinueSignal:
                    continue
                except BreakSignal:
                    break
            return UNIT
        if kind == "for":
            iterable = self._materialize_iterable(self.eval(node["iterable"], env), node)
            for item in iterable:
                loop_env = Env(env)
                loop_env.declare(node["var"], item, mutable=node["mutable"])
                try:
                    self.exec_block(node["body"], loop_env)
                except ContinueSignal:
                    continue
                except BreakSignal:
                    break
            return UNIT
        # Anything else reachable as a statement is an expression.
        return self.eval(node, env)

    def exec_block(self, node, env):
        child = Env(env)
        result = UNIT
        body = node["body"]
        for i, stmt in enumerate(body):
            value = self.exec_stmt(stmt, child)
            if i == len(body) - 1 and stmt["kind"] == "exprstmt":
                result = value
            else:
                result = UNIT
        return result

    # -- expression evaluation -------------------------------------------
    def eval(self, node, env):
        kind = node["kind"]
        handler = getattr(self, f"eval_{kind}", None)
        if handler is None:
            raise SafeRuntimeError(f"internal: unknown AST node {kind!r}",
                                   node.get("line"), node.get("col"))
        return handler(node, env)

    def eval_int(self, node, env):
        return node["value"]

    def eval_float(self, node, env):
        return node["value"]

    def eval_bool(self, node, env):
        return node["value"]

    def eval_unit(self, node, env):
        return UNIT

    def eval_string(self, node, env):
        return self._eval_string_text(node["value"], env, node)

    def _eval_string_text(self, raw, env, node):
        out = []
        i = 0
        n = len(raw)
        escapes = {"n": "\n", "t": "\t", "r": "\r", "0": "\0", '"': '"',
                   "\\": "\\", "$": "$"}
        while i < n:
            ch = raw[i]
            if ch == "\\" and i + 1 < n:
                nxt = raw[i + 1]
                out.append(escapes.get(nxt, nxt))
                i += 2
                continue
            if ch == "$" and i + 1 < n and raw[i + 1] == "{":
                # Find the matching close brace (strings inside allowed).
                depth = 1
                j = i + 2
                in_str = False
                esc = False
                while j < n and depth > 0:
                    c = raw[j]
                    if in_str:
                        if esc:
                            esc = False
                        elif c == "\\":
                            esc = True
                        elif c == '"':
                            in_str = False
                    else:
                        if c == '"':
                            in_str = True
                        elif c == "{":
                            depth += 1
                        elif c == "}":
                            depth -= 1
                            if depth == 0:
                                break
                    j += 1
                if depth != 0:
                    raise SafeRuntimeError("unterminated '${' in string interpolation",
                                           node["line"], node["col"])
                inner = raw[i + 2:j]
                expr = parse_expression(inner)
                value = self.eval(expr, env)
                out.append(aegis_str(value))
                i = j + 1
                continue
            out.append(ch)
            i += 1
        return "".join(out)

    def eval_name(self, node, env):
        name = node["name"]
        binding = env.find_binding(name)
        if binding is not None:
            return binding.value
        if name in self.struct_types:
            return self.struct_types[name]
        if name in self.enum_types:
            return self.enum_types[name]
        raise SafeRuntimeError(f"unknown variable {name!r}", node["line"], node["col"])

    def eval_list(self, node, env):
        values = [self.eval(e, env) for e in node["elements"]]
        if len(values) > MAX_ALLOC:
            raise SafeRuntimeError("list literal is too large", node["line"], node["col"])
        return values

    def eval_block(self, node, env):
        return self.exec_block(node, env)

    def eval_if(self, node, env):
        cond = self.eval(node["cond"], env)
        self._require_bool(cond, "if condition", node)
        if cond:
            return self.exec_block(node["then"], env)
        if node["otherwise"] is not None:
            return self.eval(node["otherwise"], env)
        return UNIT

    def eval_loop(self, node, env):
        while True:
            try:
                self.exec_block(node["body"], env)
            except ContinueSignal:
                continue
            except BreakSignal as b:
                return b.value

    def eval_lambda(self, node, env):
        return FnVal("<lambda>", node["params"], node["body"],
                     node["body_is_expr"], node.get("return_type"), env)

    def eval_unary(self, node, env):
        value = self.eval(node["operand"], env)
        if node["op"] == "!":
            self._require_bool(value, "operand of `!`", node)
            return not value
        # unary minus
        if isinstance(value, Tensor):
            return value.negated()
        if not is_number(value):
            raise SafeRuntimeError(
                f"cannot negate a {type_name(value)} "
                f"(unary `-` needs a number or tensor)", node["line"], node["col"])
        return -value

    def eval_range(self, node, env):
        start = self.eval(node["start"], env)
        stop = self.eval(node["end"], env)
        for label, v in (("range start", start), ("range end", stop)):
            if isinstance(v, bool) or not isinstance(v, int):
                raise SafeRuntimeError(f"{label} must be an int, got {type_name(v)}",
                                       node["line"], node["col"])
        rv = RangeVal(start, stop, node["inclusive"])
        if len(rv.to_list()) > MAX_ALLOC:
            raise SafeRuntimeError("range is too large", node["line"], node["col"])
        return rv

    def eval_binop(self, node, env):
        op = node["op"]
        if op in ("and", "&&"):
            left = self.eval(node["left"], env)
            self._require_bool(left, "left operand of `and`", node)
            if not left:
                return False
            right = self.eval(node["right"], env)
            self._require_bool(right, "right operand of `and`", node)
            return right
        if op in ("or", "||"):
            left = self.eval(node["left"], env)
            self._require_bool(left, "left operand of `or`", node)
            if left:
                return True
            right = self.eval(node["right"], env)
            self._require_bool(right, "right operand of `or`", node)
            return right

        left = self.eval(node["left"], env)
        right = self.eval(node["right"], env)
        line, col = node["line"], node["col"]

        if op in ("==", "!="):
            eq = aegis_equal(left, right)
            return eq if op == "==" else not eq

        if op in ("<", "<=", ">", ">="):
            return self._compare(op, left, right, node)

        # Tensor arithmetic.
        if isinstance(left, Tensor) or isinstance(right, Tensor):
            return self._tensor_binop(op, left, right, node)

        if op == "+" and isinstance(left, str) and isinstance(right, str):
            result = left + right
            if len(result) > MAX_ALLOC:
                raise SafeRuntimeError("string is too large", line, col)
            return result
        if op == "+" and isinstance(left, list) and isinstance(right, list):
            result = left + right
            if len(result) > MAX_ALLOC:
                raise SafeRuntimeError("list is too large", line, col)
            return result
        if op == "*" and isinstance(left, str) and isinstance(right, int) \
                and not isinstance(right, bool):
            if right < 0 or len(left) * right > MAX_ALLOC:
                raise SafeRuntimeError("string repeat is too large or negative", line, col)
            return left * right
        if op == "*" and isinstance(right, str) and isinstance(left, int) \
                and not isinstance(left, bool):
            if left < 0 or len(right) * left > MAX_ALLOC:
                raise SafeRuntimeError("string repeat is too large or negative", line, col)
            return right * left
        if op == "*" and isinstance(left, list) and isinstance(right, int) \
                and not isinstance(right, bool):
            if right < 0 or len(left) * right > MAX_ALLOC:
                raise SafeRuntimeError("list repeat is too large or negative", line, col)
            return left * right

        if not (is_number(left) and is_number(right)):
            raise SafeRuntimeError(
                f"operator `{op}` cannot be applied to {type_name(left)} and {type_name(right)}",
                line, col)

        try:
            if op == "+":
                return left + right
            if op == "-":
                return left - right
            if op == "*":
                return left * right
            if op == "/":
                if right == 0:
                    raise SafeRuntimeError("division by zero", line, col)
                return left / right
            if op == "%":
                if right == 0:
                    raise SafeRuntimeError("division by zero (in `%`)", line, col)
                return left % right
            if op == "**":
                result = left ** right
                if isinstance(result, complex):
                    raise SafeRuntimeError("power produced a complex number", line, col)
                return result
        except OverflowError:
            raise SafeRuntimeError("numeric overflow", line, col)
        raise SafeRuntimeError(f"unknown operator `{op}`", line, col)

    def _compare(self, op, left, right, node):
        line, col = node["line"], node["col"]
        both_num = is_number(left) and is_number(right)
        both_str = isinstance(left, str) and isinstance(right, str)
        if not (both_num or both_str):
            raise SafeRuntimeError(
                f"cannot compare {type_name(left)} and {type_name(right)} with `{op}`",
                line, col)
        if op == "<":
            return left < right
        if op == "<=":
            return left <= right
        if op == ">":
            return left > right
        return left >= right

    def _tensor_binop(self, op, left, right, node):
        line, col = node["line"], node["col"]
        if op == "@":
            if not (isinstance(left, Tensor) and isinstance(right, Tensor)):
                raise SafeRuntimeError("`@` (matmul) needs two tensors", line, col)
            return left.matmul(right, line, col)
        if not (isinstance(left, (Tensor, int, float)) and not isinstance(left, bool)
                and isinstance(right, (Tensor, int, float)) and not isinstance(right, bool)):
            raise SafeRuntimeError(
                f"operator `{op}` cannot combine {type_name(left)} and {type_name(right)}",
                line, col)
        if isinstance(left, Tensor) and isinstance(right, Tensor):
            if op == "+":
                return left.add(right, line, col)
            if op == "-":
                return left.sub(right, line=line, col=col)
            if op == "*":
                return left.mul(right, line, col)
            if op == "/":
                return left.div(right, line, col)
        if isinstance(left, Tensor):
            tensor, scalar, flipped = left, right, False
        else:
            tensor, scalar, flipped = right, left, True
        if op == "+":
            result = tensor.add(float(scalar), line, col)
        elif op == "*":
            result = tensor.mul(float(scalar), line, col)
        elif op == "-":
            if flipped:
                result = tensor.negated().add(float(scalar), line, col)
            else:
                result = tensor.sub(float(scalar), line=line, col=col)
        elif op == "/":
            if flipped:
                if scalar == 0:
                    raise SafeRuntimeError("division by zero", line, col)
                result = tensor._elementwise(
                    float(scalar), lambda _a, b: b / _a if _a != 0 else (_ for _ in ()).throw(
                        SafeRuntimeError("division by zero in tensor", line, col)), line, col)
            else:
                result = tensor.div(float(scalar), line, col)
        else:
            raise SafeRuntimeError(f"operator `{op}` is not defined for tensors", line, col)
        return result

    def eval_field(self, node, env):
        receiver = self.eval(node["receiver"], env)
        name = node["name"]
        line, col = node["line"], node["col"]
        if isinstance(receiver, StructTypeVal):
            full = f"{receiver.name}.{name}"
            binding = self.global_env.find_binding(full)
            if binding is not None:
                return binding.value
            raise SafeRuntimeError(
                f"type {receiver.name!r} has no field or method {name!r}", line, col)
        if isinstance(receiver, EnumTypeVal):
            if name not in receiver.variants:
                raise SafeRuntimeError(
                    f"{receiver.name} has no variant {name!r} "
                    f"(variants: {', '.join(receiver.variants)})", line, col)
            if receiver.variants[name] == 0:
                return EnumVal(receiver.name, name, [])
            return EnumCtorVal(receiver.name, name)
        if isinstance(receiver, StructVal):
            if name in receiver.fields:
                return receiver.fields[name]
            raise SafeRuntimeError(
                f"{receiver.type_name} has no field {name!r} "
                f"(fields: {', '.join(receiver.fields)})", line, col)
        if isinstance(receiver, dict):
            if name in receiver:
                return receiver[name]
            raise SafeRuntimeError(f"object has no key {name!r}", line, col)
        if isinstance(receiver, Tensor):
            raise SafeRuntimeError(
                f"tensor has no field {name!r}; tensor methods are called like `t.shape()`",
                line, col)
        raise SafeRuntimeError(
            f"cannot access field {name!r} on a {type_name(receiver)}", line, col)

    def eval_index(self, node, env):
        container = self.eval(node["container"], env)
        index = self.eval(node["index"], env)
        line, col = node["line"], node["col"]
        if isinstance(index, RangeVal):
            return self._slice(container, index, node)
        if isinstance(container, Tensor):
            return container.index(index, line, col)
        if isinstance(container, list):
            self._check_index(index, len(container), node)
            return container[index]
        if isinstance(container, str):
            self._check_index(index, len(container), node)
            return container[index]
        if isinstance(container, dict):
            if not isinstance(index, str):
                raise SafeRuntimeError("object keys must be strings", line, col)
            if index not in container:
                raise SafeRuntimeError(f"object has no key {index!r}", line, col)
            return container[index]
        raise SafeRuntimeError(f"cannot index a {type_name(container)}", line, col)

    def _check_index(self, index, size, node):
        if isinstance(index, bool) or not isinstance(index, int):
            raise SafeRuntimeError("indices must be integers", node["line"], node["col"])
        if index < 0 or index >= size:
            raise SafeRuntimeError(
                f"index {index} out of bounds (size is {size})",
                node["line"], node["col"])

    def _slice(self, container, rv, node):
        items = rv.to_list()
        if not items:
            rng = range(0)
        line, col = node["line"], node["col"]
        if isinstance(container, list):
            if isinstance(container, list) and container:
                pass
            indices = items
            return [self._at(container, i, node) for i in indices]
        if isinstance(container, str):
            return "".join(self._at(container, i, node) for i in items)
        if isinstance(container, Tensor):
            rows = [container.index(i, line, col) for i in items]
            if len(container.shape) == 2:
                t = Tensor.__new__(Tensor)
                t.data = [r.tolist() if isinstance(r, Tensor) else r for r in rows]
                t.shape = (len(rows), container.shape[1])
                return t
            raise SafeRuntimeError("slicing a 1-D tensor by range needs list indices; "
                                   "use individual indices instead", line, col)
        raise SafeRuntimeError(f"cannot slice a {type_name(container)}", line, col)

    def _at(self, container, i, node):
        self._check_index(i, len(container), node)
        return container[i]

    def eval_struct_lit(self, node, env):
        type_name = node["type_name"]
        spec = self.struct_types.get(type_name)
        line, col = node["line"], node["col"]
        if spec is None:
            if type_name in self.enum_types:
                raise SafeRuntimeError(
                    f"{type_name} is an enum; construct a variant like `{type_name}.Variant(...)`",
                    line, col)
            raise SafeRuntimeError(f"unknown type {type_name!r}", line, col)
        known = {f["name"]: f for f in spec.field_defs}
        provided = {}
        for fname, fnode in node["fields"]:
            if fname not in known:
                raise SafeRuntimeError(
                    f"{type_name} has no field {fname!r} (fields: {', '.join(known)})",
                    line, col)
            if fname in provided:
                raise SafeRuntimeError(f"duplicate field {fname!r} in {type_name} literal",
                                       line, col)
            value = self.eval(fnode, env)
            provided[fname] = self._check_type(value, known[fname]["type"], node)
        fields = {}
        for fdef in spec.field_defs:
            fname = fdef["name"]
            if fname in provided:
                fields[fname] = provided[fname]
            elif fdef["default"] is not None:
                dval = self.eval(fdef["default"], self.global_env)
                fields[fname] = self._check_type(dval, fdef["type"], node)
            else:
                raise SafeRuntimeError(
                    f"missing field {fname!r} in {type_name} literal", line, col)
        return StructVal(type_name, fields)

    def eval_variant_shorthand(self, node, env):
        raise SafeRuntimeError(
            f"`.{node['name']}` needs an explicit type (write e.g. `Option.Some(...)` "
            f"or `Shape.{node['name']}`) so the type is never guessed",
            node["line"], node["col"])

    def eval_assign(self, node, env):
        target = node["target"]
        value = self.eval(node["value"], env)
        if node["op"] != "=":
            current = self._read_target(target, env, node)
            binop_op = node["op"][:-1]
            value = self._apply_binop_value(binop_op, current, value, node)
        self._assign_target(target, value, env, node)
        return value

    def _apply_binop_value(self, op, left, right, node):
        fake = {"kind": "binop", "op": op, "line": node["line"], "col": node["col"],
                "left": {"kind": "_value", "value": left},
                "right": {"kind": "_value", "value": right}}
        # Reuse binop logic on already-evaluated operands.
        if op in ("==", "!="):
            eq = aegis_equal(left, right)
            return eq if op == "==" else not eq
        if isinstance(left, Tensor) or isinstance(right, Tensor):
            return self._tensor_binop(op, left, right, node)
        if op == "+" and isinstance(left, str) and isinstance(right, str):
            return left + right
        if op == "+" and isinstance(left, list) and isinstance(right, list):
            return left + right
        if not (is_number(left) and is_number(right)):
            raise SafeRuntimeError(
                f"operator `{op}` cannot be applied to {type_name(left)} and {type_name(right)}",
                node["line"], node["col"])
        try:
            if op == "+":
                return left + right
            if op == "-":
                return left - right
            if op == "*":
                return left * right
            if op == "/":
                if right == 0:
                    raise SafeRuntimeError("division by zero", node["line"], node["col"])
                return left / right
        except OverflowError:
            raise SafeRuntimeError("numeric overflow", node["line"], node["col"])
        raise SafeRuntimeError(f"unknown operator `{op}`", node["line"], node["col"])

    def _read_target(self, target, env, node):
        return self.eval(target, env)

    def _root_name(self, expr):
        cur = expr
        while cur["kind"] in ("index", "field"):
            cur = cur["container"] if cur["kind"] == "index" else cur["receiver"]
        return cur if cur["kind"] == "name" else None

    def _require_mutable_root(self, expr, env, node, action):
        root = self._root_name(expr)
        if root is None:
            return
        binding = env.find_binding(root["name"])
        if binding is not None and not binding.mutable:
            raise SafeRuntimeError(
                f"cannot {action} through immutable variable {root['name']!r} "
                f"(declare it with `let mut`)",
                node["line"], node["col"])

    def _assign_target(self, target, value, env, node):
        line, col = node["line"], node["col"]
        kind = target["kind"]
        if kind == "name":
            # Type annotations on the original `let` are not tracked per
            # binding after declaration; assignment re-checks mutability.
            env.set_checked(target["name"], value, node)
            return
        if kind == "index":
            self._require_mutable_root(target, env, node, "assign to an index")
            container = self.eval(target["container"], env)
            index = self.eval(target["index"], env)
            if isinstance(container, list):
                self._check_index(index, len(container), node)
                container[index] = value
                return
            if isinstance(container, Tensor):
                raise SafeRuntimeError(
                    "tensors are immutable; rebind the variable with a new tensor", line, col)
            if isinstance(container, dict):
                if not isinstance(index, str):
                    raise SafeRuntimeError("object keys must be strings", line, col)
                container[index] = value
                return
            raise SafeRuntimeError(
                f"cannot assign into a {type_name(container)}", line, col)
        if kind == "field":
            self._require_mutable_root(target, env, node, "assign to a field")
            receiver = self.eval(target["receiver"], env)
            fname = target["name"]
            if isinstance(receiver, StructVal):
                if fname not in receiver.fields:
                    raise SafeRuntimeError(
                        f"{receiver.type_name} has no field {fname!r}", line, col)
                spec = self.struct_types.get(receiver.type_name)
                ftype = None
                if spec:
                    for f in spec.field_defs:
                        if f["name"] == fname:
                            ftype = f["type"]
                if ftype:
                    value = self._check_type(value, ftype, node)
                receiver.fields[fname] = value
                return
            if isinstance(receiver, dict):
                receiver[fname] = value
                return
            raise SafeRuntimeError(
                f"cannot assign field {fname!r} on a {type_name(receiver)}", line, col)
        raise SafeRuntimeError("invalid assignment target", line, col)

    def eval_call(self, node, env):
        func = self.eval(node["func"], env)
        args = [self.eval(a, env) for a in node["args"]]
        return self.call_value(func, args, node)

    def eval_method(self, node, env):
        receiver = self.eval(node["receiver"], env)
        args = [self.eval(a, env) for a in node["args"]]
        return self.call_method(receiver, node["name"], args, node, env)

    def eval_match(self, node, env):
        scrutinee = self.eval(node["scrutinee"], env)
        for arm in node["arms"]:
            bindings = self._match_pattern(arm["pattern"], scrutinee, node)
            if bindings is not None:
                arm_env = Env(env)
                for bname, bvalue in bindings.items():
                    arm_env.declare(bname, bvalue, mutable=False)
                return self.eval(arm["value"], arm_env)
        raise SafeRuntimeError(
            f"no match arm matched the value {aegis_str(scrutinee)} "
            f"(matches are exhaustive; add a `_` arm)",
            node["line"], node["col"])

    def _match_pattern(self, pattern, value, node):
        kind = pattern["kind"]
        line = pattern.get("line", node["line"])
        col = pattern.get("col", node["col"])
        if kind == "wildcard":
            return {}
        if kind == "binding":
            return {pattern["name"]: value}
        if kind == "literal":
            return {} if aegis_equal(pattern["value"], value) else None
        if kind == "listpat":
            if not isinstance(value, list) or len(value) != len(pattern["patterns"]):
                return None
            out = {}
            for sub, item in zip(pattern["patterns"], value):
                got = self._match_pattern(sub, item, node)
                if got is None:
                    return None
                out.update(got)
            return out
        if kind == "ctor":
            name = pattern["name"]
            subs = pattern["patterns"] or []
            if name == "Some":
                if not (isinstance(value, OptionVal) and value.some):
                    return None
                payload = [value.value]
            elif name == "None":
                if not (isinstance(value, OptionVal) and not value.some):
                    return None
                payload = []
            elif isinstance(value, EnumVal):
                if value.variant != name:
                    return None
                payload = value.args
            else:
                return None
            if len(subs) != len(payload):
                raise SafeRuntimeError(
                    f"pattern `{name}` expects {len(payload)} field(s) but got {len(subs)}",
                    line, col)
            out = {}
            for sub, item in zip(subs, payload):
                got = self._match_pattern(sub, item, node)
                if got is None:
                    return None
                out.update(got)
            return out
        if kind == "enum":
            if not isinstance(value, EnumVal):
                return None
            if value.type_name != pattern["type"] or value.variant != pattern["variant"]:
                return None
            subs = pattern["patterns"] or []
            if len(subs) != len(value.args):
                raise SafeRuntimeError(
                    f"pattern `{pattern['type']}.{pattern['variant']}` expects "
                    f"{len(value.args)} field(s) but got {len(subs)}", line, col)
            out = {}
            for sub, item in zip(subs, value.args):
                got = self._match_pattern(sub, item, node)
                if got is None:
                    return None
                out.update(got)
            return out
        return None

    # -- calls --------------------------------------------------------------
    def call_value(self, func, args, node):
        if isinstance(func, FnVal):
            return self.call_function(func, args, node)
        if isinstance(func, BuiltinVal):
            return func.func(self, args, node)
        if isinstance(func, BoundMethodVal):
            return self.call_function(func.fn, [func.receiver] + list(args), node)
        if isinstance(func, EnumCtorVal):
            spec = self.enum_types.get(func.type_name)
            expected = spec.variants[func.variant] if spec else None
            if expected is not None and len(args) != expected:
                raise SafeRuntimeError(
                    f"{func.type_name}.{func.variant} expects {expected} "
                    f"argument(s), got {len(args)}", node["line"], node["col"])
            return EnumVal(func.type_name, func.variant, list(args))
        raise SafeRuntimeError(
            f"value of type {type_name(func)} is not callable", node["line"], node["col"])

    def call_function(self, fn, args, node, extra_self=None):
        if self.call_depth >= MAX_CALL_DEPTH:
            raise SafeRuntimeError(
                "maximum call depth exceeded (possible infinite recursion)",
                node["line"], node["col"])
        params = fn.params
        required = sum(1 for p in params if p.get("default") is None)
        if not (required <= len(args) <= len(params)):
            expected = str(len(params)) if required == len(params) else \
                f"{required}..{len(params)}"
            raise SafeRuntimeError(
                f"{fn.name} expects {expected} argument(s), got {len(args)}",
                node["line"], node["col"])
        call_env = Env(fn.env)
        for i, param in enumerate(params):
            if i < len(args):
                value = args[i]
            else:
                value = self.eval(param["default"], fn.env)
            if param.get("type"):
                value = self._check_type(value, param["type"], node)
            call_env.declare(param["name"], value,
                             mutable=bool(param.get("mutable") or param.get("move")))
        self.call_depth += 1
        try:
            if fn.body_is_expr:
                result = self.eval(fn.body, call_env)
            else:
                try:
                    result = self.exec_block(fn.body, call_env)
                except ReturnSignal as r:
                    result = r.value
        finally:
            self.call_depth -= 1
        if fn.return_type:
            result = self._check_type(result, fn.return_type, node)
        return result

    def call_method(self, receiver, name, args, node, env):
        line, col = node["line"], node["col"]

        # Enum constructor through Type.Variant(...) arrives here because
        # the parser treats `A.B(...)` as a method call on the type.
        if isinstance(receiver, EnumTypeVal):
            if name not in receiver.variants:
                raise SafeRuntimeError(
                    f"{receiver.name} has no variant {name!r} "
                    f"(variants: {', '.join(receiver.variants)})", line, col)
            expected = receiver.variants[name]
            if len(args) != expected:
                raise SafeRuntimeError(
                    f"{receiver.name}.{name} expects {expected} argument(s), got {len(args)}",
                    line, col)
            return EnumVal(receiver.name, name, list(args))

        # Type-qualified functions: Point.area(p) where receiver is a type.
        if isinstance(receiver, StructTypeVal):
            full = f"{receiver.name}.{name}"
            binding = self.global_env.find_binding(full)
            if binding is None:
                raise SafeRuntimeError(
                    f"type {receiver.name!r} has no method {name!r}", line, col)
            return self.call_value(binding.value, args, node)

        # Dot-methods on values: fn Point.area(p) definitions.
        if isinstance(receiver, StructVal):
            full = f"{receiver.type_name}.{name}"
            binding = self.global_env.find_binding(full)
            if binding is not None and isinstance(binding.value, FnVal):
                return self.call_function(binding.value, [receiver] + list(args), node)
            raise SafeRuntimeError(
                f"{receiver.type_name} has no method {name!r}", line, col)

        mutating = name in ("push", "pop", "sort", "reverse", "insert", "remove", "clear")
        if mutating:
            fake = {"line": line, "col": col}
            self._require_mutable_root(node["receiver"], env, fake, f"call mutating method `{name}`")

        if isinstance(receiver, list):
            return self._list_method(receiver, name, args, node)
        if isinstance(receiver, str):
            return self._str_method(receiver, name, args, node)
        if isinstance(receiver, Tensor):
            return self._tensor_method(receiver, name, args, node)
        if isinstance(receiver, OptionVal):
            return self._option_method(receiver, name, args, node)
        if isinstance(receiver, dict):
            raise SafeRuntimeError(
                f"objects (from JSON) have no methods; use index access like `obj[\"{name}\"]`",
                line, col)
        raise SafeRuntimeError(
            f"values of type {type_name(receiver)} have no method {name!r}", line, col)

    # -- list methods --------------------------------------------------------
    def _list_method(self, xs, name, args, node):
        line, col = node["line"], node["col"]

        def arity(want, lo=None):
            lo = want if lo is None else lo
            if not (lo <= len(args) <= want):
                raise SafeRuntimeError(f"method `{name}` expects {want} argument(s)", line, col)

        if name == "len":
            arity(0)
            return len(xs)
        if name == "push":
            arity(1)
            xs.append(args[0])
            return UNIT
        if name == "insert":
            arity(2)
            idx = args[0]
            if isinstance(idx, bool) or not isinstance(idx, int) or idx < 0 or idx > len(xs):
                raise SafeRuntimeError(f"insert index {idx!r} out of bounds", line, col)
            xs.insert(idx, args[1])
            return UNIT
        if name == "pop":
            arity(0)
            if not xs:
                raise SafeRuntimeError("pop from an empty list", line, col)
            return xs.pop()
        if name == "get":
            arity(1)
            idx = args[0]
            if isinstance(idx, bool) or not isinstance(idx, int):
                raise SafeRuntimeError("`get` expects an integer index", line, col)
            if 0 <= idx < len(xs):
                return OptionVal(True, xs[idx])
            return NONE
        if name == "map":
            arity(1)
            return [self.call_value(args[0], [x], node) for x in xs]
        if name == "filter":
            arity(1)
            out = []
            for x in xs:
                keep = self.call_value(args[0], [x], node)
                self._require_bool(keep, "filter predicate result", node)
                if keep:
                    out.append(x)
            return out
        if name == "reduce":
            arity(2)
            acc = args[1]
            for x in xs:
                acc = self.call_value(args[0], [acc, x], node)
            return acc
        if name == "sum":
            arity(0)
            total = 0
            is_float = False
            for x in xs:
                if not is_number(x):
                    raise SafeRuntimeError("`sum` needs a list of numbers", line, col)
                if isinstance(x, float):
                    is_float = True
                total += x
            return float(total) if is_float else total
        if name == "contains":
            arity(1)
            return any(aegis_equal(x, args[0]) for x in xs)
        if name == "join":
            arity(1)
            sep = args[0]
            if not isinstance(sep, str):
                raise SafeRuntimeError("`join` separator must be a str", line, col)
            if any(not isinstance(x, str) for x in xs):
                raise SafeRuntimeError("`join` needs a list of strings", line, col)
            return sep.join(xs)
        if name == "clone":
            arity(0)
            return self._clone(xs)
        if name == "sort":
            arity(0)
            self._sort_in_place(xs, node)
            return UNIT
        if name == "reverse":
            arity(0)
            self._sort_check(xs, node)
            xs.reverse()
            return UNIT
        if name == "slice":
            arity(2)
            a, b = args
            for v in (a, b):
                if isinstance(v, bool) or not isinstance(v, int):
                    raise SafeRuntimeError("`slice` bounds must be integers", line, col)
            if a < 0 or b < a or b > len(xs):
                raise SafeRuntimeError(
                    f"slice bounds {a}..{b} out of range for list of size {len(xs)}", line, col)
            return list(xs[a:b])
        if name == "is_empty":
            arity(0)
            return len(xs) == 0
        raise SafeRuntimeError(
            f"list has no method {name!r} (methods: len, push, insert, pop, get, map, "
            f"filter, reduce, sum, contains, join, clone, sort, reverse, slice, is_empty)",
            line, col)

    def _sort_check(self, xs, node):
        kinds = set()
        for x in xs:
            if is_number(x):
                kinds.add("num")
            elif isinstance(x, str):
                kinds.add("str")
            elif isinstance(x, bool):
                kinds.add("bool")
            else:
                raise SafeRuntimeError(
                    f"cannot sort a list containing {type_name(x)} values",
                    node["line"], node["col"])
        if len(kinds) > 1:
            raise SafeRuntimeError("cannot sort a mixed-type list", node["line"], node["col"])

    def _sort_in_place(self, xs, node):
        self._sort_check(xs, node)
        xs.sort()

    def _clone(self, v):
        if isinstance(v, list):
            return [self._clone(x) for x in v]
        if isinstance(v, StructVal):
            return StructVal(v.type_name, {k: self._clone(val) for k, val in v.fields.items()})
        if isinstance(v, Tensor):
            return v.clone()
        if isinstance(v, OptionVal):
            return OptionVal(v.some, self._clone(v.value) if v.some else None)
        if isinstance(v, EnumVal):
            return EnumVal(v.type_name, v.variant, [self._clone(a) for a in v.args])
        return v

    # -- string methods --------------------------------------------------------
    def _str_method(self, s, name, args, node):
        line, col = node["line"], node["col"]

        def arity(want):
            if len(args) != want:
                raise SafeRuntimeError(f"method `{name}` expects {want} argument(s)", line, col)

        if name == "len":
            arity(0)
            return len(s)
        if name == "upper":
            arity(0)
            return s.upper()
        if name == "lower":
            arity(0)
            return s.lower()
        if name == "trim":
            arity(0)
            return s.strip()
        if name == "split":
            arity(1)
            if not isinstance(args[0], str):
                raise SafeRuntimeError("`split` separator must be a str", line, col)
            if args[0] == "":
                raise SafeRuntimeError("`split` separator must not be empty", line, col)
            return s.split(args[0])
        if name == "chars":
            arity(0)
            return list(s)
        if name == "contains":
            arity(1)
            if not isinstance(args[0], str):
                raise SafeRuntimeError("`contains` expects a str", line, col)
            return args[0] in s
        if name == "replace":
            arity(2)
            if not all(isinstance(a, str) for a in args):
                raise SafeRuntimeError("`replace` expects two strings", line, col)
            return s.replace(args[0], args[1])
        if name == "startswith":
            arity(1)
            return isinstance(args[0], str) and s.startswith(args[0])
        if name == "endswith":
            arity(1)
            return isinstance(args[0], str) and s.endswith(args[0])
        if name == "get":
            arity(1)
            idx = args[0]
            if isinstance(idx, bool) or not isinstance(idx, int):
                raise SafeRuntimeError("`get` expects an integer index", line, col)
            if 0 <= idx < len(s):
                return OptionVal(True, s[idx])
            return NONE
        if name == "repeat":
            arity(1)
            n = args[0]
            if isinstance(n, bool) or not isinstance(n, int) or n < 0 or len(s) * n > MAX_ALLOC:
                raise SafeRuntimeError("`repeat` count is invalid or too large", line, col)
            return s * n
        raise SafeRuntimeError(
            f"str has no method {name!r} (methods: len, upper, lower, trim, split, chars, "
            f"contains, replace, startswith, endswith, get, repeat)", line, col)

    # -- tensor methods --------------------------------------------------------
    def _tensor_method(self, t, name, args, node):
        line, col = node["line"], node["col"]

        def arity(want):
            if len(args) != want:
                raise SafeRuntimeError(f"method `{name}` expects {want} argument(s)", line, col)

        if name == "shape":
            arity(0)
            return list(t.shape)
        if name == "matmul":
            arity(1)
            return t.matmul(args[0], line, col)
        if name == "transpose":
            arity(0)
            return t.transpose(line, col)
        if name == "relu":
            arity(0)
            return t.relu()
        if name == "sigmoid":
            arity(0)
            return t.sigmoid()
        if name == "tanh":
            arity(0)
            return t.tanh()
        if name == "softmax":
            arity(0)
            return t.softmax(line, col)
        if name == "sum":
            arity(0)
            return t.sum_all()
        if name == "mean":
            arity(0)
            return t.mean_all(line, col)
        if name == "max":
            arity(0)
            return t.max_all(line, col)
        if name == "min":
            arity(0)
            return t.min_all(line, col)
        if name == "to_list":
            arity(0)
            return t.tolist()
        if name == "clone":
            arity(0)
            return t.clone()
        if name == "argmax":
            arity(0)
            values = t.flat()
            if not values:
                raise SafeRuntimeError("`argmax` of an empty tensor", line, col)
            best = 0
            for i, v in enumerate(values):
                if v > values[best]:
                    best = i
            return best
        raise SafeRuntimeError(
            f"tensor has no method {name!r} (methods: shape, matmul, transpose, relu, "
            f"sigmoid, tanh, softmax, sum, mean, max, min, argmax, to_list, clone)",
            line, col)

    # -- option methods --------------------------------------------------------
    def _option_method(self, opt, name, args, node):
        line, col = node["line"], node["col"]

        def arity(want):
            if len(args) != want:
                raise SafeRuntimeError(f"method `{name}` expects {want} argument(s)", line, col)

        if name == "unwrap_or":
            arity(1)
            return opt.value if opt.some else args[0]
        if name == "unwrap":
            arity(0)
            if not opt.some:
                raise SafeRuntimeError("called `unwrap` on None", line, col)
            return opt.value
        if name == "is_some":
            arity(0)
            return opt.some
        if name == "is_none":
            arity(0)
            return not opt.some
        if name == "map":
            arity(1)
            if not opt.some:
                return NONE
            return OptionVal(True, self.call_value(args[0], [opt.value], node))
        raise SafeRuntimeError(
            f"Option has no method {name!r} (methods: unwrap_or, unwrap, is_some, is_none, map)",
            line, col)

    # -- helpers ---------------------------------------------------------------
    def _require_bool(self, value, what, node):
        if not isinstance(value, bool):
            raise SafeRuntimeError(
                f"{what} must be a bool, got {type_name(value)}", node["line"], node["col"])

    def _materialize_iterable(self, value, node):
        if isinstance(value, list):
            return list(value)
        if isinstance(value, str):
            return list(value)
        if isinstance(value, RangeVal):
            return value.to_list()
        if isinstance(value, Tensor):
            if len(value.shape) == 1:
                return list(value.data)
            if len(value.shape) == 2:
                return [value.index(i, node["line"], node["col"]) for i in range(value.shape[0])]
            raise SafeRuntimeError("can only iterate 1-D or 2-D tensors", node["line"], node["col"])
        if isinstance(value, dict):
            return list(value.keys())
        raise SafeRuntimeError(
            f"cannot iterate over a {type_name(value)} (expected list, str, range, or tensor)",
            node["line"], node["col"])

    def _check_type(self, value, type_str, node):
        """Validate (and possibly widen) a value against a type annotation."""
        line, col = node["line"], node["col"]
        t = type_str.strip()
        if t in ("int", "i64", "u64", "i32", "usize"):
            if isinstance(value, bool) or not isinstance(value, int):
                raise SafeRuntimeError(f"expected int, got {type_name(value)}", line, col)
            return value
        if t in ("float", "f64", "f32"):
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise SafeRuntimeError(f"expected float, got {type_name(value)}", line, col)
            return float(value)
        if t == "str":
            if not isinstance(value, str):
                raise SafeRuntimeError(f"expected str, got {type_name(value)}", line, col)
            return value
        if t == "bool":
            if not isinstance(value, bool):
                raise SafeRuntimeError(f"expected bool, got {type_name(value)}", line, col)
            return value
        if t.startswith("[") or t.startswith("Vec<"):
            if not isinstance(value, list):
                raise SafeRuntimeError(f"expected list, got {type_name(value)}", line, col)
            return value
        if t == "tensor":
            if not isinstance(value, Tensor):
                raise SafeRuntimeError(f"expected tensor, got {type_name(value)}", line, col)
            return value
        if t in ("Option", "Option<") or t.startswith("Option<"):
            if not isinstance(value, OptionVal):
                raise SafeRuntimeError(f"expected Option, got {type_name(value)}", line, col)
            return value
        if t == "fn":
            return value
        # User-defined type.
        if t in self.struct_types or t in self.enum_types:
            if isinstance(value, (StructVal, EnumVal)) and value.type_name == t:
                return value
            raise SafeRuntimeError(f"expected {t}, got {type_name(value)}", line, col)
        # Unknown annotation names are accepted as documentation only.
        return value

    # -- builtins ----------------------------------------------------------------
    def _add(self, name, func, mutable=False):
        self.global_env.declare(name, BuiltinVal(name, func), mutable=mutable)

    def _install_builtins(self):
        g = self.global_env

        def err(msg, node):
            raise SafeRuntimeError(msg, node["line"], node["col"])

        def need(args, lo, hi, name, node):
            if not (lo <= len(args) <= hi):
                exp = str(lo) if lo == hi else f"{lo}..{hi}"
                err(f"{name} expects {exp} argument(s), got {len(args)}", node)

        def b_print(interp, args, node):
            sys.stdout.write(" ".join(aegis_str(a) for a in args) + "\n")
            sys.stdout.flush()
            return UNIT

        def b_len(interp, args, node):
            need(args, 1, 1, "len", node)
            v = args[0]
            if isinstance(v, (list, str, dict)):
                return len(v)
            if isinstance(v, Tensor):
                return v.size()
            err(f"len() does not accept a {type_name(v)}", node)

        def b_range(interp, args, node):
            need(args, 1, 2, "range", node)
            if len(args) == 1:
                start, stop = 0, args[0]
            else:
                start, stop = args
            for v in (start, stop):
                if isinstance(v, bool) or not isinstance(v, int):
                    err("range() bounds must be integers", node)
            rv = RangeVal(start, stop, False)
            if len(rv.to_list()) > MAX_ALLOC:
                err("range is too large", node)
            return rv

        def b_str(interp, args, node):
            need(args, 1, 1, "str", node)
            return aegis_str(args[0])

        def b_int(interp, args, node):
            need(args, 1, 1, "int", node)
            v = args[0]
            if isinstance(v, bool):
                err("int() cannot convert a bool", node)
            if isinstance(v, int):
                return v
            if isinstance(v, float):
                return int(v)
            if isinstance(v, str):
                try:
                    return int(v.strip())
                except ValueError:
                    err(f"cannot parse int from {v!r}", node)
            err(f"int() cannot convert a {type_name(v)}", node)

        def b_float(interp, args, node):
            need(args, 1, 1, "float", node)
            v = args[0]
            if isinstance(v, bool):
                err("float() cannot convert a bool", node)
            if isinstance(v, (int, float)):
                return float(v)
            if isinstance(v, str):
                try:
                    return float(v.strip())
                except ValueError:
                    err(f"cannot parse float from {v!r}", node)
            err(f"float() cannot convert a {type_name(v)}", node)

        def numeric1(name, fn):
            def impl(interp, args, node):
                need(args, 1, 1, name, node)
                v = args[0]
                if not is_number(v):
                    err(f"{name}() expects a number, got {type_name(v)}", node)
                try:
                    return fn(float(v))
                except (ValueError, OverflowError) as exc:
                    err(f"{name}() failed: {exc}", node)
            return impl

        def b_min(interp, args, node):
            need(args, 1, 100000, "min", node)
            vals = args[0] if len(args) == 1 and isinstance(args[0], list) else args
            if not vals:
                err("min() of an empty collection", node)
            if not all(is_number(v) for v in vals):
                err("min() expects numbers", node)
            return min(vals)

        def b_max(interp, args, node):
            need(args, 1, 100000, "max", node)
            vals = args[0] if len(args) == 1 and isinstance(args[0], list) else args
            if not vals:
                err("max() of an empty collection", node)
            if not all(is_number(v) for v in vals):
                err("max() expects numbers", node)
            return max(vals)

        def b_pow(interp, args, node):
            need(args, 2, 2, "pow", node)
            if not all(is_number(v) for v in args):
                err("pow() expects numbers", node)
            try:
                result = args[0] ** args[1]
            except OverflowError:
                err("pow() overflowed", node)
            if isinstance(result, complex):
                err("pow() produced a complex result", node)
            return result

        def b_tensor(interp, args, node):
            need(args, 1, 1, "tensor", node)
            v = args[0]
            if is_number(v):
                return Tensor.from_nested(float(v), node["line"], node["col"])
            return Tensor.from_nested(v, node["line"], node["col"])

        def b_shape_zeros(interp, args, node, fill):
            if len(args) == 1 and isinstance(args[0], list):
                shape = args[0]
            elif len(args) == 1 and isinstance(args[0], int):
                shape = [args[0]]
            else:
                shape = args
            return Tensor.filled(shape, fill, node["line"], node["col"])

        def b_zeros(interp, args, node):
            need(args, 1, 3, "zeros", node)
            return b_shape_zeros(interp, args, node, 0.0)

        def b_ones(interp, args, node):
            need(args, 1, 3, "ones", node)
            return b_shape_zeros(interp, args, node, 1.0)

        def b_eye(interp, args, node):
            need(args, 1, 1, "eye", node)
            return Tensor.eye(args[0], node["line"], node["col"])

        def b_randn(interp, args, node):
            need(args, 1, 2, "randn", node)
            shape = args[0]
            seed = args[1] if len(args) == 2 else 0
            if isinstance(seed, bool) or not isinstance(seed, int):
                err("randn seed must be an integer", node)
            if isinstance(shape, int):
                shape = [shape]
            return Tensor.random_normal(shape, seed, node["line"], node["col"])

        def b_argmax(interp, args, node):
            need(args, 1, 1, "argmax", node)
            try:
                values = flatten_numbers(args[0])
            except ValueError:
                err("argmax() expects a list or tensor of numbers", node)
            if not values:
                err("argmax() of an empty collection", node)
            best = 0
            for i, v in enumerate(values):
                if v > values[best]:
                    best = i
            return best

        def b_one_hot(interp, args, node):
            need(args, 2, 2, "one_hot", node)
            idx, size = args
            if isinstance(idx, bool) or not isinstance(idx, int) \
                    or isinstance(size, bool) or not isinstance(size, int):
                err("one_hot() expects integers", node)
            if size < 0 or idx < 0 or idx >= size:
                err(f"one_hot index {idx} out of range for size {size}", node)
            return [1.0 if i == idx else 0.0 for i in range(size)]

        def b_some(interp, args, node):
            need(args, 1, 1, "Some", node)
            return OptionVal(True, args[0])

        def b_exit(interp, args, node):
            code = 0
            if args:
                code = args[0]
                if isinstance(code, bool) or not isinstance(code, int):
                    err("exit() code must be an integer", node)
            raise SystemExit(code)

        def b_input(interp, args, node):
            need(args, 0, 1, "input", node)
            prompt = ""
            if args:
                if not isinstance(args[0], str):
                    err("input() prompt must be a str", node)
                prompt = args[0]
            line = sys.stdin.readline()
            if line == "":
                err("input() reached end of input", node)
            return line.rstrip("\n").rstrip("\r")

        def file_error(action, path, exc, node):
            err(f"{action} failed for {path!r}: {exc.strerror or exc}", node)

        def b_read_text(interp, args, node):
            need(args, 1, 1, "read_text", node)
            path = args[0]
            if not isinstance(path, str):
                err("read_text() path must be a str", node)
            try:
                with open(path, "r", encoding="utf-8") as fh:
                    return fh.read()
            except OSError as exc:
                file_error("read_text", path, exc, node)

        def b_write_text(interp, args, node):
            need(args, 2, 2, "write_text", node)
            path, text = args
            if not isinstance(path, str) or not isinstance(text, str):
                err("write_text() expects (path: str, text: str)", node)
            try:
                with open(path, "w", encoding="utf-8") as fh:
                    fh.write(text)
            except OSError as exc:
                file_error("write_text", path, exc, node)
            return UNIT

        def b_read_lines(interp, args, node):
            text = b_read_text(interp, args, node)
            return text.splitlines()

        def b_exists(interp, args, node):
            need(args, 1, 1, "exists", node)
            if not isinstance(args[0], str):
                err("exists() path must be a str", node)
            return os.path.exists(args[0])

        def b_list_dir(interp, args, node):
            need(args, 1, 1, "list_dir", node)
            path = args[0]
            if not isinstance(path, str):
                err("list_dir() path must be a str", node)
            try:
                return sorted(os.listdir(path))
            except OSError as exc:
                file_error("list_dir", path, exc, node)

        def b_env(interp, args, node):
            need(args, 1, 2, "env", node)
            name = args[0]
            if not isinstance(name, str):
                err("env() name must be a str", node)
            if name in os.environ:
                return os.environ[name]
            if len(args) == 2:
                return args[1]
            err(f"environment variable {name!r} is not set", node)

        def b_args(interp, args, node):
            need(args, 0, 0, "args", node)
            return list(interp.program_args)

        def b_cwd(interp, args, node):
            need(args, 0, 0, "cwd", node)
            return os.getcwd()

        def b_json_parse(interp, args, node):
            need(args, 1, 1, "json_parse", node)
            if not isinstance(args[0], str):
                err("json_parse() expects a str", node)
            try:
                return json.loads(args[0])
            except json.JSONDecodeError as exc:
                err(f"invalid JSON: {exc.msg}", node)

        def b_json_stringify(interp, args, node):
            need(args, 1, 1, "json_stringify", node)
            try:
                return json.dumps(interp._to_jsonable(args[0], node), ensure_ascii=False)
            except (TypeError, ValueError) as exc:
                err(f"cannot convert value to JSON: {exc}", node)

        self._add("print", b_print)
        self._add("len", b_len)
        self._add("range", b_range)
        self._add("str", b_str)
        self._add("int", b_int)
        self._add("float", b_float)
        self._add("abs", numeric1("abs", abs))
        self._add("sqrt", numeric1("sqrt", lambda x: math.sqrt(x) if x >= 0 else (_ for _ in ()).throw(ValueError("sqrt of a negative number"))))
        self._add("exp", numeric1("exp", math.exp))
        self._add("log", numeric1("log", lambda x: math.log(x) if x > 0 else (_ for _ in ()).throw(ValueError("log of a non-positive number"))))
        self._add("sin", numeric1("sin", math.sin))
        self._add("cos", numeric1("cos", math.cos))
        self._add("tan", numeric1("tan", math.tan))
        self._add("floor", numeric1("floor", lambda x: float(math.floor(x))))
        self._add("ceil", numeric1("ceil", lambda x: float(math.ceil(x))))
        self._add("round", numeric1("round", lambda x: float(round(x))))
        self._add("min", b_min)
        self._add("max", b_max)
        self._add("pow", b_pow)
        self._add("tensor", b_tensor)
        self._add("zeros", b_zeros)
        self._add("ones", b_ones)
        self._add("eye", b_eye)
        self._add("randn", b_randn)
        self._add("argmax", b_argmax)
        self._add("one_hot", b_one_hot)
        self._add("Some", b_some)
        self._add("input", b_input)
        self._add("exit", b_exit)
        self._add("read_text", b_read_text)
        self._add("write_text", b_write_text)
        self._add("read_lines", b_read_lines)
        self._add("exists", b_exists)
        self._add("list_dir", b_list_dir)
        self._add("env", b_env)
        self._add("args", b_args)
        self._add("cwd", b_cwd)
        self._add("json_parse", b_json_parse)
        self._add("json_stringify", b_json_stringify)
        g.declare("None", NONE, mutable=False)

    def _to_jsonable(self, v, node):
        if v is UNIT:
            return None
        if isinstance(v, bool) or isinstance(v, (int, float, str)) \
                or v is None:
            return v
        if isinstance(v, list):
            return [self._to_jsonable(x, node) for x in v]
        if isinstance(v, dict):
            return {k: self._to_jsonable(val, node) for k, val in v.items()}
        if isinstance(v, Tensor):
            return v.tolist()
        if isinstance(v, StructVal):
            return {k: self._to_jsonable(val, node) for k, val in v.fields.items()}
        if isinstance(v, OptionVal):
            return self._to_jsonable(v.value, node) if v.some else None
        if isinstance(v, EnumVal):
            if not v.args:
                return v.variant
            if len(v.args) == 1:
                return self._to_jsonable(v.args[0], node)
            return [self._to_jsonable(a, node) for a in v.args]
        raise SafeRuntimeError(f"cannot convert a {type_name(v)} to JSON",
                               node["line"], node["col"])
