"""TITAN interpreter (development backend).

Values are Python natives plus RecordVal/EnumVal. Functions are
looked up by full dotted name in the global environment; calls
dispatch from checker `resolved` stamps. `defer` registers
(expression, env) on the current frame and runs LIFO when the
function exits by any path (return or fall-through).
"""

import math
import sys

from diag import TitanError

MAX_ALLOC = 10_000_000


class Unit:
    _inst = None

    def __new__(cls):
        if cls._inst is None:
            cls._inst = super().__new__(cls)
        return cls._inst


UNIT = Unit()


class RecordVal:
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


class RangeMarker:
    __slots__ = ("start", "end", "inclusive")

    def __init__(self, start, end, inclusive):
        self.start = start
        self.end = end
        self.inclusive = inclusive


class ReturnSignal(Exception):
    def __init__(self, value):
        self.value = value


class BreakSignal(Exception):
    pass


class ContinueSignal(Exception):
    pass


class ExitSignal(Exception):
    def __init__(self, code):
        self.code = code


class Binding:
    __slots__ = ("value", "mutable")

    def __init__(self, value, mutable=False):
        self.value = value
        self.mutable = mutable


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

    def declare(self, name, value, mutable=False):
        binding = Binding(value, mutable)
        self.vars[name] = binding
        return binding


def is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def is_number(v):
    return (isinstance(v, (int, float)) and not isinstance(v, bool))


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
    if isinstance(v, RecordVal):
        return v.type_name
    if isinstance(v, EnumVal):
        return v.type_name
    return type(v).__name__


def titan_str(v):
    if v is UNIT:
        return "()"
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
        return "[" + ", ".join(titan_str(x) for x in v) + "]"
    if isinstance(v, tuple):
        inner = ", ".join(titan_str(x) for x in v)
        return f"({inner}{',' if len(v) == 1 else ''})"
    if isinstance(v, RecordVal):
        inner = ", ".join(f"{k}: {titan_str(val)}"
                          for k, val in v.fields.items())
        return f"{v.type_name.rsplit('.', 1)[-1]} {{ {inner} }}"
    if isinstance(v, EnumVal):
        label = v.variant if v.type_name in ("Option", "Result") \
            else f"{v.type_name.rsplit('.', 1)[-1]}.{v.variant}"
        if v.args:
            return f"{label}({', '.join(titan_str(a) for a in v.args)})"
        return label
    if isinstance(v, TypeVal):
        return f"<type {v.name}>"
    if isinstance(v, CtorVal):
        return f"<ctor {v.enum_name}.{v.variant}>"
    return str(v)


def titan_equal(a, b):
    if is_number(a) and is_number(b):
        return a == b
    if type(a) is not type(b):
        return False
    if isinstance(a, list):
        return len(a) == len(b) and all(titan_equal(x, y)
                                        for x, y in zip(a, b))
    if isinstance(a, tuple):
        return len(a) == len(b) and all(titan_equal(x, y)
                                        for x, y in zip(a, b))
    if isinstance(a, RecordVal):
        return (a.type_name == b.type_name
                and a.fields.keys() == b.fields.keys()
                and all(titan_equal(a.fields[k], b.fields[k])
                        for k in a.fields))
    if isinstance(a, EnumVal):
        return (a.type_name == b.type_name and a.variant == b.variant
                and len(a.args) == len(b.args)
                and all(titan_equal(x, y) for x, y in zip(a.args, b.args)))
    return a == b


def clone_value(v):
    if isinstance(v, list):
        return [clone_value(x) for x in v]
    if isinstance(v, tuple):
        return tuple(clone_value(x) for x in v)
    if isinstance(v, RecordVal):
        return RecordVal(v.type_name,
                         {k: clone_value(x) for k, x in v.fields.items()})
    if isinstance(v, EnumVal):
        return EnumVal(v.type_name, v.variant,
                       [clone_value(x) for x in v.args])
    return v


def coerce(v, ty):
    # Numeric widening i64 -> f64 at typed boundaries (checker-stamped).
    if ty == ("f64",) and is_int(v):
        return float(v)
    if ty and ty[0] == "tuple" and isinstance(v, tuple) \
            and len(v) == len(ty[1]):
        return tuple(coerce(x, et) for x, et in zip(v, ty[1]))
    return v


