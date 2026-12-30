"""Development backend for DEVX: a tree-walking interpreter.

Executes the checked AST.  The checker has already enforced types,
immutability, ownership and exhaustiveness; the interpreter still
performs runtime safety checks (bounds, division by zero, unwrap on
None, file errors, call depth) so that even unchecked paths fail
cleanly.  This backend is the semantics reference: the C production
backend must produce identical stdout on the conformance suite.
"""

import json
import math
import os
import sys

from diag import DevxError
from typesys import F64, I64

MAX_CALL_DEPTH = 500
MAX_ALLOC = 1_000_000


class UnitVal:
    def __repr__(self):
        return "()"


UNIT = UnitVal()


class StructVal:
    __slots__ = ("type_name", "fields")

    def __init__(self, type_name, fields):
        self.type_name = type_name
        self.fields = fields


class EnumVal:
    __slots__ = ("type_name", "variant", "args")

    def __init__(self, type_name, variant, args):
        self.type_name = type_name
        self.variant = variant
        self.args = args


class TypeVal:
    __slots__ = ("name",)

    def __init__(self, name):
        self.name = name


class CtorVal:
    __slots__ = ("enum_name", "variant")

    def __init__(self, enum_name, variant):
        self.enum_name = enum_name
        self.variant = variant


class FnVal:
    __slots__ = ("decl",)

    def __init__(self, decl):
        self.decl = decl


class ClosVal:
    """A closure: a lambda node plus its captured bindings (snapshot env
    whose parent is the global env). Capture cells persist across calls."""

    def __init__(self, node, cap_env):
        self.node = node
        self.cap_env = cap_env


class BuiltinVal:
    __slots__ = ("name", "func")

    def __init__(self, name, func):
        self.name = name
        self.func = func


class DebugQuit(Exception):
    pass


class ReturnSignal(Exception):
    def __init__(self, value):
        self.value = value


class BreakSignal(Exception):
    def __init__(self, value):
        self.value = value


class ContinueSignal(Exception):
    pass


class Binding:
    __slots__ = ("value", "mutable", "ty")

    def __init__(self, value, mutable=False, ty=None):
        self.value = value
        self.mutable = mutable
        self.ty = ty


class Env:
    def __init__(self, parent=None):
        self.parent = parent
        self.vars = {}

    def child(self):
        return Env(self)

    def find_binding(self, name):
        env = self
        while env is not None:
            if name in env.vars:
                return env.vars[name]
            env = env.parent
        return None

    def declare(self, name, value, mutable=False, ty=None):
        self.vars[name] = Binding(value, mutable, ty)


def is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def is_number(v):
    return (isinstance(v, (int, float)) and not isinstance(v, bool))


def coerce(value, ty):
    """Widen int to float where the static type is f64 (only widening)."""
    if ty == F64 and is_int(value):
        return float(value)
    if ty and ty[0] == "list" and isinstance(value, list):
        return [coerce(v, ty[1]) for v in value]
    if ty and ty[0] == "tuple" and isinstance(value, tuple) \
            and len(value) == len(ty[1]):
        return tuple(coerce(v, et) for v, et in zip(value, ty[1]))
    return value


def devx_str(v):
    if v is UNIT:
        return "()"
    if v is None:  # JSON null
        return "null"
    if isinstance(v, bool):
        return "true" if v else "false"
    if is_int(v):
        return str(v)
    if isinstance(v, float):
        if math.isfinite(v) and v == int(v) and abs(v) < 1e15:
            return f"{v:.1f}"
        return repr(v)
    if isinstance(v, str):
        return v
    if isinstance(v, list):
        return "[" + ", ".join(devx_str(x) for x in v) + "]"
    if isinstance(v, tuple):
        inner = ", ".join(devx_str(x) for x in v)
        return f"({inner}{',' if len(v) == 1 else ''})"
    if isinstance(v, dict):
        return json.dumps(v, ensure_ascii=False)
    if isinstance(v, StructVal):
        inner = ", ".join(f"{k}: {devx_str(val)}" for k, val in v.fields.items())
        return f"{v.type_name.rsplit('.', 1)[-1]} {{ {inner} }}"
    if isinstance(v, EnumVal):
        label = v.variant if v.type_name in ("Option", "Result") \
            else f"{v.type_name.rsplit('.', 1)[-1]}.{v.variant}"
        if v.args:
            return f"{label}({', '.join(devx_str(a) for a in v.args)})"
        return label
    if isinstance(v, ClosVal):
        return "<closure>"
    if isinstance(v, (FnVal, BuiltinVal)):
        return "<fn>"
    if isinstance(v, TypeVal):
        return f"<type {v.name}>"
    if isinstance(v, CtorVal):
        return f"<ctor {v.enum_name}.{v.variant}>"
    return str(v)


def devx_equal(a, b):
    if is_number(a) and is_number(b):
        return a == b
    if type(a) is not type(b):
        return a is None and b is None
    if isinstance(a, list):
        return len(a) == len(b) and all(devx_equal(x, y) for x, y in zip(a, b))
    if isinstance(a, tuple):
        return len(a) == len(b) and all(devx_equal(x, y) for x, y in zip(a, b))
    if isinstance(a, dict):
        return a.keys() == b.keys() and all(devx_equal(a[k], b[k]) for k in a)
    if isinstance(a, StructVal):
        return (a.type_name == b.type_name
                and a.fields.keys() == b.fields.keys()
                and all(devx_equal(a.fields[k], b.fields[k]) for k in a.fields))
    if isinstance(a, EnumVal):
        return (a.type_name == b.type_name and a.variant == b.variant
                and len(a.args) == len(b.args)
                and all(devx_equal(x, y) for x, y in zip(a.args, b.args)))
    return a == b