class Interpreter:
    def __init__(self, info, prog_args=()):
        self.info = info
        self.records = info["records"]
        self.enums = info["enums"]
        self.fns = info["fns"]
        self.entry = info.get("entry")
        self.prog_args = list(prog_args)
        self.global_env = Env()
        for name, (_ty, value) in info["consts"].items():
            self.global_env.declare(name, value, mutable=False)
        for name, decl in self.fns.items():
            self.global_env.declare(name, FnVal(decl), mutable=False)
        self._frames = []  # stack of defer lists

    def run_main(self):
        binding = self.global_env.find_binding(self.entry or "main")
        if binding is None:
            raise TitanError("no `main` function found "
                             "(a program needs `fun main()`)")
        return self.call_function(binding.value.decl, [], None)

    def _err(self, message, node):
        if isinstance(node, dict):
            return TitanError(message, node.get("line"), node.get("col"),
                              node.get("file"))
        return TitanError(message)

    # -- statements ---------------------------------------------------------
    def exec_block(self, node, env):
        child = env.child()
        result = UNIT
        body = node["body"]
        for i, stmt in enumerate(body):
            value = self.exec_stmt(stmt, child)
            result = value if (i == len(body) - 1
                               and stmt["kind"] in ("exprstmt", "if")) \
                else UNIT
        return result

    def exec_stmt(self, node, env):
        kind = node["kind"]
        if kind == "let":
            value = self.eval(node["init"], env)
            ty = node.get("declared_ty")
            names = node.get("names")
            if names:
                if ty is not None and ty[0] == "tuple":
                    value = coerce(value, ty)
                for j, nm in enumerate(names):
                    ety = ty[1][j] if ty is not None and ty[0] == "tuple" \
                        else None
                    env.declare(nm, coerce(value[j], ety) if ety else value[j],
                                mutable=node["mutable"])
            else:
                env.declare(node["name"], coerce(value, ty),
                            mutable=node["mutable"])
            return UNIT
        if kind == "exprstmt":
            return self.eval(node["value"], env)
        if kind == "return":
            value = UNIT if node["value"] is None \
                else self.eval(node["value"], env)
            raise ReturnSignal(value)
        if kind == "break":
            raise BreakSignal()
        if kind == "continue":
            raise ContinueSignal()
        if kind == "defer":
            if self._frames:
                self._frames[-1].append((node["value"], env))
            return UNIT
        if kind == "if":
            return self.eval_if(node, env)
        if kind == "while":
            while self.eval(node["cond"], env):
                try:
                    self.exec_block(node["body"], env)
                except BreakSignal:
                    break
                except ContinueSignal:
                    continue
            return UNIT
        if kind == "for":
            iterable = self.eval(node["iter"], env)
            if isinstance(iterable, RangeMarker):
                lo = 0 if iterable.start is None else iterable.start
                hi = iterable.end
                stop = hi + 1 if iterable.inclusive else hi
                items = range(lo, stop)
            elif isinstance(iterable, str):
                items = list(iterable)
            else:
                items = iterable
            for item in items:
                child = env.child()
                child.declare(node["var"], item)
                try:
                    self.exec_block(node["body"], child)
                except BreakSignal:
                    break
                except ContinueSignal:
                    continue
            return UNIT
        if kind == "block":
            return self.exec_block(node, env)
        raise self._err(f"internal: unknown statement {kind!r}", node)

    # -- function calls -------------------------------------------------------
    def call_function(self, decl, args, node, shared_bindings=None,
                      param_tys=None):
        frame_defers = []
        self._frames.append(frame_defers)
        env = Env(self.global_env)
        params = decl["params"]
        try:
            for i, p in enumerate(params):
                if p["mode"] in ("ref", "mutref") \
                        and shared_bindings is not None \
                        and i < len(shared_bindings) \
                        and shared_bindings[i] is not None:
                    env.vars[p["name"]] = shared_bindings[i]
                    continue
                if i < len(args):
                    value = args[i]
                elif p["default"] is not None:
                    value = self.eval(p["default"], self.global_env)
                else:
                    value = UNIT
                pty = param_tys[i] if param_tys and i < len(param_tys) \
                    else p.get("ty")
                if pty is not None:
                    value = coerce(value, pty)
                env.declare(p["name"], value,
                            mutable=(p["mode"] == "mutref"))
            try:
                if decl["body_is_expr"]:
                    return self.eval(decl["body"], env)
                return self.exec_block(decl["body"], env)
            except ReturnSignal as ret:
                return ret.value
        finally:
            self._frames.pop()
            for expr, denv in reversed(frame_defers):
                try:
                    self.eval(expr, denv)
                except (ReturnSignal, BreakSignal, ContinueSignal):
                    # a deferred expression cannot redirect control flow;
                    # ignore stray signals (checker restricts shapes)
                    pass

    # -- expressions ----------------------------------------------------------
    def eval(self, node, env):
        kind = node["kind"]
        handler = getattr(self, f"eval_{kind}", None)
        if handler is None:
            raise self._err(f"internal: no evaluator for {kind!r}", node)
        return handler(node, env)

    def eval_int(self, node, env):
        return node["value"]

    def eval_float(self, node, env):
        return node["value"]

    def eval_bool(self, node, env):
        return node["value"]

    def eval_unit(self, node, env):
        return UNIT

    def eval_str(self, node, env):
        out = []
        for kind, part in node["parts"]:
            if kind == "lit":
                out.append(part)
            else:
                out.append(titan_str(self.eval(part, env)))
        return "".join(out)

    def eval_name(self, node, env):
        name = node["name"]
        resolved = node.get("resolved") or {}
        if resolved.get("kind") in ("const", "fn"):
            b = self.global_env.find_binding(resolved["name"])
            if b is not None:
                return b.value
        if resolved.get("kind") == "ctor":
            return EnumVal(resolved["enum"], resolved["variant"], [])
        if resolved.get("kind") == "typename":
            return TypeVal(resolved["name"])
        binding = env.find_binding(name)
        if binding is not None:
            return binding.value
        if name == "None":
            return EnumVal("Option", "None", [])
        if name in self.records or name in self.enums \
                or name in ("Option", "Result"):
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

    def eval_unary(self, node, env):
        v = self.eval(node["operand"], env)
        if node["op"] == "-":
            return -v
        return not v

    def eval_binary(self, node, env):
        op = node["op"]
        if op == "&&":
            left = self.eval(node["left"], env)
            return bool(left) and bool(self.eval(node["right"], env))
        if op == "||":
            left = self.eval(node["left"], env)
            return bool(left) or bool(self.eval(node["right"], env))
        left = self.eval(node["left"], env)
        right = self.eval(node["right"], env)
        if op == "+":
            if isinstance(left, str) and isinstance(right, str):
                return left + right
            return left + right
        if op == "-":
            return left - right
        if op == "*":
            return left * right
        if op == "/":
            if right == 0:
                raise self._err("division by zero", node)
            if is_int(left) and is_int(right):
                # truncating integer division (C semantics)
                q = abs(left) // abs(right)
                return q if (left < 0) == (right < 0) else -q
            return left / right
        if op == "%":
            if right == 0:
                raise self._err("division by zero", node)
            if is_int(left) and is_int(right):
                r = abs(left) % abs(right)
                return r if left >= 0 else -r
            return math.fmod(left, right)
        if op == "==":
            return titan_equal(left, right)
        if op == "!=":
            return not titan_equal(left, right)
        if op == "<":
            return left < right
        if op == "<=":
            return left <= right
        if op == ">":
            return left > right
        if op == ">=":
            return left >= right
        raise self._err(f"unknown operator {op!r}", node)

    def eval_range(self, node, env):
        start = None if node.get("start") is None \
            else self.eval(node["start"], env)
        end = None if node.get("end") is None \
            else self.eval(node["end"], env)
        return RangeMarker(start, end, node["inclusive"])

    def eval_if(self, node, env):
        if self.eval(node["cond"], env):
            return self.exec_block(node["then"], env)
        other = node["otherwise"]
        if other is not None:
            if other["kind"] == "if":
                return self.eval_if(other, env)
            return self.exec_block(other, env)
        return UNIT

    def eval_block(self, node, env):
        return self.exec_block(node, env)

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
        if isinstance(receiver, RecordVal):
            if name in receiver.fields:
                return receiver.fields[name]
            raise self._err(f"{receiver.type_name} has no field {name!r}",
                            node)
        if isinstance(receiver, tuple):
            return receiver[int(name)]
        raise self._err(f"cannot access field {name!r} on a "
                        f"{typename_of(receiver)}", node)

    def eval_index(self, node, env):
        container = self.eval(node["container"], env)
        index = self.eval(node["index"], env)
        if isinstance(index, RangeMarker):
            return self._slice(container, index, node)
        if isinstance(container, (list, str)):
            self._check_index(index, len(container), node)
            return container[index]
        raise self._err(f"cannot index a {typename_of(container)}", node)

    def _check_index(self, index, size, node):
        if not is_int(index):
            raise self._err("indices must be integers", node)
        if index < 0 or index >= size:
            raise self._err(f"index {index} out of bounds (length {size})",
                            node)

    def _slice(self, container, rng, node):
        n = len(container)
        lo = 0 if rng.start is None else rng.start
        hi = n if rng.end is None else rng.end
        if rng.inclusive and rng.end is not None:
            hi = hi + 1
        lo = max(0, min(lo, n))
        hi = max(lo, min(hi, n))
        if isinstance(container, str):
            return container[lo:hi]
        return list(container[lo:hi])

    def eval_assign(self, node, env):
        op = node["op"]
        target = node["target"]
        if op == "=":
            value = self.eval(node["value"], env)
            vty = target.get("ty") or node["value"].get("ty")
            self._assign(target, coerce(value, vty), env, node)
            return value
        current = self.eval(target, env)
        rhs = self.eval(node["value"], env)
        if op == "+=":
            value = current + rhs
        elif op == "-=":
            value = current - rhs
        elif op == "*=":
            value = current * rhs
        elif op == "/=":
            if rhs == 0:
                raise self._err("division by zero", node)
            if is_int(current) and is_int(rhs):
                q = abs(current) // abs(rhs)
                value = q if (current < 0) == (rhs < 0) else -q
            else:
                value = current / rhs
        elif op == "%=":
            if rhs == 0:
                raise self._err("division by zero", node)
            if is_int(current) and is_int(rhs):
                r = abs(current) % abs(rhs)
                value = r if current >= 0 else -r
            else:
                value = math.fmod(current, rhs)
        else:
            raise self._err(f"unknown assignment {op!r}", node)
        self._assign(target, value, env, node)
        return value

    def _assign(self, target, value, env, node):
        kind = target["kind"]
        if kind == "name":
            binding = env.find_binding(target["name"])
            if binding is None:
                raise self._err(f"cannot assign to {target['name']!r}", node)
            binding.value = value
            return
        if kind == "field":
            receiver = self.eval(target["receiver"], env)
            if isinstance(receiver, RecordVal):
                if target["name"] not in receiver.fields:
                    raise self._err(f"{receiver.type_name} has no field "
                                    f"{target['name']!r}", node)
                receiver.fields[target["name"]] = value
                return
            raise self._err("field assignment needs a record value", node)
        if kind == "index":
            container = self.eval(target["container"], env)
            idx = self.eval(target["index"], env)
            if isinstance(container, list):
                self._check_index(idx, len(container), node)
                container[idx] = value
                return
            raise self._err("index assignment needs a list", node)
        raise self._err("invalid assignment target", target)

    def eval_record_lit(self, node, env):
        tname = node["type_name"]
        spec = self.records[tname]
        provided = dict(node["fields"])
        fields = {}
        for f in spec["fields"]:
            if f["name"] in provided:
                value = self.eval(provided[f["name"]], env)
            elif f["default"] is not None:
                value = self.eval(f["default"], self.global_env)
            else:
                value = UNIT
            fields[f["name"]] = coerce(value, f["ty"]) \
                if f["ty"] is not None else value
        return RecordVal(tname, fields)

    def _construct(self, enum_name, variant, args, node):
        return EnumVal(enum_name, variant, list(args))

    def eval_ctor_shorthand(self, node, env):
        resolved = node.get("resolved") or {}
        args = [self.eval(a, env) for a in node["args"]]
        return self._construct(resolved["enum"], resolved["variant"], args,
                               node)

    def _shared_bindings(self, decl, args, node, env):
        shared = []
        for i, p in enumerate(decl["params"]):
            shared.append(None)
            if p["mode"] in ("ref", "mutref") and i < len(args):
                arg_node = node["args"][i] if node is not None \
                    and node.get("kind") == "call" else None
                if arg_node is not None and arg_node["kind"] == "name":
                    binding = env.find_binding(arg_node["name"])
                    if binding is not None:
                        shared[i] = binding
        return shared

    def eval_call(self, node, env):
        resolved = node.get("resolved") or {}
        if resolved.get("kind") == "ctor":
            args = [self.eval(a, env) for a in node["args"]]
            return self._construct(resolved["enum"], resolved["variant"],
                                   args, node)
        if resolved.get("kind") == "builtin":
            args = [self.eval(a, env) for a in node["args"]]
            return self._run_builtin(resolved["name"], args, node)
        if resolved.get("kind") == "fn":
            b = self.global_env.find_binding(resolved["name"])
            if b is not None and isinstance(b.value, FnVal):
                args = [self.eval(a, env) for a in node["args"]]
                shared = self._shared_bindings(b.value.decl, args, node, env)
                return self.call_function(b.value.decl, args, node,
                                          shared_bindings=shared,
                                          param_tys=node.get("param_tys"))
        func = self.eval(node["func"], env)
        args = [self.eval(a, env) for a in node["args"]]
        if isinstance(func, FnVal):
            shared = self._shared_bindings(func.decl, args, node, env)
            return self.call_function(func.decl, args, node,
                                      shared_bindings=shared,
                                      param_tys=node.get("param_tys"))
        if isinstance(func, CtorVal):
            return self._construct(func.enum_name, func.variant, args, node)
        if isinstance(func, TypeVal):
            raise self._err(f"type {func.name!r} is not callable", node)
        raise self._err(f"value of type {typename_of(func)} is not callable",
                        node)

    def _run_builtin(self, name, args, node):
        if name == "print":
            sys.stdout.write(titan_str(args[0]) + "\n")
            return UNIT
        if name == "len":
            return len(args[0])
        if name == "args":
            return list(self.prog_args)
        if name == "exit":
            raise ExitSignal(int(args[0]))
        raise self._err(f"unknown builtin {name!r}", node)

    def eval_method(self, node, env):
        resolved = node.get("resolved") or {}
        if resolved.get("kind") == "ctor":
            args = [self.eval(a, env) for a in node["args"]]
            return self._construct(resolved["enum"], resolved["variant"],
                                   args, node)
        if resolved.get("kind") == "method" and resolved.get("typename"):
            b = self.global_env.find_binding(resolved["fn"])
            args = [self.eval(a, env) for a in node["args"]]
            if b is not None and isinstance(b.value, FnVal):
                return self.call_function(b.value.decl, args, node,
                                          param_tys=node.get("param_tys"))
        receiver = self.eval(node["receiver"], env)
        args = [self.eval(a, env) for a in node["args"]]
        name = node["name"]
        if isinstance(receiver, TypeVal):
            if receiver.name in ("Option", "Result"):
                return self._construct(receiver.name, name, args, node)
            spec = self.enums.get(receiver.name)
            if spec is not None and name in spec["variants"]:
                return self._construct(receiver.name, name, args, node)
            full = f"{receiver.name}.{name}"
            b = self.global_env.find_binding(full)
            if b is not None and isinstance(b.value, FnVal):
                return self.call_function(b.value.decl, args, node,
                                          param_tys=node.get("param_tys"))
            raise self._err(f"type {receiver.name!r} has no method "
                            f"{name!r}", node)
        if isinstance(receiver, RecordVal):
            if name == "clone":
                return clone_value(receiver)
            full = f"{receiver.type_name}.{name}"
            b = self.global_env.find_binding(full)
            if b is None:
                raise self._err(f"{receiver.type_name} has no method "
                                f"{name!r}", node)
            decl = b.value.decl
            shared = [None] * len(decl["params"])
            if decl["params"] \
                    and decl["params"][0]["mode"] in ("ref", "mutref") \
                    and node["receiver"]["kind"] == "name":
                shared[0] = env.find_binding(node["receiver"]["name"])
            return self.call_function(decl, [receiver] + args, node,
                                      shared_bindings=shared,
                                      param_tys=node.get("param_tys"))
        return self._builtin_method(receiver, name, args, node)

    def _builtin_method(self, receiver, name, args, node):
        if isinstance(receiver, list):
            if name == "len":
                return len(receiver)
            if name == "is_empty":
                return len(receiver) == 0
            if name == "push":
                receiver.append(args[0])
                return UNIT
            if name == "pop":
                if not receiver:
                    return EnumVal("Option", "None", [])
                return EnumVal("Option", "Some", [receiver.pop()])
            if name == "get":
                i = args[0]
                if is_int(i) and 0 <= i < len(receiver):
                    return EnumVal("Option", "Some", [receiver[i]])
                return EnumVal("Option", "None", [])
            if name == "clone":
                return clone_value(receiver)
        if isinstance(receiver, str):
            if name == "len":
                return len(receiver)
            if name == "is_empty":
                return len(receiver) == 0
            if name == "clone":
                return receiver
            if name == "upper":
                return receiver.upper()
            if name == "lower":
                return receiver.lower()
            if name == "trim":
                return receiver.strip()
            if name == "chars":
                return list(receiver)
        if isinstance(receiver, EnumVal) and receiver.type_name == "Option":
            if name == "unwrap_or":
                return receiver.args[0] if receiver.variant == "Some" \
                    else args[0]
            if name == "is_some":
                return receiver.variant == "Some"
            if name == "is_none":
                return receiver.variant == "None"
        if isinstance(receiver, EnumVal) and receiver.type_name == "Result":
            if name == "unwrap_or":
                return receiver.args[0] if receiver.variant == "Ok" \
                    else args[0]
            if name == "is_ok":
                return receiver.variant == "Ok"
            if name == "is_err":
                return receiver.variant == "Err"
        if isinstance(receiver, RecordVal) and name == "clone":
            return clone_value(receiver)
        if isinstance(receiver, EnumVal) and name == "clone":
            return clone_value(receiver)
        if isinstance(receiver, tuple) and name == "clone":
            return clone_value(receiver)
        raise self._err(f"values of type {typename_of(receiver)} have no "
                        f"method {name!r}", node)

    # -- match ------------------------------------------------------------------
    def eval_match(self, node, env):
        scrut = self.eval(node["scrut"], env)
        scrut_ty = node.get("scrut_ty")
        for arm in node["arms"]:
            pat_env = env.child()
            if self._match_pattern(arm["pattern"], scrut, scrut_ty, pat_env,
                                   node):
                if arm.get("guard") is not None \
                        and not self.eval(arm["guard"], pat_env):
                    continue
                body = arm["body"]
                if body["kind"] == "block":
                    return self.exec_block(body, pat_env)
                return self.eval(body, pat_env)
        raise self._err("non-exhaustive match at runtime "
                        "(checker should have caught this)", node)

    def _match_pattern(self, pat, value, ty, env, node):
        kind = pat["kind"]
        if kind == "wildcard":
            return True
        if kind == "binding":
            env.declare(pat["name"], value)
            return True
        if kind in ("int", "float", "str", "bool"):
            return titan_equal(value, pat["value"])
        if kind == "tuple":
            if not isinstance(value, tuple) or len(value) != len(pat["patterns"]):
                return False
            elem_tys = ty[1] if ty is not None and ty[0] == "tuple" else None
            for i, p in enumerate(pat["patterns"]):
                et = elem_tys[i] if elem_tys else None
                if not self._match_pattern(p, value[i], et, env, node):
                    return False
            return True
        if kind == "list":
            if not isinstance(value, list):
                return False
            pats = pat["patterns"]
            rest = pat.get("rest")
            if rest is None and len(value) != len(pats):
                return False
            if rest is not None and len(value) < len(pats):
                return False
            elem = ty[1] if ty is not None and ty[0] == "list" else None
            for i, p in enumerate(pats):
                if not self._match_pattern(p, value[i], elem, env, node):
                    return False
            if rest is not None:
                env.declare(rest, list(value[len(pats):]))
            return True
        if kind == "record":
            if not isinstance(value, RecordVal):
                return False
            if pat.get("type") and value.type_name != pat["type"] \
                    and value.type_name.rsplit(".", 1)[-1] != pat["type"]:
                return False
            spec = self.records.get(value.type_name)
            field_tys = {f["name"]: f["ty"] for f in spec["fields"]} \
                if spec else {}
            for fname, fpat in pat["fields"]:
                if fname not in value.fields:
                    return False
                if not self._match_pattern(fpat, value.fields[fname],
                                           field_tys.get(fname), env, node):
                    return False
            return True
        if kind in ("ctor", "enum"):
            if not isinstance(value, EnumVal):
                return False
            variant = pat["variant"]
            if value.variant != variant:
                return False
            subs = pat.get("patterns") or []
            payload_tys = None
            if ty is not None:
                if ty[0] == "option":
                    payload_tys = [ty[1]] if variant == "Some" else []
                elif ty[0] == "result":
                    payload_tys = [ty[1]] if variant == "Ok" else \
                        ([ty[2]] if variant == "Err" else [])
                elif ty[0] == "named" and ty[1] in self.enums:
                    payload_tys = self.enums[ty[1]]["variants"].get(variant, [])
            for i, p in enumerate(subs):
                pt = payload_tys[i] if payload_tys and i < len(payload_tys) \
                    else None
                if not self._match_pattern(p, value.args[i], pt, env, node):
                    return False
            return True
        return False