def clone_value(v):
    if isinstance(v, list):
        return [clone_value(x) for x in v]
    if isinstance(v, tuple):
        return tuple(clone_value(x) for x in v)
    if isinstance(v, dict):
        return {k: clone_value(val) for k, val in v.items()}
    if isinstance(v, StructVal):
        return StructVal(v.type_name,
                         {k: clone_value(val) for k, val in v.fields.items()})
    if isinstance(v, EnumVal):
        return EnumVal(v.type_name, v.variant, [clone_value(a) for a in v.args])
    return v


def typename_of(v):
    if v is UNIT:
        return "void"
    if isinstance(v, bool):
        return "bool"
    if is_int(v):
        return "i64"
    if isinstance(v, float):
        return "f64"
    if isinstance(v, str):
        return "str"
    if isinstance(v, list):
        return "list"
    if isinstance(v, tuple):
        return "tuple"
    if isinstance(v, StructVal):
        return v.type_name
    if isinstance(v, EnumVal):
        return v.type_name
    if isinstance(v, dict):
        return "json"
    return "value"


class Interpreter:
    def __init__(self, info, program_args=None):
        self.info = info
        self.entry = info.get("entry")
        self.structs = info["structs"]
        self.enums = info["enums"]
        self.fns = info["fns"]
        self.global_env = Env()
        self.call_depth = 0
        self.trace = False
        self.breakpoints = set()
        self.program_args = list(program_args or [])
        for name, (_ty, value) in info["consts"].items():
            self.global_env.declare(name, value, mutable=False, ty=_ty)
        for name, decl in self.fns.items():
            self.global_env.declare(name, FnVal(decl), mutable=False)
        self._install_builtins()

    # -- entry -----------------------------------------------------------
    def run_main(self):
        binding = self.global_env.find_binding(self.entry or "main")
        if binding is None:
            raise DevxError("no `main` function found (a program needs `fn main()`)")
        return self.call_function(binding.value.decl, [], None)

    def _err(self, message, node):
        if isinstance(node, dict):
            return DevxError(message, node.get("line"), node.get("col"),
                             node.get("file"))
        return DevxError(message)

    # -- statements --------------------------------------------------------
    def exec_block(self, node, env):
        child = env.child()
        result = UNIT
        body = node["body"]
        for i, stmt in enumerate(body):
            value = self.exec_stmt(stmt, child)
            result = value if (i == len(body) - 1 and stmt["kind"] == "exprstmt") else UNIT
        return result

    def exec_stmt(self, node, env):
        kind = node["kind"]
        if kind == "let":
            value = self.eval(node["init"], env)
            declared = node.get("declared_ty") or node["init"].get("ty")
            value = coerce(value, declared)
            names = node.get("names")
            if names:
                for i, nm in enumerate(names):
                    et = declared[1][i] if declared and declared[0] == "tuple" \
                        and i < len(declared[1]) else None
                    env.declare(nm, value[i], mutable=node["mutable"], ty=et)
            else:
                env.declare(node["name"], value, mutable=node["mutable"], ty=declared)
            return UNIT
        if kind == "exprstmt":
            return self.eval(node["value"], env)
        if kind == "arena":
            # Interpreter memory is GC-managed; the checker enforces the
            # same escape rules for both backends.
            self.exec_block(node["body"], env)
            return UNIT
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
                if not self.eval(node["cond"], env):
                    break
                try:
                    self.exec_block(node["body"], env)
                except ContinueSignal:
                    continue
                except BreakSignal:
                    break
            return UNIT
        if kind == "for":
            iterable = self.eval(node["iterable"], env)
            elem_ty = node.get("elem_ty")
            if isinstance(iterable, (list, str)):
                idx = 0
                while idx < len(iterable):
                    item = iterable[idx]
                    idx += 1
                    loop_env = env.child()
                    loop_env.declare(node["var"], coerce(item, elem_ty),
                                     mutable=node["mutable"], ty=elem_ty)
                    try:
                        self.exec_block(node["body"], loop_env)
                    except ContinueSignal:
                        continue
                    except BreakSignal:
                        break
            elif isinstance(iterable, RangeMarker):
                for item in iterable.to_indices():
                    loop_env = env.child()
                    loop_env.declare(node["var"], item,
                                     mutable=node["mutable"], ty=elem_ty)
                    try:
                        self.exec_block(node["body"], loop_env)
                    except ContinueSignal:
                        continue
                    except BreakSignal:
                        break
            else:
                raise self._err("internal: bad iterable", node)
            return UNIT
        return self.eval(node, env)

    # -- expressions ---------------------------------------------------------
    def eval(self, node, env):
        kind = node["kind"]
        handler = getattr(self, f"eval_{kind}", None)
        if handler is None:
            raise self._err(f"internal: unknown node {kind!r}", node)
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
        out = []
        for part in node["parts"]:
            if part["kind"] == "lit":
                out.append(part["text"])
            else:
                out.append(devx_str(self.eval(part["node"], env)))
        return "".join(out)

    def eval_name(self, node, env):
        name = node["name"]
        resolved = node.get("resolved") or {}
        if resolved.get("kind") in ("fn", "const"):
            b = self.global_env.find_binding(resolved["name"])
            if b is not None:
                return b.value
        if resolved.get("kind") == "typename":
            return TypeVal(resolved["name"])
        binding = env.find_binding(name)
        if binding is not None:
            return binding.value
        if name == "None":
            return EnumVal("Option", "None", [])
        if name in ("Some", "Ok", "Err"):
            return CtorVal("Option" if name == "Some" else "Result", name)
        if name in self.structs or name in self.enums or name in ("Option", "Result"):
            return TypeVal(name)
        raise self._err(f"unknown variable {name!r}", node)

    def eval_tuple(self, node, env):
        values = [self.eval(e, env) for e in node["elements"]]
        ty = node.get("ty")
        if ty is not None and ty[0] == "tuple" and len(ty[1]) == len(values):
            values = [coerce(v, et) for v, et in zip(values, ty[1])]
        return tuple(values)

    def eval_list(self, node, env):
        values = [self.eval(e, env) for e in node["elements"]]
        elem_ty = node.get("elem_ty")
        if elem_ty is not None:
            values = [coerce(v, elem_ty) for v in values]
        if len(values) > MAX_ALLOC:
            raise self._err("list is too large", node)
        return values

    def eval_block(self, node, env):
        return self.exec_block(node, env)

    def eval_if(self, node, env):
        if self.eval(node["cond"], env):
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

    def eval_unary(self, node, env):
        value = self.eval(node["operand"], env)
        if node["op"] == "!":
            return not value
        return -value

    def eval_range(self, node, env):
        start = self.eval(node["start"], env)
        stop = self.eval(node["end"], env)
        return RangeMarker(start, stop, node["inclusive"])

    def eval_binop(self, node, env):
        op = node["op"]
        if op in ("and", "&&"):
            left = self.eval(node["left"], env)
            if not left:
                return False
            return bool(self.eval(node["right"], env))
        if op in ("or", "||"):
            left = self.eval(node["left"], env)
            if left:
                return True
            return bool(self.eval(node["right"], env))
        left = self.eval(node["left"], env)
        right = self.eval(node["right"], env)
        return self._apply_binop(op, left, right, node)

    def _apply_binop(self, op, left, right, node):
        if op == "==":
            return devx_equal(left, right)
        if op == "!=":
            return not devx_equal(left, right)
        if op in ("<", "<=", ">", ">="):
            if op == "<":
                return left < right
            if op == "<=":
                return left <= right
            if op == ">":
                return left > right
            return left >= right
        if op == "+" and isinstance(left, str) and isinstance(right, str):
            result = left + right
            if len(result) > MAX_ALLOC:
                raise self._err("string is too large", node)
            return result
        if op == "+" and isinstance(left, list) and isinstance(right, list):
            result = left + right
            if len(result) > MAX_ALLOC:
                raise self._err("list is too large", node)
            return result
        if op == "*" and isinstance(left, str) and is_int(right):
            return self._repeat(left, right, node)
        if op == "*" and isinstance(right, str) and is_int(left):
            return self._repeat(right, left, node)
        if op == "*" and isinstance(left, list) and is_int(right):
            return self._repeat_list(left, right, node)
        if op == "*" and isinstance(right, list) and is_int(left):
            return self._repeat_list(right, left, node)
        if not (is_number(left) and is_number(right)):
            raise self._err(f"operator `{op}` cannot be applied here", node)
        if op == "+":
            return left + right
        if op == "-":
            return left - right
        if op == "*":
            return left * right
        if op == "/":
            return self._div(left, right, node)
        if op == "%":
            return self._mod(left, right, node)
        if op == "**":
            return self._pow(left, right, node)
        raise self._err(f"unknown operator `{op}`", node)

    def _repeat(self, s, n, node):
        if n < 0 or len(s) * n > MAX_ALLOC:
            raise self._err("string repeat is too large or negative", node)
        return s * n

    def _repeat_list(self, xs, n, node):
        if n < 0 or len(xs) * n > MAX_ALLOC:
            raise self._err("list repeat is too large or negative", node)
        return xs * n

    def _div(self, a, b, node):
        if b == 0:
            raise self._err("division by zero", node)
        if is_int(a) and is_int(b):
            q = abs(a) // abs(b)
            return q if (a < 0) == (b < 0) else -q
        return a / b

    def _mod(self, a, b, node):
        if b == 0:
            raise self._err("division by zero (in `%`)", node)
        if is_int(a) and is_int(b):
            q = self._div(a, b, node)
            return a - q * b
        r = math.fmod(a, b)
        if r != 0.0 and ((r < 0) != (b < 0)):
            r += b
        return r

    def _pow(self, a, b, node):
        if is_int(a) and is_int(b):
            if b < 0:
                raise self._err("negative exponent for integer `**` (use floats)", node)
            result = a ** b
            if isinstance(result, int) and abs(result) > 10**18:
                # still exact; Python handles bigints, C backend wraps —
                # documented divergence guard: error beyond i64 range.
                if result.bit_length() > 63:
                    raise self._err("integer overflow in `**`", node)
            return result
        try:
            result = float(a) ** float(b)
        except (OverflowError, ValueError, ZeroDivisionError):
            raise self._err("`pow` domain/overflow error", node)
        if isinstance(result, complex):
            raise self._err("`pow` produced a complex result", node)
        return result

    def eval_struct_lit(self, node, env):
        spec = self.structs.get(node["type_name"])
        provided = {}
        for fname, fnode in node["fields"]:
            provided[fname] = self.eval(fnode, env)
        fields = {}
        for f in spec["fields"]:
            fname = f["name"]
            if fname in provided:
                value = provided[fname]
            else:
                value = self.eval(f["default"], self.global_env)
            fields[fname] = coerce(value, f["ty"])
        return StructVal(node["type_name"], fields)

    def eval_ctor_shorthand(self, node, env):
        expected = node.get("ty")
        enum_name = None
        if expected and expected[0] == "option":
            enum_name = "Option"
        elif expected and expected[0] == "result":
            enum_name = "Result"
        elif expected and expected[0] == "named":
            enum_name = expected[1]
        if enum_name is None:
            raise self._err(f"`.{node['name']}` needs an explicit type", node)
        args = [self.eval(a, env) for a in node["args"]]
        return self._construct(enum_name, node["name"], args, node)

    def _construct(self, enum_name, variant, args, node):
        # Coerce payloads to declared types where known.
        if enum_name == "Option":
            return EnumVal("Option", variant, args)
        if enum_name == "Result":
            return EnumVal("Result", variant, args)
        spec = self.enums.get(enum_name)
        if spec is not None and variant in spec["variants"]:
            payload_tys = spec["variants"][variant]
            args = [coerce(a, t) for a, t in zip(args, payload_tys)]
        return EnumVal(enum_name, variant, args)

    def eval_field(self, node, env):
        resolved = node.get("resolved") or {}
        if resolved.get("kind") == "const":
            b = self.global_env.find_binding(resolved["name"])
            if b is not None:
                return b.value
        if resolved.get("kind") == "ctor":
            return EnumVal(resolved["enum"], resolved["variant"], [])
        if resolved.get("kind") == "ctorref":
            return CtorVal(resolved["enum"], resolved["variant"])
        if resolved.get("kind") == "typename":
            return TypeVal(resolved["name"])
        receiver = self.eval(node["receiver"], env)
        name = node["name"]
        if isinstance(receiver, TypeVal):
            tname = receiver.name
            if tname == "Option":
                if name == "None":
                    return EnumVal("Option", "None", [])
                return CtorVal("Option", "Some")
            if tname == "Result":
                return CtorVal("Result", name)
            spec = self.enums.get(tname)
            if spec is not None:
                if spec["variants"].get(name):
                    return CtorVal(tname, name)
                return EnumVal(tname, name, [])
            raise self._err(f"type {tname!r} has no field {name!r}", node)
        if isinstance(receiver, StructVal):
            if name in receiver.fields:
                return receiver.fields[name]
            raise self._err(f"{receiver.type_name} has no field {name!r}", node)
        if isinstance(receiver, tuple):
            return receiver[int(name)]
        if isinstance(receiver, dict):
            if name in receiver:
                return receiver[name]
            raise self._err(f"object has no key {name!r}", node)
        raise self._err(f"cannot access field {name!r} on a {typename_of(receiver)}",
                        node)

    def eval_index(self, node, env):
        container = self.eval(node["container"], env)
        index = self.eval(node["index"], env)
        if isinstance(index, RangeMarker):
            return self._slice(container, index, node)
        if isinstance(container, (list, str)):
            self._check_index(index, len(container), node)
            return container[index]
        if isinstance(container, dict):
            if not isinstance(index, str):
                raise self._err("object keys must be strings", node)
            if index not in container:
                raise self._err(f"object has no key {index!r}", node)
            return container[index]
        raise self._err(f"cannot index a {typename_of(container)}", node)

    def _check_index(self, index, size, node):
        if not is_int(index):
            raise self._err("indices must be integers", node)
        if index < 0 or index >= size:
            raise self._err(f"index {index} out of bounds (size is {size})", node)

    def _slice(self, container, rv, node):
        indices = rv.to_indices()
        if isinstance(container, list):
            out = []
            for i in indices:
                self._check_index(i, len(container), node)
                out.append(container[i])
            return out
        if isinstance(container, str):
            chars = []
            for i in indices:
                self._check_index(i, len(container), node)
                chars.append(container[i])
            return "".join(chars)
        raise self._err("cannot slice this value", node)

    def eval_assign(self, node, env):
        target = node["target"]
        value = self.eval(node["value"], env)
        if node["op"] != "=":
            current = self.eval(target, env)
            value = self._apply_binop(node["op"][:-1], current, value, node)
        self._assign_target(target, value, env, node)
        return value

    def _assign_target(self, target, value, env, node):
        kind = target["kind"]
        if kind == "name":
            binding = env.find_binding(target["name"])
            if binding is None:
                raise self._err(f"unknown variable {target['name']!r}", node)
            binding.value = coerce(value, binding.ty)
            return
        if kind == "field":
            receiver = self.eval(target["receiver"], env)
            ty = None
            if isinstance(receiver, StructVal):
                spec = self.structs.get(receiver.type_name)
                if spec:
                    for f in spec["fields"]:
                        if f["name"] == target["name"]:
                            ty = f["ty"]
                receiver.fields[target["name"]] = coerce(value, ty)
                return
            if isinstance(receiver, dict):
                receiver[target["name"]] = value
                return
            raise self._err("cannot assign this field", node)
        if kind == "index":
            container = self.eval(target["container"], env)
            index = self.eval(target["index"], env)
            if isinstance(container, list):
                self._check_index(index, len(container), node)
                elem_ty = None
                cty = target["container"].get("ty")
                if cty and cty[0] == "list":
                    elem_ty = cty[1]
                container[index] = coerce(value, elem_ty)
                return
            if isinstance(container, dict):
                container[index] = value
                return
            raise self._err("cannot assign into this value", node)
        raise self._err("invalid assignment target", node)

    def eval_call(self, node, env):
        func_node = node["func"]
        resolved = node.get("resolved") or {}
        if resolved.get("kind") == "ctor":
            args = [self.eval(a, env) for a in node["args"]]
            return self._construct(resolved["enum"], resolved["variant"], args, node)
        if resolved.get("kind") == "fn":
            b = self.global_env.find_binding(resolved["name"])
            if b is not None and isinstance(b.value, FnVal):
                args = [self.eval(a, env) for a in node["args"]]
                return self._call_value(b.value, args, node, env, func_node)
        func = self.eval(func_node, env)
        args = [self.eval(a, env) for a in node["args"]]
        return self._call_value(func, args, node, env, func_node)

    def _call_value(self, func, args, node, env, func_node=None):
        if isinstance(func, ClosVal):
            return self._call_closure(func, args, node)
        if isinstance(func, FnVal):
            shared = self._shared_bindings(func.decl, args, node, env, func_node)
            return self.call_function(func.decl, args, node, shared_bindings=shared,
                                      param_tys=node.get("param_tys"))
        if isinstance(func, BuiltinVal):
            return func.func(self, args, node)
        if isinstance(func, CtorVal):
            return self._construct(func.enum_name, func.variant, args, node)
        if isinstance(func, TypeVal):
            raise self._err(f"type {func.name!r} is not callable", node)
        raise self._err(f"value of type {typename_of(func)} is not callable", node)

    def eval_lambda(self, node, env):
        cap_env = Env(self.global_env)
        for cap in node.get("captures", []):
            binding = env.find_binding(cap["name"])
            if binding is None:
                raise self._err(
                    f"internal: capture {cap['name']!r} not found", node)
            cap_env.declare(cap["name"], binding.value,
                            mutable=cap["written"], ty=cap["ty"])
        return ClosVal(node, cap_env)

    def _call_closure(self, clos, args, node):
        if self.call_depth >= MAX_CALL_DEPTH:
            raise self._err(
                "maximum call depth exceeded (possible infinite recursion)",
                node)
        lnode = clos.node
        params = lnode["params"]
        param_tys = lnode.get("param_tys") or [p["ty"] for p in params]
        call_env = Env(clos.cap_env)
        for i, prm in enumerate(params):
            pty = param_tys[i]
            call_env.declare(prm["name"], coerce(args[i], pty),
                             mutable=bool(prm["mutable"]), ty=pty)
        if self.trace:
            shown = ", ".join(devx_str(a) for a in args)
            sys.stderr.write("  " * self.call_depth
                             + f"call <lambda>({shown})\n")
            sys.stderr.flush()
        self.call_depth += 1
        try:
            if lnode["body_is_expr"]:
                result = self.eval(lnode["body"], call_env)
            else:
                try:
                    result = self.exec_block(lnode["body"], call_env)
                except ReturnSignal as r:
                    result = r.value
        finally:
            self.call_depth -= 1
        if self.trace:
            sys.stderr.write("  " * self.call_depth
                             + f"return <lambda> = {devx_str(result)}\n")
            sys.stderr.flush()
        return result

    def _shared_bindings(self, decl, args, node, env, func_node):
        """For `ref` parameters called with a plain variable, share the
        caller's Binding so scalar mutation is visible to the caller."""
        shared = []
        for i, p in enumerate(decl["params"]):
            shared.append(None)
            if i >= len(args):
                continue
            if p["mode"] in ("ref", "mutref"):
                arg_node = node["args"][i] if node and node["kind"] == "call" else None
                if arg_node is not None and arg_node["kind"] == "name":
                    binding = env.find_binding(arg_node["name"])
                    if binding is not None:
                        shared[i] = binding
        return shared

    def call_function(self, decl, args, node, shared_bindings=None, param_tys=None):
        if self.call_depth >= MAX_CALL_DEPTH:
            raise self._err("maximum call depth exceeded (possible infinite recursion)",
                            node)
        params = decl["params"]
        required = sum(1 for p in params if p["default"] is None)
        if not (required <= len(args) <= len(params)):
            raise self._err(
                f"{decl['name']} expects {required}..{len(params)} argument(s), "
                f"got {len(args)}", node)
        call_env = Env(self.global_env)
        for i, p in enumerate(params):
            pty = param_tys[i] if param_tys and i < len(param_tys) else p["ty"]
            if i < len(args):
                value = args[i]
                shared = shared_bindings[i] if shared_bindings else None
                if shared is not None and p["mode"] in ("ref", "mutref") \
                        and (shared.ty == pty or pty[0] == "var" or shared.ty is None
                             or (shared.ty == I64 and pty == F64 and is_int(value)
                                 and shared.value is value)):
                    if pty == F64 and is_int(value) and shared.ty == I64:
                        shared = None
                    else:
                        call_env.vars[p["name"]] = shared
                        continue
                call_env.declare(p["name"], coerce(value, pty),
                                 mutable=bool(p["mutable"] or p["mode"] == "mutref"),
                                 ty=pty)
            else:
                value = self.eval(p["default"], call_env)
                call_env.declare(p["name"], coerce(value, pty),
                                 mutable=bool(p["mutable"] or p["mode"] == "mutref"),
                                 ty=pty)
        if self.trace:
            shown = ", ".join(
                devx_str(call_env.vars[p["name"]].value)
                for p in params if p["name"] in call_env.vars)
            sys.stderr.write("  " * self.call_depth
                             + f"call {decl['name']}({shown})\n")
            sys.stderr.flush()
        if self.breakpoints and self._at_breakpoint(decl["name"]):
            self._debug_loop(decl, call_env)
        self.call_depth += 1
        try:
            if decl["body_is_expr"]:
                result = self.eval(decl["body"], call_env)
            else:
                try:
                    result = self.exec_block(decl["body"], call_env)
                except ReturnSignal as r:
                    result = r.value
        finally:
            self.call_depth -= 1
        if self.trace:
            sys.stderr.write("  " * self.call_depth
                             + f"return {decl['name']} = {devx_str(result)}\n")
            sys.stderr.flush()
        return result

    def _at_breakpoint(self, fn_name):
        short = fn_name.split(".")[-1]
        return fn_name in self.breakpoints or short in self.breakpoints

    def _debug_loop(self, decl, env):
        sys.stderr.write(
            f"devx-debug: breakpoint at {decl['name']} "
            f"(commands: c=continue, p <var>=print, q=quit)\n")
        sys.stderr.flush()
        while True:
            line = sys.stdin.readline()
            if line == "":
                return  # EOF: continue running
            parts = line.strip().split()
            if not parts:
                continue
            cmd = parts[0]
            if cmd in ("c", "continue"):
                return
            if cmd in ("q", "quit"):
                raise DebugQuit()
            if cmd == "p" and len(parts) == 2:
                binding = env.find_binding(parts[1])
                if binding is None:
                    sys.stderr.write(f"{parts[1]} = <unknown>\n")
                else:
                    sys.stderr.write(f"{parts[1]} = {devx_str(binding.value)}\n")
                sys.stderr.flush()
                continue
            sys.stderr.write("devx-debug: commands are c, p <var>, q\n")
            sys.stderr.flush()

    def eval_method(self, node, env):
        resolved = node.get("resolved") or {}
        if resolved.get("kind") == "ctor":
            args = [self.eval(a, env) for a in node["args"]]
            return self._construct(resolved["enum"], resolved["variant"], args, node)
        if resolved.get("kind") == "method" and resolved.get("typename"):
            b = self.global_env.find_binding(resolved["fn"])
            if b is not None and isinstance(b.value, FnVal):
                args = [self.eval(a, env) for a in node["args"]]
                return self.call_function(b.value.decl, args, node,
                                          param_tys=node.get("param_tys"))
        if resolved.get("kind") == "fnvalue-field":
            recv = self.eval(node["receiver"], env)
            func = recv.fields[node["name"]]
            cargs = [self.eval(a, env) for a in node["args"]]
            return self._call_value(func, cargs, node, env, node)
        receiver = self.eval(node["receiver"], env)
        args = [self.eval(a, env) for a in node["args"]]
        name = node["name"]
        if isinstance(receiver, TypeVal):
            # Constructor or type-qualified function.
            if receiver.name in ("Option", "Result"):
                return self._construct(receiver.name, name, args, node)
            spec = self.enums.get(receiver.name)
            if spec is not None and name in spec["variants"]:
                return self._construct(receiver.name, name, args, node)
            full = f"{receiver.name}.{name}"
            binding = self.global_env.find_binding(full)
            if binding is not None and isinstance(binding.value, FnVal):
                return self.call_function(binding.value.decl, args, node,
                                          param_tys=node.get("param_tys"))
            raise self._err(f"type {receiver.name!r} has no method {name!r}", node)
        if isinstance(receiver, StructVal):
            full = f"{receiver.type_name}.{name}"
            binding = self.global_env.find_binding(full)
            if binding is None:
                raise self._err(f"{receiver.type_name} has no method {name!r}", node)
            decl = binding.value.decl
            shared = []
            for i, p in enumerate(decl["params"]):
                shared.append(None)
            if decl["params"] and decl["params"][0]["mode"] in ("ref", "mutref") \
                    and node["receiver"]["kind"] == "name":
                shared[0] = env.find_binding(node["receiver"]["name"])
            return self.call_function(decl, [receiver] + args, node,
                                      shared_bindings=shared,
                                      param_tys=node.get("param_tys"))
        return self._builtin_method(receiver, name, args, node)

    def _builtin_method(self, receiver, name, args, node):
        impl = getattr(self, f"_m_{name}", None)
        # Dispatch by receiver kind.
        if isinstance(receiver, list):
            return self._list_method(receiver, name, args, node)
        if isinstance(receiver, str):
            return self._str_method(receiver, name, args, node)
        if isinstance(receiver, EnumVal) and receiver.type_name == "Option":
            return self._option_method(receiver, name, args, node)
        if isinstance(receiver, EnumVal) and receiver.type_name == "Result":
            return self._result_method(receiver, name, args, node)
        raise self._err(f"values of type {typename_of(receiver)} have no method "
                        f"{name!r}", node)

    def _list_method(self, xs, name, args, node):
        if name == "len":
            return len(xs)
        if name == "is_empty":
            return len(xs) == 0
        if name == "push":
            xs.append(args[0])
            return UNIT
        if name == "pop":
            if not xs:
                return EnumVal("Option", "None", [])
            return EnumVal("Option", "Some", [xs.pop()])
        if name == "get":
            i = args[0]
            if is_int(i) and 0 <= i < len(xs):
                return EnumVal("Option", "Some", [xs[i]])
            return EnumVal("Option", "None", [])
        if name == "clone":
            return clone_value(xs)
        if name == "contains":
            return any(devx_equal(x, args[0]) for x in xs)
        if name == "sort":
            kinds = set()
            for x in xs:
                if isinstance(x, bool):
                    kinds.add("bool")
                elif is_number(x):
                    kinds.add("num")
                elif isinstance(x, str):
                    kinds.add("str")
                else:
                    raise self._err("cannot sort this list", node)
            if len(kinds) > 1:
                raise self._err("cannot sort a mixed-type list", node)
            xs.sort()
            return UNIT
        if name == "reverse":
            xs.reverse()
            return UNIT
        raise self._err(f"list has no method {name!r}", node)

    def _str_method(self, s, name, args, node):
        if name == "len":
            return len(s)
        if name == "upper":
            return s.upper()
        if name == "lower":
            return s.lower()
        if name == "trim":
            return s.strip()
        if name == "split":
            sep = args[0]
            if not isinstance(sep, str) or sep == "":
                raise self._err("`split` needs a non-empty string separator", node)
            return s.split(sep)
        if name == "chars":
            return list(s)
        if name == "contains":
            return args[0] in s
        if name == "replace":
            return s.replace(args[0], args[1])
        if name == "startswith":
            return s.startswith(args[0])
        if name == "endswith":
            return s.endswith(args[0])
        if name == "get":
            i = args[0]
            if is_int(i) and 0 <= i < len(s):
                return EnumVal("Option", "Some", [s[i]])
            return EnumVal("Option", "None", [])
        if name == "repeat":
            return self._repeat(s, args[0], node)
        raise self._err(f"str has no method {name!r}", node)

    def _option_method(self, opt, name, args, node):
        some = opt.variant == "Some"
        if name == "is_some":
            return some
        if name == "is_none":
            return not some
        if name == "unwrap_or":
            return opt.args[0] if some else args[0]
        if name == "unwrap":
            if not some:
                raise self._err("called `unwrap` on None", node)
            return opt.args[0]
        if name == "map":
            if not some:
                return EnumVal("Option", "None", [])
            fn = args[0]
            return EnumVal("Option", "Some",
                           [self._call_value(fn, [opt.args[0]], node, None)])
        raise self._err(f"Option has no method {name!r}", node)

    def _result_method(self, res, name, args, node):
        ok = res.variant == "Ok"
        if name == "is_ok":
            return ok
        if name == "is_err":
            return not ok
        if name == "unwrap_or":
            return res.args[0] if ok else args[0]
        if name == "unwrap":
            if not ok:
                raise self._err(f"called `unwrap` on Err({devx_str(res.args[0])})",
                                node)
            return res.args[0]
        raise self._err(f"Result has no method {name!r}", node)

    def eval_match(self, node, env):
        scrutinee = self.eval(node["scrutinee"], env)
        for arm in node["arms"]:
            bindings = self._match_pattern(arm["pattern"], scrutinee, node)
            if bindings is not None:
                arm_env = env.child()
                for bname, bvalue in bindings.items():
                    arm_env.declare(bname, bvalue, mutable=False,
                                    ty=arm["pattern"].get("bound_ty"))
                if arm.get("guard") is not None and not self.eval(arm["guard"], arm_env):
                    continue
                return self.eval(arm["value"], arm_env)
        raise self._err(f"no match arm matched {devx_str(scrutinee)}", node)

    def _match_pattern(self, pat, value, node):
        kind = pat["kind"]
        if kind == "wildcard":
            return {}
        if kind == "binding":
            pat["bound_ty"] = pat.get("ty")
            return {pat["name"]: value}
        if kind == "literal":
            return {} if devx_equal(pat["value"], value) else None
        if kind in ("enum", "ctor"):
            variant = pat["variant"]
            if not isinstance(value, EnumVal) or value.variant != variant:
                return None
            subs = pat.get("patterns") or []
            if len(subs) != len(value.args):
                return None
            out = {}
            for sub, item in zip(subs, value.args):
                got = self._match_pattern(sub, item, node)
                if got is None:
                    return None
                out.update(got)
            return out
        if kind == "tuple":
            subs = pat.get("patterns") or []
            if not isinstance(value, tuple) or len(value) != len(subs):
                return None
            out = {}
            for sub, item in zip(subs, value):
                got = self._match_pattern(sub, item, node)
                if got is None:
                    return None
                out.update(got)
            return out
        if kind == "list":
            subs = pat.get("patterns") or []
            rest = pat.get("rest")
            if not isinstance(value, list):
                return None
            if rest is None and len(value) != len(subs):
                return None
            if rest is not None and len(value) < len(subs):
                return None
            out = {}
            for sub, item in zip(subs, value):
                got = self._match_pattern(sub, item, node)
                if got is None:
                    return None
                out.update(got)
            if rest is not None:
                got = self._match_pattern(rest, list(value[len(subs):]), node)
                if got is None:
                    return None
                out.update(got)
            return out
        return None

    # -- builtins ------------------------------------------------------------
    def _install_builtins(self):
        def err(msg):
            def _raise(interp, args, node):
                raise interp._err(msg, node)
            return _raise

        def reg(name, fn):
            # A user function shadows a builtin of the same name (the
            # checker resolves user fns first); only install the builtin
            # when the name is still free.
            existing = self.global_env.find_binding(name)
            if existing is not None and isinstance(existing.value, FnVal):
                return
            self.global_env.declare(name, BuiltinVal(name, fn), mutable=False)

        def b_print(interp, args, node):
            sys.stdout.write(" ".join(devx_str(a) for a in args) + "\n")
            sys.stdout.flush()
            return UNIT

        def b_len(interp, args, node):
            v = args[0]
            if isinstance(v, (list, str, dict)):
                return len(v)
            raise interp._err("len() does not accept this value", node)

        def b_str(interp, args, node):
            return devx_str(args[0])

        def b_int(interp, args, node):
            v = args[0]
            if isinstance(v, bool):
                raise interp._err("int() cannot convert a bool", node)
            if is_int(v):
                return v
            if isinstance(v, float):
                return int(v)
            if isinstance(v, str):
                try:
                    return int(v.strip())
                except ValueError:
                    raise interp._err(f"cannot parse int from {v!r}", node)
            raise interp._err("int() cannot convert this value", node)

        def b_float(interp, args, node):
            v = args[0]
            if isinstance(v, bool):
                raise interp._err("float() cannot convert a bool", node)
            if is_number(v):
                return float(v)
            if isinstance(v, str):
                try:
                    return float(v.strip())
                except ValueError:
                    raise interp._err(f"cannot parse float from {v!r}", node)
            raise interp._err("float() cannot convert this value", node)

        def numeric1(name, fn, domain=None):
            def impl(interp, args, node):
                v = args[0]
                if not is_number(v):
                    raise interp._err(f"{name}() expects a number", node)
                try:
                    return fn(float(v))
                except (ValueError, OverflowError) as exc:
                    raise interp._err(f"{name}() failed: {exc}", node)
            return impl

        def b_abs(interp, args, node):
            v = args[0]
            if not is_number(v):
                raise interp._err("abs() expects a number", node)
            return abs(v)

        def make_minmax(is_min):
            def impl(interp, args, node):
                name = "min" if is_min else "max"
                vals = args[0] if len(args) == 1 and isinstance(args[0], list) else args
                if not vals:
                    raise interp._err(f"{name}() of an empty collection", node)
                if not all(is_number(v) for v in vals):
                    raise interp._err(f"{name}() expects numbers", node)
                result = min(vals) if is_min else max(vals)
                if any(isinstance(v, float) for v in vals):
                    return float(result)
                return result
            return impl

        def b_pow(interp, args, node):
            return interp._pow(args[0], args[1], node)

        def b_input(interp, args, node):
            if args:
                sys.stdout.write(args[0])
                sys.stdout.flush()
            line = sys.stdin.readline()
            if line == "":
                raise interp._err("input() reached end of input", node)
            return line.rstrip("\n").rstrip("\r")

        def b_exit(interp, args, node):
            code = args[0] if args else 0
            raise SystemExit(code)

        def file_fail(action, path, exc, node):
            raise DevxError(f"{action} failed for {path!r}: {exc.strerror or exc}",
                            node.get("line") if isinstance(node, dict) else None,
                            node.get("col") if isinstance(node, dict) else None,
                            node.get("file") if isinstance(node, dict) else None)

        def b_read_text(interp, args, node):
            try:
                with open(args[0], "r", encoding="utf-8") as fh:
                    return fh.read()
            except OSError as exc:
                file_fail("read_text", args[0], exc, node)

        def b_write_text(interp, args, node):
            try:
                with open(args[0], "w", encoding="utf-8") as fh:
                    fh.write(args[1])
            except OSError as exc:
                file_fail("write_text", args[0], exc, node)
            return UNIT

        def b_read_lines(interp, args, node):
            return b_read_text(interp, args, node).splitlines()

        def b_exists(interp, args, node):
            return os.path.exists(args[0])

        def b_list_dir(interp, args, node):
            try:
                return sorted(os.listdir(args[0]))
            except OSError as exc:
                file_fail("list_dir", args[0], exc, node)

        def b_env(interp, args, node):
            if args[0] in os.environ:
                return os.environ[args[0]]
            if len(args) == 2:
                return args[1]
            raise interp._err(f"environment variable {args[0]!r} is not set", node)

        def b_args(interp, args, node):
            return list(interp.program_args)

        def b_cwd(interp, args, node):
            return os.getcwd()

        def b_json_parse(interp, args, node):
            try:
                return json.loads(args[0])
            except json.JSONDecodeError as exc:
                raise interp._err(f"invalid JSON: {exc.msg}", node)

        def b_json_stringify(interp, args, node):
            return json.dumps(interp._to_jsonable(args[0], node), ensure_ascii=False)

        def b_str_join(interp, args, node):
            return "".join(args[0])

        reg("print", b_print)
        reg("len", b_len)
        reg("str", b_str)
        reg("int", b_int)
        reg("float", b_float)
        reg("abs", b_abs)
        reg("min", make_minmax(True))
        reg("max", make_minmax(False))
        reg("pow", b_pow)
        reg("sqrt", numeric1("sqrt", lambda x: math.sqrt(x) if x >= 0 else (_ for _ in ()).throw(ValueError("sqrt of a negative number"))))
        reg("exp", numeric1("exp", math.exp))
        reg("log", numeric1("log", lambda x: math.log(x) if x > 0 else (_ for _ in ()).throw(ValueError("log of a non-positive number"))))
        reg("sin", numeric1("sin", math.sin))
        reg("cos", numeric1("cos", math.cos))
        reg("tan", numeric1("tan", math.tan))
        reg("floor", numeric1("floor", lambda x: float(math.floor(x))))
        reg("ceil", numeric1("ceil", lambda x: float(math.ceil(x))))
        reg("round", numeric1("round", lambda x: float(round(x))))
        reg("input", b_input)
        reg("exit", b_exit)
        reg("read_text", b_read_text)
        reg("write_text", b_write_text)
        reg("read_lines", b_read_lines)
        reg("exists", b_exists)
        reg("list_dir", b_list_dir)
        reg("env", b_env)
        reg("args", b_args)
        reg("cwd", b_cwd)
        reg("str_join", b_str_join)
        def b_assert(interp, args, node):
            if not args[0]:
                msg = "assertion failed"
                if len(args) == 2:
                    msg += f": {args[1]}"
                raise interp._err(msg, node)
            return UNIT

        def b_assert_eq(interp, args, node):
            if not devx_equal(args[0], args[1]):
                raise interp._err(
                    f"assertion failed: {devx_str(args[0])} != {devx_str(args[1])}",
                    node)
            return UNIT

        def b_assert_ne(interp, args, node):
            if devx_equal(args[0], args[1]):
                raise interp._err(
                    f"assertion failed: {devx_str(args[0])} == {devx_str(args[1])}",
                    node)
            return UNIT

        reg("assert", b_assert)
        reg("assert_eq", b_assert_eq)
        reg("assert_ne", b_assert_ne)
        reg("json_parse", b_json_parse)
        reg("json_stringify", b_json_stringify)

    def _to_jsonable(self, v, node):
        if v is UNIT or v is None:
            return None
        if isinstance(v, (bool, int, float, str)):
            return v
        if isinstance(v, list):
            return [self._to_jsonable(x, node) for x in v]
        if isinstance(v, dict):
            return {k: self._to_jsonable(val, node) for k, val in v.items()}
        if isinstance(v, StructVal):
            return {k: self._to_jsonable(val, node) for k, val in v.fields.items()}
        if isinstance(v, EnumVal):
            if v.type_name in ("Option", "Result"):
                if not v.args:
                    return None
                return self._to_jsonable(v.args[0], node)
            if not v.args:
                return v.variant
            if len(v.args) == 1:
                return self._to_jsonable(v.args[0], node)
            return [self._to_jsonable(a, node) for a in v.args]
        raise self._err("cannot convert this value to JSON", node)


class RangeMarker:
    __slots__ = ("start", "stop", "inclusive")

    def __init__(self, start, stop, inclusive):
        self.start = start
        self.stop = stop
        self.inclusive = inclusive

    def to_indices(self):
        if self.start <= self.stop:
            end = self.stop + 1 if self.inclusive else self.stop
            return list(range(self.start, end))
        end = self.stop - 1 if self.inclusive else self.stop
        return list(range(self.start, end, -1))
