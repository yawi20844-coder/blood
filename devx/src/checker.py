"""Static checker for DEVX.

Enforces, at compile time:
  * name resolution and type checking (with numeric widening i64->f64
    and local type inference for `let`)
  * immutability: assignment/mutation requires `let mut` bindings,
    `mut` parameters, or `mut ref` parameters
  * ownership: non-Copy values (str, lists, structs, enums, Option,
    Result) move at binding/assignment/call boundaries; use after
    move is an error. `ref` parameters borrow. `.clone()` copies.
  * exhaustive `match` over enums/Option/Result/bool (other types
    require a wildcard/binding arm)
  * generic function instantiation (monomorphization): type
    arguments are inferred from arguments (and the expected result
    type), then the body is checked once per instantiation.

The checker annotates AST nodes with `ty` (result type) and `resolved`
(call targets) for the backends.  It also collects warnings
(unreachable match arms).
"""

import copy

from diag import DevxError, Diagnostics
from typesys import (
    BOOL, F64, I64, STR, VOID, contains_var, is_copy, named, option_of,
    promote, result_of, substitute, type_str, unify,
)

UNKNOWN = ("unknown",)

BUILTIN_FNS = {
    "print", "len", "str", "int", "float", "abs", "min", "max", "pow",
    "sqrt", "exp", "log", "sin", "cos", "tan", "floor", "ceil", "round",
    "input", "exit", "args", "env", "cwd", "read_text", "read_lines",
    "write_text", "exists", "list_dir", "json_parse", "json_stringify",
    "assert", "assert_eq", "assert_ne", "str_join",
}

LIST_METHODS = {
    "len": (0, I64), "push": (1, VOID), "pop": (0, None),
    "get": (1, None), "is_empty": (0, BOOL), "clone": (0, None),
    "contains": (1, BOOL), "sort": (0, VOID), "reverse": (0, VOID),
}
STR_METHODS = {
    "len": (0, I64), "upper": (0, STR), "lower": (0, STR),
    "trim": (0, STR), "split": (1, ("list", STR)), "chars": (0, ("list", STR)),
    "contains": (1, BOOL), "replace": (2, STR), "startswith": (1, BOOL),
    "endswith": (1, BOOL), "get": (1, None), "repeat": (1, STR),
}
OPTION_METHODS = {"is_some": (0, BOOL), "is_none": (0, BOOL)}
MUTATING_METHODS = {"push", "pop", "sort", "reverse", "insert"}


class VarInfo:
    __slots__ = ("ty", "mutable", "moved", "is_ref_param", "is_const")

    def __init__(self, ty, mutable=False, moved=False, is_ref_param=False,
                 is_const=False):
        self.ty = ty
        self.mutable = mutable
        self.moved = moved
        self.is_ref_param = is_ref_param
        self.is_const = is_const


class Scope:
    def __init__(self, parent=None):
        self.parent = parent
        self.vars = {}

    def find(self, name):
        scope = self
        while scope is not None:
            if name in scope.vars:
                return scope.vars[name]
            scope = scope.parent
        return None

    def child(self):
        return Scope(self)


def err(message, node):
    line = node.get("line") if isinstance(node, dict) else None
    col = node.get("col") if isinstance(node, dict) else None
    filename = node.get("file") if isinstance(node, dict) else None
    return DevxError(message, line, col, filename)


class Checker:
    def __init__(self, programs):
        """programs: list of parsed program dicts (one per file)."""
        self.programs = programs
        self.structs = {}   # name -> {"fields": [...], "node": decl}
        self.enums = {}     # name -> {"variants": {v: [tys]}, "order": [...]}
        self.fns = {}       # full name -> decl
        self.consts = {}    # name -> (ty, value)
        self.diag = Diagnostics()
        self.fn_returns = {}  # non-generic inferred/annotated returns
        self.instances = {}   # (name, type_args tuple) -> record
        self.modules = {}     # module name (or None for root) -> index
        self.entry_name = None  # full name of the unique `main`, if any
        self._const_decl = {}   # full const name -> decl
        self._inst_in_progress = set()
        self._ctx = None      # current function context

    # ------------------------------------------------------------------
    def check(self):
        self._register_types()
        self._validate_type_refs()
        self._register_consts()
        self._register_fns()
        # Two passes over non-generic bodies: pass 1 infers returns with
        # UNKNOWN acting as a wildcard; pass 2 is authoritative.
        generic_decls = [d for d in self.fns.values() if d["type_params"]]
        plain = [d for d in self.fns.values() if not d["type_params"]]
        for decl in plain:
            first_pass = decl["name"] not in self.fn_returns
            try:
                ret = self._check_fn_decl(decl, {}, authoritative=first_pass is False
                                          or decl.get("return_type") is not None)
            except DevxError:
                if decl.get("return_type") is None and first_pass:
                    self.fn_returns[decl["name"]] = UNKNOWN
                    continue
                raise
            self.fn_returns[decl["name"]] = ret
        # Authoritative second pass for every plain function.
        saved_diag = self.diag
        self.diag = Diagnostics()
        for decl in plain:
            ret = self._check_fn_decl(decl, {}, authoritative=True)
            self.fn_returns[decl["name"]] = ret
        self.diag.warnings = saved_diag.warnings + self.diag.warnings
        # Generic declarations are checked per instantiation (driven by
        # call sites). Uninstantiated generics are intentionally unchecked.
        _ = generic_decls
        return self

    def info(self):
        return {
            "structs": {n: {"fields": s["fields"]} for n, s in self.structs.items()},
            "enums": self.enums,
            "fns": self.fns,
            "consts": self.consts,
            "fn_returns": self.fn_returns,
            "instances": self.instances,
            "entry": self.entry_name,
        }

    # ------------------------------------------------------------------
    def _register_types(self):
        for prog in self.programs:
            mod = prog.get("module")
            for decl in prog["decls"]:
                if decl["kind"] not in ("struct_decl", "enum_decl"):
                    continue
                decl["module"] = mod
                decl["imports"] = list(prog.get("imports") or [])
                decl.setdefault("pub", False)
                short = decl["name"]
                full = f"{mod}.{short}" if mod else short
                decl["full_name"] = full
                if full in self.structs or full in self.enums:
                    raise err(f"type {full!r} is already declared", decl)
                self.modules.setdefault(mod, {"types": {}, "prog": prog})
                self.modules[mod]["types"][short] = decl
                if decl["kind"] == "struct_decl":
                    self.structs[full] = {
                        "fields": decl["fields"], "node": decl,
                        "module": mod, "pub": decl["pub"], "short": short}
                else:
                    variants = {}
                    order = []
                    for v in decl["variants"]:
                        variants[v["name"]] = list(v["payload"])
                        order.append(v["name"])
                    self.enums[full] = {"variants": variants, "order": order,
                                        "node": decl, "module": mod,
                                        "pub": decl["pub"], "short": short}

    def _type_ctx(self, node):
        """(module, imports) governing a type/name resolution site."""
        if isinstance(node, dict) and "module" in node:
            return node.get("module"), node.get("imports") or []
        if self._ctx:
            return self._ctx.get("module"), self._ctx.get("imports") or []
        return None, []

    def _all_type_names(self):
        return set(self.structs) | set(self.enums)

    def _type_info(self, full):
        return self.structs.get(full) or self.enums.get(full)

    def _check_type_access(self, full, node, mod=None, imports=None):
        info = self._type_info(full)
        if info is None:
            return
        if mod is None and imports is None:
            mod, imports = self._type_ctx(node)
        dm = info.get("module")
        if dm is None or dm == mod:
            return
        if info.get("pub") and dm in (imports or []):
            return
        raise err(f"type {full!r} is private to module {dm!r} "
                  f"(or not imported by this file)", node)

    def _check_decl_access(self, decl, node, what):
        if not isinstance(decl, dict):
            return
        dm = decl.get("module")
        mod, imports = self._type_ctx(node)
        if dm is None or dm == mod:
            return
        if decl.get("pub") and dm in imports:
            return
        raise err(f"{what} is private to module {dm!r} (add `pub` there "
                  f"and `import {dm}` here)", node)

    def _resolve_named_type(self, raw, node):
        """Normalize a parsed named type to its full identity,
        enforcing module visibility. Bare names resolve in the
        current module, then root, then unique pub+imported."""
        mod, imports = self._type_ctx(node)
        all_types = self._all_type_names()
        if "." in raw:
            if raw in all_types:
                self._check_type_access(raw, node, mod, imports)
                return raw
            raise err(f"unknown type {raw!r}", node)
        if mod and f"{mod}.{raw}" in all_types:
            return f"{mod}.{raw}"
        if raw in all_types:
            return raw
        cands = []
        for im in imports:
            fk = f"{im}.{raw}"
            if fk in all_types and self._type_info(fk).get("pub"):
                cands.append(fk)
        if len(cands) == 1:
            return cands[0]
        if len(cands) > 1:
            raise err(f"ambiguous type {raw!r} (imported from "
                      f"{', '.join(cands)}); qualify it with its module", node)
        for full in sorted(all_types):
            if full.endswith("." + raw):
                dmod = full[:-(len(raw) + 1)]
                raise err(f"type {raw!r} belongs to module {dmod!r}; write "
                          f"`import {dmod}` and qualify as `{full}` "
                          f"(and `pub` it there)", node)
        raise err(f"unknown type {raw!r}", node)

    def _resolve_type_name_quiet(self, name, node):
        mod, imports = self._type_ctx(node)
        all_types = self._all_type_names()
        if "." in name:
            return name if name in all_types else None
        if mod and f"{mod}.{name}" in all_types:
            return f"{mod}.{name}"
        if name in all_types:
            return name
        cands = [f"{im}.{name}" for im in imports
                 if f"{im}.{name}" in all_types
                 and self._type_info(f"{im}.{name}").get("pub")]
        return cands[0] if len(cands) == 1 else None

    def _resolve_fn_name(self, fname, node):
        """Bare function name -> decl, via current module, then root,
        then unique pub fn in an imported module."""
        mod, imports = self._type_ctx(node)
        if mod and f"{mod}.{fname}" in self.fns:
            return self.fns[f"{mod}.{fname}"]
        if fname in self.fns:
            return self.fns[fname]
        cands = []
        for im in imports:
            fk = f"{im}.{fname}"
            if fk in self.fns and self.fns[fk].get("pub"):
                cands.append(fk)
        if len(cands) == 1:
            return self.fns[cands[0]]
        if len(cands) > 1:
            raise err(f"ambiguous function {fname!r} (imported from "
                      f"{', '.join(cands)}); qualify it with its module", node)
        for full in sorted(self.fns):
            if full.endswith("." + fname):
                dmod = full[:-(len(fname) + 1)]
                raise err(f"function {fname!r} belongs to module {dmod!r}; "
                          f"write `import {dmod}` and call `{full}(...)` "
                          f"(and `pub` it there)", node)
        return None

    def _resolve_const_name(self, name, node):
        mod, imports = self._type_ctx(node)
        if mod and f"{mod}.{name}" in self.consts:
            return f"{mod}.{name}"
        if name in self.consts:
            return name
        cands = []
        for im in imports:
            fk = f"{im}.{name}"
            if fk in self.consts and self._const_decl.get(fk, {}).get("pub"):
                cands.append(fk)
        if len(cands) == 1:
            return cands[0]
        if len(cands) > 1:
            raise err(f"ambiguous constant {name!r}; qualify it with its module", node)
        return None

    def _validate_type_refs(self, ty=None, node=None, type_params=()):
        """Validate a type reference, normalizing named types to their
        full (module-qualified) identity. Returns the normalized type."""
        if ty is None:
            for s in list(self.structs.values()):
                for f in s["fields"]:
                    f["ty"] = self._validate_type_refs(f["ty"], s["node"], type_params)
            for e in list(self.enums.values()):
                nd = e["node"]
                for v in nd["variants"]:
                    v["payload"] = [self._validate_type_refs(t, nd, type_params)
                                     for t in v["payload"]]
                e["variants"] = {v["name"]: list(v["payload"])
                                  for v in nd["variants"]}
            return None
        kind = ty[0]
        if kind == "var":
            if ty[1] not in type_params:
                raise err(f"unknown type variable {ty[1]!r}", node)
            return ty
        if kind == "named":
            return ("named", self._resolve_named_type(ty[1], node))
        if kind in ("list", "option"):
            return (kind, self._validate_type_refs(ty[1], node, type_params))
        if kind == "result":
            return ("result",
                    self._validate_type_refs(ty[1], node, type_params),
                    self._validate_type_refs(ty[2], node, type_params))
        if kind == "fn":
            return ("fn",
                    tuple(self._validate_type_refs(p, node, type_params)
                          for p in ty[1]),
                    self._validate_type_refs(ty[2], node, type_params))
        if kind == "tuple":
            return ("tuple", tuple(self._validate_type_refs(e, node, type_params)
                                    for e in ty[1]))
        return ty

    def _register_consts(self):
        for prog in self.programs:
            mod = prog.get("module")
            for decl in prog["decls"]:
                if decl["kind"] != "const_decl":
                    continue
                decl["module"] = mod
                decl.setdefault("pub", False)
                short = decl["name"]
                name = f"{mod}.{short}" if mod else short
                if name in self.consts:
                    raise err(f"constant {name!r} is already declared", decl)
                value = self._const_literal_value(decl["value"])
                ty = decl["ty"]
                if ty == F64 and isinstance(value, int):
                    value = float(value)
                elif ty == I64 and isinstance(value, float):
                    raise err(f"constant {short!r}: expected i64, got f64", decl)
                elif ty == STR and not isinstance(value, str):
                    raise err(f"constant {short!r}: expected str", decl)
                elif ty == BOOL and not isinstance(value, bool):
                    raise err(f"constant {short!r}: expected bool", decl)
                elif ty not in (I64, F64, STR, BOOL):
                    raise err(f"constant {short!r} must have a basic type "
                              f"(i64, f64, str, bool)", decl)
                self.consts[name] = (ty, value)
                self._const_decl[name] = decl
                decl["full_name"] = name

    def _const_literal_value(self, node):
        kind = node["kind"]
        if kind == "int":
            return node["value"]
        if kind == "float":
            return node["value"]
        if kind == "bool":
            return node["value"]
        if kind == "string":
            if any(p["kind"] == "expr" for p in node["parts"]):
                raise err("constant strings cannot use interpolation", node)
            return "".join(p["text"] for p in node["parts"])
        if kind == "unary" and node["op"] == "-":
            return -self._const_literal_value(node["operand"])
        raise err("constant initializer must be a literal", node)

    def _register_fns(self):
        mains = []
        for prog in self.programs:
            mod = prog.get("module")
            for decl in prog["decls"]:
                if decl["kind"] != "fn_decl":
                    continue
                decl["module"] = mod
                decl["imports"] = list(prog.get("imports") or [])
                decl.setdefault("pub", False)
                short = decl["name"]
                full = f"{mod}.{short}" if mod else short
                if full in self.fns:
                    raise err(f"function {full!r} is already declared", decl)
                if "." in short:
                    base = short.split(".", 1)[0]
                    tfull = f"{mod}.{base}" if mod else base
                    if tfull not in self.structs:
                        raise err(
                            f"method {short!r}: {base!r} is not a struct type "
                            f"in module {mod!r} (methods attach to structs "
                            f"in their own module in v0.1)", decl)
                for p in decl["params"]:
                    p["ty"] = self._validate_type_refs(
                        p["ty"], decl, tuple(decl["type_params"]))
                if decl["return_type"] is not None:
                    decl["return_type"] = self._validate_type_refs(
                        decl["return_type"], decl, tuple(decl["type_params"]))
                decl["full_name"] = full
                decl["name"] = full
                self.fns[full] = decl
                self.modules.setdefault(mod, {"types": {}, "prog": prog})
                self.modules[mod].setdefault("fns", {})[short] = decl
                if "." not in short and short == "main":
                    mains.append(decl)
        if len(mains) > 1:
            raise err("multiple `main` functions (one per program)", mains[1])
        self.entry_name = mains[0]["name"] if mains else None

    # ------------------------------------------------------------------
    # Function-body checking
    # ------------------------------------------------------------------
    def _check_fn_decl(self, decl, subst, authoritative=True):
        ctx = {
            "name": decl["name"],
            "expected_return": (substitute(decl["return_type"], subst)
                                if decl["return_type"] is not None else None),
            "inferred": None,
            "subst": dict(subst),
            "type_params": list(decl["type_params"]),
            "loop_stack": [],  # list of lists of break types
            "arena_stack": [],  # [{boundary: Scope, loop_depth: int}]
            "authoritative": authoritative,
            "module": decl.get("module"),
            "imports": list(decl.get("imports") or []),
        }
        prev, self._ctx = self._ctx, ctx
        env = Scope()
        for p in decl["params"]:
            pty = substitute(p["ty"], subst)
            info = VarInfo(pty, mutable=bool(p["mutable"] or p["mode"] == "mutref"),
                           is_ref_param=p["mode"] in ("ref", "mutref"))
            env.vars[p["name"]] = info
            if p["default"] is not None:
                dty = self.check_expr(p["default"], env, expected=pty)
                self._expect(p["default"], pty, dty)
        try:
            if decl["body_is_expr"]:
                body_ty = self.check_expr(decl["body"], env,
                                          expected=ctx["expected_return"])
                self._merge_return(body_ty, decl["body"])
            else:
                body_ty = self.check_block(decl["body"], env,
                                           expected=ctx["expected_return"])
                if body_ty != VOID:
                    self._merge_return(body_ty, decl["body"])
        finally:
            self._ctx = prev
        result = ctx["expected_return"]
        if result is None:
            result = ctx["inferred"] if ctx["inferred"] is not None else VOID
        expected = ctx["expected_return"]
        if expected not in (None, VOID):
            tail_ok = (body_ty != VOID
                       and (body_ty == expected or promote(body_ty, expected) == expected
                            or body_ty == UNKNOWN))
            if not tail_ok and not self._fn_definitely_returns(decl):
                raise err(f"function {decl['name']!r} may finish without returning "
                          f"a {type_str(expected)}", decl)
        return result

    def _fn_definitely_returns(self, decl):
        if decl["body_is_expr"]:
            return True
        return self._block_definitely_returns(decl["body"])

    def _block_definitely_returns(self, block):
        for stmt in block["body"]:
            if self._stmt_definitely_returns(stmt):
                return True
        return False

    def _stmt_definitely_returns(self, stmt):
        kind = stmt["kind"]
        if kind == "return":
            return True
        if kind == "exprstmt":
            return self._expr_definitely_returns(stmt["value"])
        return False

    def _expr_definitely_returns(self, node):
        kind = node["kind"]
        if kind == "block":
            return self._block_definitely_returns(node)
        if kind == "if":
            return (node["otherwise"] is not None
                    and self._block_definitely_returns(node["then"])
                    and self._expr_definitely_returns(node["otherwise"]))
        if kind == "match":
            return bool(node["arms"]) and all(
                self._expr_definitely_returns(a["value"]) for a in node["arms"])
        return False

    def _merge_return(self, ty, node):
        ctx = self._ctx
        if ty == UNKNOWN:
            return
        if ctx["inferred"] is None:
            ctx["inferred"] = ty
            return
        cur = ctx["inferred"]
        if cur == ty:
            return
        merged = promote(cur, ty)
        if merged is not None:
            ctx["inferred"] = merged
            return
        raise err(f"inconsistent return types: {type_str(cur)} vs {type_str(ty)}", node)

    # ------------------------------------------------------------------
    # Scopes / blocks / statements
    # ------------------------------------------------------------------
    def _declare(self, env, name, ty, mutable, node, is_ref_param=False):
        if name in env.vars:
            raise err(f"variable {name!r} is already declared in this scope", node)
        env.vars[name] = VarInfo(ty, mutable=mutable, is_ref_param=is_ref_param)

    def check_block(self, node, env, expected=None):
        child = env.child()
        tail = VOID
        body = node["body"]
        for i, stmt in enumerate(body):
            is_last = i == len(body) - 1
            # Only a non-void trailing expression gives the block a type, so
            # statement blocks ending in a void expression (e.g. ``x = true``)
            # stay VOID instead of leaking the assignment type.
            is_tail = is_last and stmt["kind"] == "exprstmt" and expected is not None
            ty = self.check_stmt(stmt, child,
                                 expected=expected if is_tail else None)
            if is_last and stmt["kind"] == "exprstmt" and ty != VOID:
                tail = ty
            else:
                tail = VOID
        node["ty"] = tail
        return tail

    # -- arena blocks (v0.6.0) ----------------------------------------
    # An `arena { ... }` statement allocates from a scoped region in
    # the native runtime (mark on entry, rewind on exit). The checker
    # conservatively forbids escapes: no `return`/`break`/`continue`
    # crossing the boundary, no storing arena-local values into
    # outer variables/containers, no passing them as ref/mutref args.
    def _dotted_path(self, node):
        """['a', 'b', 'C'] for a pure name/field chain a.b.C, else None."""
        parts = []
        while isinstance(node, dict) and node.get("kind") == "field":
            parts.append(node["name"])
            node = node["receiver"]
        if isinstance(node, dict) and node.get("kind") == "name":
            parts.append(node["name"])
            return list(reversed(parts))
        return None

    def _arena_top(self):
        if not self._ctx:
            return None
        stack = self._ctx.get("arena_stack") or []
        return stack[-1] if stack else None

    def _is_arena_local(self, name, env):
        top = self._arena_top()
        if top is None:
            return False
        boundary = top["boundary"]
        cur = env
        passed_boundary = False
        while cur is not None:
            if cur is boundary:
                passed_boundary = True
            if name in cur.vars:
                return not passed_boundary
            cur = cur.parent
        return False

    def _arena_root_name(self, node):
        while isinstance(node, dict) and node.get("kind") in ("field", "index"):
            node = node["receiver"] if node["kind"] == "field" else node["container"]
        if isinstance(node, dict) and node.get("kind") == "name":
            return node.get("name")
        return None

    def _refs_arena_local(self, node, env):
        if isinstance(node, dict):
            if node.get("kind") == "name":
                nm = node.get("name", "")
                info = env.find(nm) if env is not None else None
                # Copy locals are values, not storage: using one cannot
                # dangle. Only heap-bearing (non-Copy) locals escape.
                if self._is_arena_local(nm, env) \
                        and not (info is not None and is_copy(info.ty)):
                    return True
            return any(self._refs_arena_local(v, env) for v in node.values())
        if isinstance(node, (list, tuple)):
            return any(self._refs_arena_local(v, env) for v in node)
        return False

    def _check_arena_escape(self, node, env, value_node, what="value"):
        if self._arena_top() is None:
            return
        vty = value_node.get("ty") if isinstance(value_node, dict) else None
        if vty is not None and vty != UNKNOWN and is_copy(vty):
            return  # a Copy-typed value carries no arena storage
        if self._refs_arena_local(value_node, env):
            raise err(f"arena escape: {what} refers to arena-local "
                      f"storage and would dangle after the arena block; "
                      f"keep it inside the arena (scalar/Copy results "
                      f"assigned out are fine)", node)

    def _check_arena_crossing(self, node, kw):
        top = self._arena_top()
        if top is None:
            return
        if len(self._ctx["loop_stack"]) <= top["loop_depth"]:
            raise err(f"`{kw}` cannot cross an arena boundary (the arena "
                      f"rewind would be skipped); move the arena inside "
                      f"the loop or restructure with a flag", node)

    def check_stmt(self, node, env, expected=None):
        kind = node["kind"]
        if kind == "let":
            if node.get("ann_ty") is not None:
                declared = node["ann_ty"]
                declared = self._validate_type_refs(
                    declared, node, tuple(self._ctx["type_params"]))
                declared = substitute(declared, self._ctx["subst"])
                actual = self.check_expr(node["init"], env, expected=declared)
                self._expect(node["init"], declared, actual)
                ty = declared
            else:
                ty = self.check_expr(node["init"], env)
            names = node.get("names")
            if names:
                if ty != UNKNOWN and (ty[0] != "tuple"
                                      or len(ty[1]) != len(names)):
                    raise err(f"cannot destructure a {type_str(ty)} into "
                              f"{len(names)} names (expected a "
                              f"{len(names)}-tuple)", node)
                if ty == UNKNOWN and self._ctx["authoritative"]:
                    raise err("cannot infer the type of a destructured tuple; "
                              "add an annotation", node)
                elem_tys = ty[1] if ty[0] == "tuple" else (UNKNOWN,) * len(names)
                for nm, et in zip(names, elem_tys):
                    self._declare(env, nm, et, node["mutable"], node)
            else:
                if ty == UNKNOWN and self._ctx["authoritative"]:
                    raise err(f"cannot infer the type of {node['name']!r}; add an annotation",
                              node)
                self._declare(env, node["name"], ty, node["mutable"], node)
            node["declared_ty"] = ty
            if node["init"]["kind"] == "name" and not is_copy(ty):
                self._mark_moved(node["init"], env)
            node["ty"] = VOID
            return VOID
        if kind == "arena":
            self._ctx["arena_stack"].append(
                {"boundary": env, "loop_depth": len(self._ctx["loop_stack"])})
            try:
                self.check_block(node["body"], env)
            finally:
                self._ctx["arena_stack"].pop()
            node["ty"] = VOID
            return VOID
        if kind == "exprstmt":
            ty = self.check_expr(node["value"], env, expected=expected)
            node["ty"] = ty
            return ty
        if kind == "return":
            if self._arena_top() is not None:
                raise err("`return` cannot cross an arena boundary "
                          "(arena-local values would dangle); compute the "
                          "result into an outer variable instead, or move "
                          "the arena inside the function", node)
            expected = self._ctx["expected_return"]
            if node["value"] is None:
                if expected not in (None, VOID):
                    raise err(f"function must return a {type_str(expected)}; "
                              f"bare `return` returns void", node)
                node["ty"] = VOID
                return VOID
            actual = self.check_expr(node["value"], env, expected=expected)
            if expected is not None:
                self._expect(node["value"], expected, actual)
            else:
                self._merge_return(actual, node["value"])
            node["ty"] = actual
            return VOID
        if kind == "break":
            self._check_arena_crossing(node, "break")
            if not self._ctx["loop_stack"]:
                raise err("`break` outside a loop", node)
            if node["value"] is None:
                self._ctx["loop_stack"][-1].append(VOID)
                node["ty"] = VOID
            else:
                actual = self.check_expr(node["value"], env)
                self._ctx["loop_stack"][-1].append(actual)
                node["ty"] = actual
            return VOID
        if kind == "continue":
            self._check_arena_crossing(node, "continue")
            if not self._ctx["loop_stack"]:
                raise err("`continue` outside a loop", node)
            node["ty"] = VOID
            return VOID
        if kind == "while":
            self._expect(node["cond"], BOOL, self.check_expr(node["cond"], env))
            self._ctx["loop_stack"].append([])
            self.check_block(node["body"], env)
            self._ctx["loop_stack"].pop()
            node["ty"] = VOID
            return VOID
        if kind == "for":
            iter_ty = self.check_expr(node["iterable"], env)
            if iter_ty == ("list", iter_ty[1]) if iter_ty and iter_ty[0] == "list" else False:
                elem = iter_ty[1]
            elif iter_ty and iter_ty[0] == "list":
                elem = iter_ty[1]
            elif iter_ty == STR:
                elem = STR
            elif iter_ty == ("range",):
                elem = I64
            elif iter_ty == UNKNOWN:
                elem = UNKNOWN
            else:
                raise err(f"cannot iterate over a {type_str(iter_ty)} "
                          f"(expected list, str, or range)", node["iterable"])
            node["elem_ty"] = elem
            loop_env = env.child()
            self._declare(loop_env, node["var"], elem, node["mutable"], node)
            self._ctx["loop_stack"].append([])
            self.check_block(node["body"], loop_env)
            self._ctx["loop_stack"].pop()
            node["ty"] = VOID
            return VOID
        # Fallback: treat as expression statement.
        ty = self.check_expr(node, env)
        node["ty"] = ty
        return ty

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------
    def _expect(self, node, expected, actual, subst=None):
        if expected is None or actual is None:
            return
        if expected == UNKNOWN or actual == UNKNOWN:
            return
        if subst is not None:
            trial = dict(subst)
            if unify(expected, actual, trial):
                subst.update(trial)
                return
            raise err(f"type mismatch: expected {type_str(expected)}, "
                      f"got {type_str(actual)}", node)
        if unify(expected, actual, {}):
            return
        if promote(expected, actual) is not None and expected == F64:
            return
        raise err(f"type mismatch: expected {type_str(expected)}, "
                  f"got {type_str(actual)}", node)

    def _root_name(self, expr):
        cur = expr
        while cur["kind"] in ("field", "index"):
            cur = cur["receiver"] if cur["kind"] == "field" else cur["container"]
        return cur if cur["kind"] == "name" else None

    def _require_mutable_root(self, expr, env, node, action):
        root = self._root_name(expr)
        if root is None:
            return
        info = env.find(root["name"])
        if info is None:
            return  # const/global handled elsewhere
        if info.moved:
            raise err(f"cannot {action}: variable {root['name']!r} was moved", node)
        if not info.mutable:
            raise err(f"cannot {action} through immutable variable {root['name']!r} "
                      f"(declare it with `let mut`)", node)

    def _mark_moved(self, expr, env):
        if expr["kind"] != "name":
            return
        info = env.find(expr["name"])
        if info is not None and not info.is_const and not is_copy(info.ty):
            info.moved = True

    def _check_not_moved(self, expr, env):
        if expr["kind"] == "name":
            info = env.find(expr["name"])
            if info is not None and info.moved:
                raise err(f"use of moved value {expr['name']!r} "
                          f"(it was moved earlier; use `.clone()` to copy)", expr)

    def _fn_signature(self, decl):
        params = []
        for p in decl["params"]:
            params.append({
                "name": p["name"], "ty": p["ty"], "mode": p["mode"],
                "mutable": p["mutable"], "default": p["default"]})
        return params

    # ------------------------------------------------------------------
    # Expressions
    # ------------------------------------------------------------------
    def check_expr(self, node, env, expected=None):
        kind = node["kind"]
        handler = getattr(self, f"_expr_{kind}", None)
        if handler is None:
            raise err(f"internal: unknown expression {kind!r}", node)
        ty = handler(node, env, expected)
        node["ty"] = ty
        return ty

    def _expr_int(self, node, env, expected):
        return I64

    def _expr_float(self, node, env, expected):
        return F64

    def _expr_bool(self, node, env, expected):
        return BOOL

    def _expr_unit(self, node, env, expected):
        return VOID

    def _expr_string(self, node, env, expected):
        for part in node["parts"]:
            if part["kind"] == "expr":
                ty = self.check_expr(part["node"], env)
                if ty == UNKNOWN:
                    continue
                if ty == VOID or ty[0] in ("fn", "builtin", "typename",
                                            "enumctor", "range"):
                    raise err(f"cannot interpolate a {type_str(ty)} into a string",
                              part["node"])
        return STR

    def _expr_name(self, node, env, expected):
        name = node["name"]
        info = env.find(name)
        if info is not None:
            if info.moved:
                raise err(f"use of moved value {name!r} "
                          f"(it was moved earlier; use `.clone()` to copy)", node)
            return info.ty
        cfull = self._resolve_const_name(name, node)
        if cfull is not None:
            node["resolved"] = {"kind": "const", "name": cfull}
            return self.consts[cfull][0]
        decl = self._resolve_fn_name(name, node)
        if decl is not None:
            if decl["type_params"]:
                raise err(f"generic function {name!r} cannot be used as a value "
                          f"in v0.1 (call it with concrete arguments)", node)
            if any(prm["mode"] in ("ref", "mutref") for prm in decl["params"]):
                raise err(f"function {name!r} has `ref` parameters and cannot "
                          f"be used as a value in v0.1 (call it directly)", node)
            params = tuple(substitute(p["ty"], self._ctx["subst"])
                           for p in decl["params"])
            ret = self.fn_returns.get(decl["name"])
            if ret is None:
                ret = (substitute(decl["return_type"], self._ctx["subst"])
                       if decl["return_type"] is not None else UNKNOWN)
            node["resolved"] = {"kind": "fn", "name": decl["name"]}
            return ("fn", params, ret)
        if name in BUILTIN_FNS:
            return ("builtin", name)
        if name == "None":
            if expected is not None and expected[0] == "option":
                return expected
            raise err("`None` needs a type annotation "
                      "(write `let x: Option<T> = None`)", node)
        # Bare enum variant used as a value with a known expected type.
        if expected is not None and expected[0] == "named" and expected[1] in self.enums:
            variants = self.enums[expected[1]]["variants"]
            if name in variants:
                if variants[name]:
                    raise err(f"variant {name!r} of {expected[1]} takes arguments; "
                              f"write `{expected[1]}.{name}(...)`", node)
                node["resolved"] = {"kind": "ctor", "enum": expected[1],
                                    "variant": name}
                return expected
        tfull = self._resolve_type_name_quiet(name, node)
        if tfull is not None:
            node["resolved"] = {"kind": "typename", "name": tfull}
            return ("typename", tfull)
        if name in ("Option", "Result"):
            node["resolved"] = {"kind": "typename", "name": name}
            return ("typename", name)
        # A variant constructor name used bare (e.g. Ok/Err/Some needs args):
        if name in ("Some", "Ok", "Err"):
            raise err(f"`{name}` is a constructor; write `{name}(value)` "
                      f"with an annotated expected type", node)
        raise err(f"unknown variable {name!r}", node)

    def _expr_list(self, node, env, expected):
        elem_expected = None
        if expected is not None and expected[0] == "list":
            elem_expected = expected[1]
        if not node["elements"]:
            if elem_expected is not None:
                node["elem_ty"] = elem_expected
                return expected
            raise err("empty list needs a type annotation "
                      "(write `let xs: [T] = []`)", node)
        elem_ty = None
        for el in node["elements"]:
            actual = self.check_expr(el, env, expected=elem_expected)
            if elem_expected is not None:
                self._expect(el, elem_expected, actual)
                elem_ty = elem_expected
            elif elem_ty is None:
                elem_ty = actual
            else:
                merged = promote(elem_ty, actual)
                if merged is None:
                    if actual != elem_ty and actual != UNKNOWN and elem_ty != UNKNOWN:
                        raise err(f"list elements must have one type; got "
                                  f"{type_str(elem_ty)} and {type_str(actual)}", el)
                else:
                    elem_ty = merged
        if elem_ty is None:
            elem_ty = UNKNOWN
        node["elem_ty"] = elem_ty
        return ("list", elem_ty)

    def _expr_tuple(self, node, env, expected):
        elems = node["elements"]
        exp_elems = None
        if expected is not None and expected[0] == "tuple" \
                and len(expected[1]) == len(elems):
            exp_elems = expected[1]
        tys = []
        for i, el in enumerate(elems):
            et = exp_elems[i] if exp_elems is not None else None
            actual = self.check_expr(el, env, expected=et)
            if et is not None:
                self._expect(el, et, actual)
                # Keep the expected type unless it still contains type
                # variables (generic call): then the actual type is the
                # concrete one the caller's unify() must bind from.
                tys.append(actual if contains_var(et) else et)
            else:
                tys.append(actual)
            if tys[-1] == VOID:
                raise err("a tuple element cannot be void", el)
            if el["kind"] == "name" and not is_copy(tys[-1]):
                self._mark_moved(el, env)
        return ("tuple", tuple(tys))

    def _expr_struct_lit(self, node, env, expected):
        tname = node["type_name"]
        if tname not in self.structs:
            full = self._resolve_type_name_quiet(tname, node)
            if full is not None and full in self.structs:
                self._check_type_access(full, node)
                node["type_name"] = full
                tname = full
            elif tname in self.structs or tname in self.enums:
                self._check_type_access(tname, node)
        else:
            self._check_type_access(tname, node)
        spec = self.structs.get(tname)
        if spec is None:
            if tname in self.enums:
                raise err(f"{tname} is an enum; construct a variant like "
                          f"`{tname}.Variant(...)`", node)
            raise err(f"unknown type {tname!r}", node)
        known = {f["name"]: f for f in spec["fields"]}
        provided = set()
        for fname, fnode in node["fields"]:
            if fname not in known:
                raise err(f"{tname} has no field {fname!r} "
                          f"(fields: {', '.join(known)})", fnode)
            provided.add(fname)
            fty = known[fname]["ty"]
            actual = self.check_expr(fnode, env, expected=fty)
            self._expect(fnode, fty, actual)
            if fnode["kind"] == "name" and not is_copy(fty):
                self._mark_moved(fnode, env)
        for f in spec["fields"]:
            if f["name"] not in provided and f["default"] is None:
                raise err(f"missing field {f['name']!r} in {tname} literal "
                          f"(no default declared)", node)
        return named(tname)

    def _ctor_type_for(self, enum_name, variant, node):
        """Payload types for a constructor of Option/Result/a named enum."""
        if enum_name == "Option":
            return ("option", None)  # elem filled by caller
        return None

    def _check_ctor_args(self, node, env, payload_tys, args):
        if len(args) != len(payload_tys):
            raise err(f"constructor expects {len(payload_tys)} argument(s), "
                      f"got {len(args)}", node)
        for arg, pty in zip(args, payload_tys):
            if pty is None:
                self.check_expr(arg, env)
            else:
                actual = self.check_expr(arg, env, expected=pty)
                self._expect(arg, pty, actual)
            if arg["kind"] == "name" and pty is not None and not is_copy(pty):
                self._mark_moved(arg, env)

    def _expr_ctor_shorthand(self, node, env, expected):
        if expected is None:
            raise err(f"`.{node['name']}` needs an explicit type "
                      f"(annotate the binding or write `Type.{node['name']}(...)`)",
                      node)
        return self._resolve_ctor(node, env, expected, node["name"], node["args"])

    def _resolve_ctor(self, node, env, expected, variant, args):
        if expected[0] == "option":
            elem = expected[1]
            if variant == "Some":
                self._check_ctor_args(node, env, [elem], args)
                node["resolved"] = {"kind": "ctor", "enum": "Option",
                                    "variant": "Some"}
                return expected
            if variant == "None":
                if args:
                    raise err("`None` takes no arguments", node)
                node["resolved"] = {"kind": "ctor", "enum": "Option",
                                    "variant": "None"}
                return expected
        if expected[0] == "result":
            ok_ty, err_ty = expected[1], expected[2]
            if variant == "Ok":
                self._check_ctor_args(node, env, [ok_ty], args)
                node["resolved"] = {"kind": "ctor", "enum": "Result", "variant": "Ok"}
                return expected
            if variant == "Err":
                self._check_ctor_args(node, env, [err_ty], args)
                node["resolved"] = {"kind": "ctor", "enum": "Result", "variant": "Err"}
                return expected
        if expected[0] == "named" and expected[1] in self.enums:
            variants = self.enums[expected[1]]["variants"]
            if variant not in variants:
                raise err(f"{expected[1]} has no variant {variant!r} "
                          f"(variants: {', '.join(variants)})", node)
            self._check_ctor_args(node, env, variants[variant], args)
            node["resolved"] = {"kind": "ctor", "enum": expected[1],
                                "variant": variant}
            return expected
        raise err(f"`{variant}(...)` does not match expected type "
                  f"{type_str(expected)} (constructors need a known enum, "
                  f"Option, or Result type)", node)

    def _expr_range(self, node, env, expected):
        for side in ("start", "end"):
            actual = self.check_expr(node[side], env)
            self._expect(node[side], I64, actual)
        return ("range",)

    def _expr_unary(self, node, env, expected):
        actual = self.check_expr(node["operand"], env)
        if node["op"] == "!":
            self._expect(node["operand"], BOOL, actual)
            return BOOL
        if actual not in (I64, F64, UNKNOWN):
            raise err(f"unary `-` needs a number, got {type_str(actual)}", node)
        return actual

    def _expr_binop(self, node, env, expected):
        op = node["op"]
        if op in ("and", "or", "&&", "||"):
            for side in ("left", "right"):
                actual = self.check_expr(node[side], env)
                self._expect(node[side], BOOL, actual)
            return BOOL
        left = self.check_expr(node["left"], env)
        right = self.check_expr(node["right"], env)
        ln, rn = node["left"], node["right"]
        if op in ("==", "!="):
            if left == UNKNOWN or right == UNKNOWN:
                return BOOL
            if promote(left, right) is None and left != right:
                if left[0] == "json" or right[0] == "json":
                    return BOOL
                raise err(f"cannot compare {type_str(left)} with {type_str(right)}",
                          node)
            return BOOL
        if op in ("<", "<=", ">", ">="):
            if (left in (I64, F64, UNKNOWN) and right in (I64, F64, UNKNOWN)) \
                    or (left == STR and right == STR) \
                    or (left == UNKNOWN or right == UNKNOWN):
                return BOOL
            raise err(f"operator `{op}` needs two numbers or two strings, got "
                      f"{type_str(left)} and {type_str(right)}", node)
        # arithmetic
        if op == "+" and left == STR and right == STR:
            return STR
        if op == "+" and left[0] == "list" and right[0] == "list":
            merged = promote(left[1], right[1])
            if merged is None and left[1] != right[1]:
                raise err(f"cannot concatenate {type_str(left)} and {type_str(right)}",
                          node)
            return ("list", merged if merged else left[1])
        if op == "*" and ((left == STR and right == I64) or (right == STR and left == I64)):
            return STR
        if op == "*" and ((left[0] == "list" and right == I64)
                          or (right[0] == "list" and left == I64)):
            return left if left[0] == "list" else right
        if left in (I64, F64, UNKNOWN) and right in (I64, F64, UNKNOWN):
            if op == "**":
                if left == F64 or right == F64:
                    return F64
                return I64 if left != UNKNOWN and right != UNKNOWN else UNKNOWN
            merged = promote(left, right)
            if merged is None:
                return UNKNOWN
            if op == "/" and left == I64 and right == I64:
                return I64
            return merged
        raise err(f"operator `{op}` cannot be applied to {type_str(left)} "
                  f"and {type_str(right)}", node)

    def _expr_if(self, node, env, expected):
        cond_ty = self.check_expr(node["cond"], env)
        self._expect(node["cond"], BOOL, cond_ty)
        then_ty = self.check_block(node["then"], env, expected=expected)
        if node["otherwise"] is None:
            if expected not in (None, VOID):
                raise err("`if` without `else` cannot produce a value", node)
            node["ty"] = VOID
            return VOID
        else_ty = self.check_expr(node["otherwise"], env, expected=expected)
        if then_ty == UNKNOWN or else_ty == UNKNOWN:
            return then_ty if then_ty != UNKNOWN else else_ty
        merged = promote(then_ty, else_ty)
        if merged is None and then_ty != else_ty:
            raise err(f"`if` branches disagree: {type_str(then_ty)} vs "
                      f"{type_str(else_ty)}", node)
        return merged if merged else then_ty

    def _expr_block(self, node, env, expected):
        return self.check_block(node, env, expected=expected)

    def _expr_loop(self, node, env, expected):
        breaks = []
        self._ctx["loop_stack"].append(breaks)
        self.check_block(node["body"], env)
        self._ctx["loop_stack"].pop()
        result = VOID
        for b in breaks:
            if result == VOID and b != VOID:
                result = b
            elif b != VOID and result != VOID:
                merged = promote(result, b)
                if merged is None and result != b:
                    raise err(f"`break` values disagree: {type_str(result)} "
                              f"vs {type_str(b)}", node)
                result = merged if merged else result
        node["break_ty"] = result
        return result

    def _expr_match(self, node, env, expected):
        scrut_ty = self.check_expr(node["scrutinee"], env)
        covered = set()
        covers_all = False
        result_ty = None
        for arm in node["arms"]:
            arm_env = env.child()
            cov = self._check_pattern(arm["pattern"], scrut_ty, arm_env, node)
            arm["_coverage"] = cov
            if arm.get("guard") is not None:
                gty = self.check_expr(arm["guard"], arm_env)
                self._expect(arm["guard"], BOOL, gty)
            else:
                if cov == "all":
                    covers_all = True
                elif isinstance(cov, set):
                    covered |= cov
            if covers_all and arm is not node["arms"][-1]:
                # handled below via reachability flag
                pass
            value_ty = self.check_expr(arm["value"], arm_env, expected=expected)
            if result_ty is None:
                result_ty = value_ty
            else:
                merged = promote(result_ty, value_ty)
                if merged is None and result_ty != value_ty \
                        and UNKNOWN not in (result_ty, value_ty):
                    raise err(f"`match` arms disagree: {type_str(result_ty)} "
                              f"vs {type_str(value_ty)}", arm["value"])
                result_ty = merged if merged else result_ty
        # Reachability warnings.
        seen_all = False
        seen_variants = set()
        for arm in node["arms"]:
            if arm.get("guard") is not None:
                continue
            cov = arm["_coverage"]
            if seen_all or (cov != "all" and cov and cov <= seen_variants
                            and not (isinstance(cov, set) and not cov)):
                self.diag.warn("unreachable match arm", arm["value"],
                               node.get("file"))
            if cov == "all":
                seen_all = True
            elif isinstance(cov, set):
                seen_variants |= cov
        # Exhaustiveness.
        required = self._required_coverage(scrut_ty)
        if required == "any":
            if not covers_all:
                raise err("`match` is not exhaustive: add a `_` (wildcard) arm",
                          node)
        elif not covers_all and not required <= covered:
            missing = sorted(required - covered)
            raise err(f"`match` is not exhaustive; missing: {', '.join(map(str, missing))} "
                      f"(add the missing arms or a `_` arm)", node)
        if expected is not None and result_ty is not None:
            self._expect(node, expected, result_ty)
        # Scrutinee move: binding a payload moves a non-Copy scrutinee.
        if node["scrutinee"]["kind"] == "name" and scrut_ty != UNKNOWN \
                and not is_copy(scrut_ty):
            if any(self._pattern_binds(a["pattern"]) for a in node["arms"]):
                self._mark_moved(node["scrutinee"], env)
        return result_ty if result_ty is not None else VOID

    def _required_coverage(self, ty):
        if ty == BOOL:
            return {True, False}
        if ty[0] == "option":
            return {"Some", "None"}
        if ty[0] == "result":
            return {"Ok", "Err"}
        if ty[0] == "named" and ty[1] in self.enums:
            return set(self.enums[ty[1]]["variants"].keys())
        if ty == UNKNOWN:
            return "any"
        return "any"

    def _pattern_binds(self, pat):
        kind = pat["kind"]
        if kind == "binding":
            return True
        if kind in ("enum", "ctor", "tuple"):
            return any(self._pattern_binds(s) for s in (pat.get("patterns") or []))
        if kind == "list":
            if any(self._pattern_binds(s) for s in (pat.get("patterns") or [])):
                return True
            rest = pat.get("rest")
            return rest is not None and rest.get("kind") == "binding"
        return False

    def _check_pattern(self, pat, scrut_ty, env, node):
        """Returns coverage: 'all', a set of covered keys, or set()."""
        kind = pat["kind"]
        pat["ty"] = scrut_ty
        if kind == "wildcard":
            return "all"
        if kind == "binding":
            self._declare(env, pat["name"], scrut_ty, False, pat)
            pat["bound_ty"] = scrut_ty
            return "all"
        if kind == "literal":
            val = pat["value"]
            if isinstance(val, bool) or scrut_ty == BOOL:
                if not isinstance(val, bool):
                    raise err(f"pattern {val!r} does not match bool scrutinee", pat)
                return {val}
            if scrut_ty == I64 and isinstance(val, int):
                return set()
            if scrut_ty == F64 and isinstance(val, (int, float)):
                return set()
            if scrut_ty == STR and isinstance(val, str):
                return set()
            if scrut_ty == UNKNOWN:
                return set()
            raise err(f"pattern {val!r} does not match scrutinee type "
                      f"{type_str(scrut_ty)}", pat)
        if kind in ("enum", "ctor"):
            variant = pat["variant"]
            type_name = pat.get("type")
            if scrut_ty == UNKNOWN:
                return set()
            payload_tys = None
            if scrut_ty[0] == "option":
                if variant == "Some":
                    payload_tys = [scrut_ty[1]]
                elif variant == "None":
                    payload_tys = []
                else:
                    raise err(f"Option has no variant {variant!r}", pat)
                if type_name not in (None, "Option"):
                    raise err(f"pattern type {type_name!r} does not match "
                              f"scrutinee Option", pat)
            elif scrut_ty[0] == "result":
                if variant == "Ok":
                    payload_tys = [scrut_ty[1]]
                elif variant == "Err":
                    payload_tys = [scrut_ty[2]]
                else:
                    raise err(f"Result has no variant {variant!r}", pat)
                if type_name not in (None, "Result"):
                    raise err(f"pattern type {type_name!r} does not match "
                              f"scrutinee Result", pat)
            elif scrut_ty[0] == "named" and scrut_ty[1] in self.enums:
                variants = self.enums[scrut_ty[1]]["variants"]
                if variant not in variants:
                    raise err(f"{scrut_ty[1]} has no variant {variant!r}", pat)
                pmod = pat.get("module")
                if pmod is not None and type_name is not None:
                    type_name = f"{pmod}.{type_name}"
                    if type_name != scrut_ty[1]:
                        raise err(f"pattern type {type_name!r} does not match "
                                  f"scrutinee {scrut_ty[1]}", pat)
                    self._check_type_access(type_name, pat)
                elif type_name is not None and "." not in type_name:
                    if type_name != scrut_ty[1].split(".")[-1]:
                        raise err(f"pattern type {type_name!r} does not match "
                                  f"scrutinee {scrut_ty[1]}", pat)
                elif type_name is not None and type_name != scrut_ty[1]:
                    raise err(f"pattern type {type_name!r} does not match "
                              f"scrutinee {scrut_ty[1]}", pat)
                payload_tys = variants[variant]
            else:
                raise err(f"cannot use variant pattern {variant!r} against "
                          f"{type_str(scrut_ty)}", pat)
            subs = pat.get("patterns")
            if payload_tys:
                if subs is None:
                    placeholders = ", ".join("_" for _ in payload_tys)
                    raise err(f"variant {variant!r} takes {len(payload_tys)} "
                              f"field(s); pattern must bind them, e.g. "
                              f"`{variant}({placeholders})`", pat)
            else:
                subs = subs or []
            if subs is not None and len(subs) != len(payload_tys):
                raise err(f"variant {variant!r} expects {len(payload_tys)} "
                          f"pattern field(s), got {len(subs)}", pat)
            for sub, pty in zip(subs or [], payload_tys):
                self._check_pattern(sub, pty, env, node)
            return {variant}
        if kind == "tuple":
            subs = pat.get("patterns") or []
            if scrut_ty != UNKNOWN:
                if scrut_ty[0] != "tuple":
                    raise err(f"tuple pattern against non-tuple type "
                              f"{type_str(scrut_ty)}", pat)
                if len(subs) != len(scrut_ty[1]):
                    raise err(f"tuple pattern expects {len(scrut_ty[1])} "
                              f"field(s), got {len(subs)}", pat)
                elem_tys = list(scrut_ty[1])
            else:
                elem_tys = [UNKNOWN] * len(subs)
            all_all = bool(subs)
            for sub, ety in zip(subs, elem_tys):
                if self._check_pattern(sub, ety, env, node) != "all":
                    all_all = False
            return "all" if all_all else set()
        if kind == "list":
            subs = pat.get("patterns") or []
            rest = pat.get("rest")
            if scrut_ty != UNKNOWN:
                if scrut_ty[0] != "list":
                    raise err(f"list pattern against non-list type "
                              f"{type_str(scrut_ty)}", pat)
                elem_ty = scrut_ty[1]
            else:
                elem_ty = UNKNOWN
            for sub in subs:
                self._check_pattern(sub, elem_ty, env, node)
            if rest is not None:
                if rest.get("kind") not in ("binding", "wildcard"):
                    raise err("list pattern rest (`..name`) must be a "
                              "binding name or `_`", rest)
                self._check_pattern(rest, scrut_ty, env, node)
                if not subs:
                    return "all"  # [..name] / [..] matches any list
            return set()
        raise err(f"internal: unknown pattern {kind!r}", pat)

    # ------------------------------------------------------------------
    # Calls
    # ------------------------------------------------------------------
    def _expr_call(self, node, env, expected):
        func = node["func"]
        args = node["args"]
        # Constructor calls through a type name / bare names.
        ctor = self._try_ctor_call(node, env, expected, func, args)
        if ctor is not None:
            return ctor
        decl = None
        is_generic = False
        if func["kind"] == "name":
            fname = func["name"]
            info = env.find(fname)
            if info is not None:
                fty = info.ty
                if fty[0] == "fn":
                    func["ty"] = fty
                    node["param_tys"] = list(fty[1])
                    return self._call_fn_type(node, env, fty, args)
                raise err(f"{fname!r} is not callable", node)
            decl = self._resolve_fn_name(fname, func)
            if decl is not None:
                pass
            elif fname in self.consts:
                raise err(f"constant {fname!r} is not callable", node)
            elif fname in BUILTIN_FNS:
                return self._call_builtin(node, env, fname, args)
            elif fname in ("Some", "Ok", "Err"):
                # Constructor without expected type.
                raise err(f"`{fname}(...)` needs an expected type: annotate the "
                          f"binding, e.g. `let x: Option<T> = {fname}(...)`", node)
            else:
                raise err(f"unknown function {fname!r}", func)
        elif func["kind"] == "field":
            path = self._dotted_path(func)
            if path is not None and env.find(path[0]) is None:
                full = ".".join(path)
                if full in self.fns:
                    decl = self.fns[full]
                    self._check_decl_access(decl, func, f"function {full!r}")
            if decl is None:
                recv = func["receiver"]
                if recv["kind"] == "name" and env.find(recv["name"]) is None:
                    tfull = self._resolve_type_name_quiet(recv["name"], func)
                    if tfull is not None and tfull in self.structs:
                        full = f"{tfull}.{func['name']}"
                        if full in self.fns:
                            decl = self.fns[full]
                            self._check_decl_access(decl, func,
                                                    f"function {full!r}")
                        else:
                            raise err(f"type {recv['name']!r} has no method "
                                      f"{func['name']!r}", func)
                if decl is None:
                    raise err("only named functions and type-qualified calls can be "
                              "called directly in v0.1 (methods use dot syntax "
                              "on values)", func)
        else:
            fty = self.check_expr(func, env)
            if fty[0] == "fn":
                return self._call_fn_type(node, env, fty, args, already_checked=True)
            if fty[0] == "builtin":
                return self._call_builtin(node, env, fty[1], args)
            raise err(f"value of type {type_str(fty)} is not callable", node)
        return self._check_decl_call(node, env, decl, args, expected)

    def _try_ctor_call(self, node, env, expected, func, args):
        variant = None
        enum_name = None
        if func["kind"] == "field" and func["receiver"]["kind"] == "name":
            enum_name = func["receiver"]["name"]
            variant = func["name"]
            if enum_name == "Option" and variant in ("Some", "None"):
                if expected is not None and expected[0] == "option":
                    return self._resolve_ctor(node, env, expected, variant, args)
                # Infer from argument (Some) or fail for None.
                if variant == "Some" and len(args) == 1:
                    self.check_expr(args[0], env)
                    node["resolved"] = {"kind": "ctor", "enum": "Option",
                                        "variant": "Some"}
                    return option_of(args[0]["ty"])
                raise err("`Option.None` needs an annotated expected type", node)
            if enum_name == "Result" and variant in ("Ok", "Err"):
                if expected is not None and expected[0] == "result":
                    return self._resolve_ctor(node, env, expected, variant, args)
                raise err("`Result.Ok/Err` needs an annotated expected type", node)
            efull = self._resolve_type_name_quiet(enum_name, node)
            if efull is not None and efull in self.enums \
                    and variant in self.enums[efull]["variants"]:
                self._check_type_access(efull, node)
                return self._resolve_ctor(node, env, named(efull), variant, args)
            return None
        if func["kind"] == "name":
            fname = func["name"]
            if fname == "Some" and expected is not None and expected[0] == "option":
                return self._resolve_ctor(node, env, expected, "Some", args)
            if fname == "Ok" and expected is not None and expected[0] == "result":
                return self._resolve_ctor(node, env, expected, "Ok", args)
            if fname == "Err" and expected is not None and expected[0] == "result":
                return self._resolve_ctor(node, env, expected, "Err", args)
            if expected is not None and expected[0] == "named" \
                    and expected[1] in self.enums:
                variants = self.enums[expected[1]]["variants"]
                if fname in variants:
                    return self._resolve_ctor(node, env, expected, fname, args)
        return None

    def _call_fn_type(self, node, env, fty, args, already_checked=False):
        _, param_tys, ret = fty
        if len(args) != len(param_tys):
            raise err(f"function expects {len(param_tys)} argument(s), "
                      f"got {len(args)}", node)
        for arg, pty in zip(args, param_tys):
            actual = self.check_expr(arg, env, expected=pty)
            self._expect(arg, pty, actual)
            if arg["kind"] == "name" and not is_copy(pty):
                self._mark_moved(arg, env)
        node["resolved"] = {"kind": "fnvalue"}
        return ret

    def _lambda_captures(self, node, env):
        """Free variables of the lambda body that resolve to enclosing
        locals. Returns an ordered dict
        name -> {"written": bool, "info": VarInfo}. Globals (fns, consts,
        builtins, type names) and names bound inside the lambda are not
        captures. The walk mirrors checker scoping (lets bind after their
        initializer; blocks/for/match arms/lambda params introduce scopes)
        and is conservative: anything plausibly resolving outside the
        lambda becomes a capture."""
        scopes = [set(prm["name"] for prm in node["params"])]
        captures = {}

        def bound(name):
            return any(name in sc for sc in reversed(scopes))

        def note_read(name):
            if bound(name):
                return
            info = env.find(name)
            if info is not None and name not in captures:
                captures[name] = {"written": False, "info": info}

        def note_write(name):
            if bound(name):
                return
            info = env.find(name)
            if info is not None:
                rec = captures.setdefault(name,
                                          {"written": False, "info": info})
                rec["written"] = True

        def pattern_bindings(pat, acc):
            if isinstance(pat, dict):
                if pat.get("kind") == "binding" and pat.get("name"):
                    acc.append(pat["name"])
                for v in pat.values():
                    pattern_bindings(v, acc)
            elif isinstance(pat, list):
                for e in pat:
                    pattern_bindings(e, acc)

        def walk_any(v):
            if isinstance(v, dict):
                walk(v)
            elif isinstance(v, (list, tuple)):
                for e in v:
                    walk_any(e)

        def walk_block(blk):
            scopes.append(set())
            for stmt in (blk.get("body") or []) if isinstance(blk, dict) else []:
                walk(stmt)
            scopes.pop()

        def root_name(expr):
            while isinstance(expr, dict):
                k = expr.get("kind")
                if k == "name":
                    return expr.get("name")
                if k == "field" or k == "method":
                    expr = expr.get("receiver")
                elif k == "index":
                    expr = expr.get("container")
                else:
                    return None
            return None

        def method_mutates_root(recv, mname):
            """(mutates, root) if calling `mname` on `recv` mutates
            through a captured root variable. The receiver must be pure
            navigation (fields/indexes) from a name; the final type is
            resolved along the chain (list MUTATING_METHODS or a struct
            `mut ref` receiver method)."""
            steps = []
            cur = recv
            rname = None
            while isinstance(cur, dict):
                k = cur.get("kind")
                if k == "name":
                    rname = cur.get("name")
                    break
                if k in ("field", "index"):
                    steps.append(cur)
                    cur = cur.get("receiver") if k == "field" \
                        else cur.get("container")
                    continue
                return False, None
            if rname is None or bound(rname):
                return False, None
            info = env.find(rname)
            if info is None:
                return False, None
            ty = info.ty
            for st in reversed(steps):
                if st.get("kind") == "field" and ty is not None \
                        and ty[0] == "named" and ty[1] in self.structs:
                    fty = None
                    for f in self.structs[ty[1]]["fields"]:
                        if f["name"] == st.get("name"):
                            fty = f["ty"]
                            break
                    if fty is None:
                        return False, rname
                    ty = fty
                elif st.get("kind") == "index" and ty is not None \
                        and ty[0] == "list":
                    ty = ty[1]
                else:
                    return False, rname
            if ty is not None and ty[0] == "list":
                return mname in MUTATING_METHODS, rname
            if ty is not None and ty[0] == "named":
                decl = self.fns.get(f"{ty[1]}.{mname}")
                if decl and decl.get("params"):
                    return decl["params"][0].get("mode") == "mutref", rname
            return False, rname

        def walk(node):
            if not isinstance(node, dict):
                return
            kind = node.get("kind")
            if kind == "name":
                note_read(node.get("name"))
                return
            if kind == "assign":
                target = node.get("target") or {}
                tk = target.get("kind")
                if tk == "name":
                    note_write(target.get("name"))
                elif tk == "field":
                    rname = root_name(target)
                    if rname is not None:
                        note_write(rname)
                    walk(target.get("receiver"))
                elif tk == "index":
                    rname = root_name(target)
                    if rname is not None:
                        note_write(rname)
                    else:
                        walk(target.get("container"))
                    walk(target.get("index"))
                walk(node.get("value"))
                return
            if kind == "method":
                mutates, rname = method_mutates_root(node.get("receiver"),
                                                     node.get("name"))
                if mutates and rname is not None:
                    note_write(rname)
                walk(node.get("receiver"))
                for a in node.get("args") or []:
                    walk(a)
                return
            if kind == "let":
                walk(node.get("init"))
                for nm in (node.get("names")
                           or ([node["name"]] if node.get("name") else [])):
                    scopes[-1].add(nm)
                return
            if kind == "for":
                walk(node.get("iterable"))
                scopes.append({node.get("var")})
                walk_block(node.get("body"))
                scopes.pop()
                return
            if kind == "block":
                walk_block(node)
                return
            if kind == "lambda":
                scopes.append(set(prm["name"] for prm in node.get("params", [])))
                walk(node.get("body"))
                scopes.pop()
                return
            if kind == "match":
                walk(node.get("scrutinee"))
                for arm in node.get("arms") or []:
                    binds = []
                    pattern_bindings(arm.get("pattern"), binds)
                    scopes.append(set(binds))
                    walk(arm.get("guard"))
                    walk(arm.get("value"))
                    scopes.pop()
                return
            if kind in ("exprstmt", "return", "break", "continue"):
                walk(node.get("value"))
                return
            # if/while/loop and everything else: walk children generically.
            for key, v in node.items():
                if key == "resolved":
                    continue
                walk_any(v)

        walk(node.get("body"))
        return captures

    def _expr_lambda(self, node, env, expected):
        params = node["params"]
        exp_params = exp_ret = None
        if expected is not None and expected[0] == "fn":
            if len(expected[1]) != len(params):
                raise err(f"lambda has {len(params)} parameter(s) but the "
                          f"expected function type has {len(expected[1])}",
                          node)
            exp_params, exp_ret = expected[1], expected[2]
        subst = self._ctx["subst"]
        type_params = tuple(self._ctx["type_params"])
        param_tys = []
        for i, prm in enumerate(params):
            if prm["mode"] != "own":
                raise err("lambda parameters cannot use `ref`/`mut ref` in "
                          "v0.1 (capture the variable instead)", node)
            if prm["default"] is not None:
                raise err("lambda parameters cannot have defaults in v0.1",
                          node)
            if prm["ty"] is not None:
                prm["ty"] = self._validate_type_refs(prm["ty"], node, type_params)
                param_tys.append(substitute(prm["ty"], subst))
            elif exp_params is not None:
                param_tys.append(exp_params[i])
            else:
                raise err(f"lambda parameter {prm['name']!r} needs a type "
                          f"annotation (or an expected fn type)", node)
        if node.get("return_type") is not None:
            node["return_type"] = self._validate_type_refs(
                node["return_type"], node, type_params)
            ret_expected = substitute(node["return_type"], subst)
        else:
            ret_expected = exp_ret
        captures = self._lambda_captures(node, env)
        for cname, rec in captures.items():
            if rec["written"] and not rec["info"].mutable:
                raise err(f"cannot assign to captured variable {cname!r} "
                          f"through a closure: captures are by value; "
                          f"declare the outer variable with `let mut`", node)
        lam_env = env.child()
        for prm, pty in zip(params, param_tys):
            self._declare(lam_env, prm["name"], pty, prm["mutable"], node)
        for cname, rec in captures.items():
            lam_env.vars[cname] = VarInfo(rec["info"].ty,
                                          mutable=rec["written"])
        ctx = {"name": "<lambda>", "expected_return": ret_expected,
               "inferred": None, "subst": dict(subst),
               "type_params": list(self._ctx["type_params"]),
               "loop_stack": [],
               "arena_stack": [],
               "authoritative": self._ctx.get("authoritative", True)}
        prev, self._ctx = self._ctx, ctx
        try:
            if node["body_is_expr"]:
                body_ty = self.check_expr(node["body"], lam_env,
                                          expected=ret_expected)
                self._merge_return(body_ty, node["body"])
            else:
                body_ty = self.check_block(node["body"], lam_env,
                                           expected=ret_expected)
                if body_ty != VOID:
                    self._merge_return(body_ty, node["body"])
        finally:
            self._ctx = prev
        result = ret_expected if ret_expected is not None else ctx["inferred"]
        if result is None or result == UNKNOWN:
            # An UNKNOWN expected return (seeded by e.g. Option.map) must
            # not poison the lambda type: fall back to inference.
            if node["body_is_expr"]:
                result = body_ty
            elif ctx["inferred"] is not None and ctx["inferred"] != UNKNOWN:
                result = ctx["inferred"]
            else:
                raise err("lambda needs a `-> T` return annotation (a block "
                          "body's type cannot be inferred here)", node)
        if ret_expected not in (None, VOID, UNKNOWN):
            tail_ok = (body_ty != VOID
                       and (body_ty == ret_expected
                            or promote(body_ty, ret_expected) == ret_expected
                            or body_ty == UNKNOWN))
            if not tail_ok and not self._fn_definitely_returns(node):
                raise err("lambda may finish without returning a "
                          f"{type_str(ret_expected)}", node)
        # Non-Copy captures move out of the enclosing scope.
        for rec in captures.values():
            if not is_copy(rec["info"].ty):
                rec["info"].moved = True
        node["param_tys"] = param_tys
        node["captures"] = [{"name": n, "ty": r["info"].ty,
                             "written": r["written"]}
                            for n, r in captures.items()]
        node["ret_ty"] = result
        return ("fn", tuple(param_tys), result)

    def _preserve_instance(self, node):
        """Carry generic-instance info from _check_decl_call's stamp
        into a method stamp that replaces node["resolved"]."""
        prev = node.get("resolved") or {}
        keep = {}
        if "instance" in prev:
            keep["instance"] = prev["instance"]
            keep["type_args"] = prev.get("type_args")
        return keep

    def _check_decl_call(self, node, env, decl, args, expected,
                         receiver_node=None, receiver_ty=None):
        type_params = decl["type_params"]
        generic = bool(type_params)
        params = decl["params"]
        all_args = ([receiver_node] if receiver_node is not None else []) + list(args)
        required = sum(1 for p in params if p["default"] is None)
        if not (required <= len(all_args) <= len(params)):
            exp = str(len(params)) if required == len(params) else \
                f"{required}..{len(params)}"
            raise err(f"{decl['name']} expects {exp} argument(s), got {len(all_args)}",
                      node)
        subst = {}
        # Arena: a mutating method on an outer receiver must not store
        # arena-local values into it.
        if receiver_node is not None and params \
                and params[0].get("mode") == "mutref" \
                and self._arena_top() is not None:
            rroot = self._arena_root_name(receiver_node)
            if rroot is not None and not self._is_arena_local(rroot, env):
                for a in args:
                    self._check_arena_escape(
                        a, env, a,
                        f"argument to mutating method `{decl['name']}`")
        # receiver (methods) handled by caller via receiver_ty.
        first = 1 if receiver_node is not None else 0
        if receiver_node is not None:
            pty = params[0]["ty"]
            if generic:
                trial = dict(subst)
                if not unify(pty, receiver_ty, trial):
                    raise err(f"receiver type {type_str(receiver_ty)} does not "
                              f"match {type_str(pty)}", receiver_node)
                subst = trial
        filled = len(all_args)
        for i in range(first, len(params)):
            p = params[i]
            pty_raw = p["ty"]
            if i - first < len(args):
                arg = args[i - first]
                if generic:
                    expected_arg = pty_raw
                    actual = self.check_expr(arg, env, expected=expected_arg)
                    self._expect(arg, expected_arg, actual, subst=subst)
                else:
                    pty = substitute(pty_raw, {})
                    actual = self.check_expr(arg, env, expected=pty)
                    self._expect(arg, pty, actual)
            else:
                # default value; checked at declaration checking time too
                if p["default"] is not None:
                    self.check_expr(p["default"], env)
            # move marking (owned params, after successful check)
            if i - first < len(args):
                arg = args[i - first]
                pty_eff = substitute(pty_raw, subst)
                if p["mode"] == "own" and arg["kind"] == "name" \
                        and not is_copy(pty_eff):
                    self._mark_moved(arg, env)
                if p["mode"] in ("ref", "mutref") and arg["kind"] != "name":
                    raise err(f"argument for `ref` parameter {p['name']!r} must be "
                              f"a variable in v0.1", arg)
                if p["mode"] in ("ref", "mutref") \
                        and self._refs_arena_local(arg, env):
                    raise err(f"arena-local value cannot be passed as "
                              f"`{p['mode']}` parameter {p['name']!r} "
                              f"(borrows cannot outlive the arena)", arg)
                if p["mode"] == "mutref":
                    self._require_mutable_root(arg, env, node,
                                                f"pass a mutable borrow to {decl['name']}",
                                                )
        node["arg_count"] = len(args)
        node["param_tys"] = [substitute(p["ty"], subst) for p in params]
        if generic:
            if expected is not None and decl["return_type"] is not None:
                unify(substitute(decl["return_type"], {}), expected, subst) \
                    if contains_var(decl["return_type"]) else None
            missing = [tp for tp in type_params if tp not in subst]
            if missing:
                raise err(f"cannot infer type parameter(s) "
                          f"{', '.join(missing)} for {decl['name']} "
                          f"(annotate the call or give the parameter a concrete "
                          f"value)", node)
            type_args = tuple(subst[tp] for tp in type_params)
            key = (decl["name"], type_args)
            node["resolved"] = {"kind": "fn", "name": decl["name"],
                                "instance": key, "type_args": list(type_args)}
            if key in self.instances:
                return self.instances[key]["ret"]
            if key in self._inst_in_progress:
                if decl["return_type"] is not None:
                    return substitute(decl["return_type"], subst)
                raise err(f"recursive generic function {decl['name']!r} needs a "
                          f"return type annotation", node)
            self._inst_in_progress.add(key)
            try:
                cloned = copy.deepcopy(decl)
                ret = self._check_fn_decl(cloned, subst, authoritative=True)
            finally:
                self._inst_in_progress.discard(key)
            self.instances[key] = {"name": decl["name"], "decl": cloned,
                                   "subst": dict(subst), "ret": ret,
                                   "type_args": list(type_args)}
            return ret
        node["resolved"] = {"kind": "fn", "name": decl["name"]}
        if decl["return_type"] is not None:
            return substitute(decl["return_type"], self._ctx["subst"])
        ret = self.fn_returns.get(decl["name"], UNKNOWN)
        return ret

    def _expr_method(self, node, env, expected):
        name = node["name"]
        args = node["args"]
        # Type-qualified constructor/method through a type name
        # (e.g. Shape.Circle(1.0)) parses as a method on a name node.
        recv_node = node["receiver"]
        path = self._dotted_path(recv_node)
        if path is not None and env.find(path[0]) is None \
                and (len(path) >= 2 or path[0] in self.modules):
            full = ".".join(path + [name])
            if full in self.fns:
                decl = self.fns[full]
                self._check_decl_access(decl, node, f"function {full!r}")
                ret = self._check_decl_call(node, env, decl, args, expected)
                node["resolved"] = {"kind": "method", "name": name, "fn": full,
                                    "mode": decl["params"][0]["mode"]
                                    if decl["params"] else "own",
                                    "typename": True,
                                    **self._preserve_instance(node)}
                return ret
            tname = ".".join(path)
            if tname in self.enums and name in self.enums[tname]["variants"]:
                self._check_type_access(tname, node)
                return self._resolve_ctor(node, env, named(tname), name, args)
            if path[0] in self.modules or tname in self.structs \
                    or tname in self.enums:
                raise err(f"{tname!r} has no member {name!r}", node)
        ctor = self._try_type_ctor_method(node, env, expected, recv_node, name, args)
        if ctor is not None:
            return ctor
        recv_ty = self.check_expr(recv_node, env)
        if recv_ty == UNKNOWN:
            for a in args:
                self.check_expr(a, env)
            node["resolved"] = {"kind": "method", "name": name}
            return UNKNOWN
        # Struct methods.
        if recv_ty[0] == "named" and recv_ty[1] in self.structs:
            full = f"{recv_ty[1]}.{name}"
            decl = self.fns.get(full)
            if decl is None:
                # Calling a closure stored in a struct field: `g.greet(x)`.
                fields = {f["name"]: f["ty"]
                          for f in self.structs[recv_ty[1]]["fields"]}
                fty = fields.get(name)
                if fty is not None and fty[0] == "fn":
                    if len(args) != len(fty[1]):
                        raise err(f"field {name!r} expects {len(fty[1])} "
                                  f"argument(s), got {len(args)}", node)
                    for arg, pty in zip(args, fty[1]):
                        actual = self.check_expr(arg, env, expected=pty)
                        self._expect(arg, pty, actual)
                        if arg["kind"] == "name" and not is_copy(pty):
                            self._mark_moved(arg, env)
                    node["resolved"] = {"kind": "fnvalue-field", "name": name}
                    node["fn_ty"] = fty
                    return fty[2]
                raise err(f"{recv_ty[1]} has no method {name!r}", node)
            self._check_decl_access(decl, node, f"method {full!r}")
            mode = decl["params"][0]["mode"] if decl["params"] else "own"
            if mode == "mutref":
                self._require_mutable_root(recv_node, env, node,
                                           f"call mutating method `{name}`")
            if mode == "own" and recv_node["kind"] == "name" \
                    and not is_copy(recv_ty):
                self._mark_moved(recv_node, env)
            ret = self._check_decl_call(node, env, decl, args, expected,
                                        receiver_node=recv_node,
                                        receiver_ty=recv_ty)
            node["resolved"] = {"kind": "method", "name": name, "fn": full,
                                "mode": mode,
                                **self._preserve_instance(node)}
            return ret
        if recv_ty[0] == "list":
            return self._list_method(node, env, recv_ty, name, args)
        if recv_ty == STR:
            return self._str_method(node, env, name, args)
        if recv_ty[0] == "option":
            return self._option_method(node, env, recv_ty, name, args)
        if recv_ty[0] == "result":
            return self._result_method(node, env, recv_ty, name, args)
        if recv_ty == ("json",):
            raise err(f"JSON values have no method {name!r}; use index access", node)
        raise err(f"values of type {type_str(recv_ty)} have no method {name!r}", node)

    def _try_type_ctor_method(self, node, env, expected, recv_node, name, args):
        if recv_node["kind"] != "name":
            return None
        tname = recv_node["name"]
        if tname == "Option" or tname == "Result":
            return self._try_ctor_call(
                node, env, expected,
                {"kind": "field", "receiver": recv_node, "name": name,
                 "line": node["line"], "col": node["col"], "file": node.get("file")},
                args)
        tfull = self._resolve_type_name_quiet(tname, node)
        if tfull is not None and tfull in self.enums \
                and name in self.enums[tfull]["variants"]:
            self._check_type_access(tfull, node)
            return self._resolve_ctor(node, env, named(tfull), name, args)
        if tfull is not None and tfull in self.structs:
            full = f"{tfull}.{name}"
            if full in self.fns:
                self._check_decl_access(self.fns[full], node,
                                        f"function {full!r}")
                ret = self._check_decl_call(node, env, self.fns[full], args, expected)
                node["resolved"] = {"kind": "method", "name": name, "fn": full,
                                    "mode": "own", "typename": True,
                                    **self._preserve_instance(node)}
                return ret
            raise err(f"type {tname!r} has no method {name!r}", node)
        return None

    def _arity(self, node, name, args, want):
        if len(args) != want:
            raise err(f"method `{name}` expects {want} argument(s), got {len(args)}",
                      node)

    def _list_method(self, node, env, list_ty, name, args):
        elem = list_ty[1]
        recv_node = node["receiver"]
        if name in MUTATING_METHODS:
            self._require_mutable_root(recv_node, env, node,
                                       f"call mutating method `{name}`")
            rroot = self._arena_root_name(recv_node)
            if rroot is not None and not self._is_arena_local(rroot, env):
                for a in args:
                    self._check_arena_escape(
                        a, env, a,
                        f"argument to mutating method `{name}`")
        if name == "assert":
            arity(1, 2)
            self._expect(args[0], BOOL, check_arg(0))
            if len(args) == 2:
                expect_arg(1, STR)
            return VOID
        if name in ("assert_eq", "assert_ne"):
            arity(2)
            a = check_arg(0)
            b = check_arg(1)
            if a == VOID or b == VOID:
                raise err(f"{name}() arguments cannot be void", node)
            if a != UNKNOWN and b != UNKNOWN and a != b \
                    and promote(a, b) is None:
                raise err(f"{name}() arguments must have the same type "
                          f"(or both be numeric), got {type_str(a)} and "
                          f"{type_str(b)}", node)
            return VOID
        if name == "len":
            self._arity(node, name, args, 0)
            node["resolved"] = {"kind": "method", "name": name}
            return I64
        if name == "is_empty":
            self._arity(node, name, args, 0)
            node["resolved"] = {"kind": "method", "name": name}
            return BOOL
        if name == "push":
            self._arity(node, name, args, 1)
            actual = self.check_expr(args[0], env, expected=elem)
            self._expect(args[0], elem, actual)
            if args[0]["kind"] == "name" and not is_copy(elem):
                self._mark_moved(args[0], env)
            node["resolved"] = {"kind": "method", "name": name}
            return VOID
        if name == "pop":
            self._arity(node, name, args, 0)
            node["resolved"] = {"kind": "method", "name": name}
            return option_of(elem)
        if name == "get":
            self._arity(node, name, args, 1)
            actual = self.check_expr(args[0], env, expected=I64)
            self._expect(args[0], I64, actual)
            node["resolved"] = {"kind": "method", "name": name}
            return option_of(elem)
        if name == "clone":
            self._arity(node, name, args, 0)
            node["resolved"] = {"kind": "method", "name": name}
            return list_ty
        if name == "contains":
            self._arity(node, name, args, 1)
            actual = self.check_expr(args[0], env, expected=elem)
            self._expect(args[0], elem, actual)
            node["resolved"] = {"kind": "method", "name": name}
            return BOOL
        if name in ("sort", "reverse"):
            self._arity(node, name, args, 0)
            if elem not in (I64, F64, STR, BOOL) and elem != UNKNOWN:
                raise err(f"`{name}` needs a list of numbers, strings, or bools, "
                          f"got {type_str(list_ty)}", node)
            node["resolved"] = {"kind": "method", "name": name}
            return VOID
        raise err(f"list has no method {name!r} (methods: len, push, pop, get, "
                  f"is_empty, clone, contains, sort, reverse)", node)

    def _str_method(self, node, env, name, args):
        if name == "assert":
            arity(1, 2)
            self._expect(args[0], BOOL, check_arg(0))
            if len(args) == 2:
                expect_arg(1, STR)
            return VOID
        if name in ("assert_eq", "assert_ne"):
            arity(2)
            a = check_arg(0)
            b = check_arg(1)
            if a == VOID or b == VOID:
                raise err(f"{name}() arguments cannot be void", node)
            if a != UNKNOWN and b != UNKNOWN and a != b \
                    and promote(a, b) is None:
                raise err(f"{name}() arguments must have the same type "
                          f"(or both be numeric), got {type_str(a)} and "
                          f"{type_str(b)}", node)
            return VOID
        if name == "len":
            self._arity(node, name, args, 0)
            node["resolved"] = {"kind": "method", "name": name}
            return I64
        if name in ("upper", "lower", "trim"):
            self._arity(node, name, args, 0)
            node["resolved"] = {"kind": "method", "name": name}
            return STR
        if name == "split":
            self._arity(node, name, args, 1)
            self._expect(args[0], STR, self.check_expr(args[0], env, expected=STR))
            node["resolved"] = {"kind": "method", "name": name}
            return ("list", STR)
        if name == "chars":
            self._arity(node, name, args, 0)
            node["resolved"] = {"kind": "method", "name": name}
            return ("list", STR)
        if name == "contains":
            self._arity(node, name, args, 1)
            self._expect(args[0], STR, self.check_expr(args[0], env, expected=STR))
            node["resolved"] = {"kind": "method", "name": name}
            return BOOL
        if name == "replace":
            self._arity(node, name, args, 2)
            for a in args:
                self._expect(a, STR, self.check_expr(a, env, expected=STR))
            node["resolved"] = {"kind": "method", "name": name}
            return STR
        if name in ("startswith", "endswith"):
            self._arity(node, name, args, 1)
            self._expect(args[0], STR, self.check_expr(args[0], env, expected=STR))
            node["resolved"] = {"kind": "method", "name": name}
            return BOOL
        if name == "get":
            self._arity(node, name, args, 1)
            self._expect(args[0], I64, self.check_expr(args[0], env, expected=I64))
            node["resolved"] = {"kind": "method", "name": name}
            return option_of(STR)
        if name == "repeat":
            self._arity(node, name, args, 1)
            self._expect(args[0], I64, self.check_expr(args[0], env, expected=I64))
            node["resolved"] = {"kind": "method", "name": name}
            return STR
        raise err(f"str has no method {name!r} (methods: len, upper, lower, trim, "
                  f"split, chars, contains, replace, startswith, endswith, get, "
                  f"repeat)", node)

    def _option_method(self, node, env, opt_ty, name, args):
        elem = opt_ty[1]
        if name == "is_some":
            self._arity(node, name, args, 0)
            node["resolved"] = {"kind": "method", "name": name}
            return BOOL
        if name == "is_none":
            self._arity(node, name, args, 0)
            node["resolved"] = {"kind": "method", "name": name}
            return BOOL
        if name == "unwrap_or":
            self._arity(node, name, args, 1)
            actual = self.check_expr(args[0], env, expected=elem)
            self._expect(args[0], elem, actual)
            node["resolved"] = {"kind": "method", "name": name}
            return elem
        if name == "unwrap":
            self._arity(node, name, args, 0)
            node["resolved"] = {"kind": "method", "name": name}
            return elem
        if name == "map":
            self._arity(node, name, args, 1)
            # Seed the lambda-inference context with the element type so
            # unannotated parameters can be inferred (result still open).
            fty = self.check_expr(args[0], env,
                                  expected=("fn", (elem,), UNKNOWN))
            if fty[0] != "fn" or len(fty[1]) != 1:
                raise err("`map` expects a function of one argument", node)
            if args[0]["kind"] != "lambda":
                self._expect(args[0], ("fn", (elem,), fty[2]), fty)
            node["resolved"] = {"kind": "method", "name": name}
            return option_of(fty[2])
        raise err(f"Option has no method {name!r} (methods: is_some, is_none, "
                  f"unwrap_or, unwrap, map)", node)

    def _result_method(self, node, env, res_ty, name, args):
        ok_ty = res_ty[1]
        if name == "is_ok":
            self._arity(node, name, args, 0)
            node["resolved"] = {"kind": "method", "name": name}
            return BOOL
        if name == "is_err":
            self._arity(node, name, args, 0)
            node["resolved"] = {"kind": "method", "name": name}
            return BOOL
        if name == "unwrap_or":
            self._arity(node, name, args, 1)
            actual = self.check_expr(args[0], env, expected=ok_ty)
            self._expect(args[0], ok_ty, actual)
            node["resolved"] = {"kind": "method", "name": name}
            return ok_ty
        if name == "unwrap":
            self._arity(node, name, args, 0)
            node["resolved"] = {"kind": "method", "name": name}
            return ok_ty
        raise err(f"Result has no method {name!r} (methods: is_ok, is_err, "
                  f"unwrap_or, unwrap)", node)

    def _expr_field(self, node, env, expected):
        recv = node["receiver"]
        path = self._dotted_path(recv)
        if path and env.find(path[0]) is None:
            modname = ".".join(path)
            if modname in self.modules:
                full = f"{modname}.{node['name']}"
                if full in self.consts:
                    self._check_decl_access(self._const_decl.get(full, {}),
                                            node, f"constant {full!r}")
                    node["resolved"] = {"kind": "const", "name": full}
                    return self.consts[full][0]
            if modname in self.enums:
                variants = self.enums[modname]["variants"]
                if node["name"] not in variants:
                    raise err(f"{modname} has no variant {node['name']!r} "
                              f"(variants: {', '.join(variants)})", node)
                self._check_type_access(modname, node)
                recv["resolved"] = {"kind": "typename", "name": modname}
                recv["ty"] = ("typename", modname)
                if variants[node["name"]]:
                    node["resolved"] = {"kind": "ctorref", "enum": modname,
                                        "variant": node["name"]}
                    return ("enumctor", modname, node["name"])
                node["resolved"] = {"kind": "ctor", "enum": modname,
                                    "variant": node["name"]}
                return named(modname)
            if modname in self.modules:
                raise err(f"module {modname!r} has no member "
                          f"{node['name']!r}", node)
        recv_ty = self.check_expr(node["receiver"], env)
        name = node["name"]
        if recv_ty == UNKNOWN:
            return UNKNOWN
        if recv_ty[0] == "typename":
            tname = recv_ty[1]
            if tname in self.enums:
                variants = self.enums[tname]["variants"]
                if name not in variants:
                    raise err(f"{tname} has no variant {name!r} "
                              f"(variants: {', '.join(variants)})", node)
                if variants[name]:
                    node["resolved"] = {"kind": "ctorref", "enum": tname,
                                        "variant": name}
                    return ("enumctor", tname, name)
                node["resolved"] = {"kind": "ctor", "enum": tname, "variant": name}
                return named(tname)
            if tname == "Option":
                if name == "None":
                    if expected is not None and expected[0] == "option":
                        node["resolved"] = {"kind": "ctor", "enum": "Option",
                                            "variant": "None"}
                        return expected
                    raise err("`Option.None` needs an annotated expected type", node)
                if name == "Some":
                    node["resolved"] = {"kind": "ctorref", "enum": "Option",
                                        "variant": "Some"}
                    return ("enumctor", "Option", "Some")
            raise err(f"type {tname!r} has no field {name!r} "
                      f"(use `Type.method(...)` for type-qualified calls)", node)
        if recv_ty[0] == "named" and recv_ty[1] in self.structs:
            fields = {f["name"]: f["ty"] for f in self.structs[recv_ty[1]]["fields"]}
            if name not in fields:
                raise err(f"{recv_ty[1]} has no field {name!r} "
                          f"(fields: {', '.join(fields)})", node)
            return fields[name]
        if recv_ty[0] == "tuple":
            if not name.isdigit():
                raise err(f"tuple fields are indexes 0..{len(recv_ty[1]) - 1}, "
                          f"got {name!r}", node)
            idx = int(name)
            if idx >= len(recv_ty[1]):
                raise err(f"tuple index {idx} out of range "
                          f"(arity {len(recv_ty[1])})", node)
            return recv_ty[1][idx]
        if recv_ty == ("json",):
            return ("json",)
        raise err(f"cannot access field {name!r} on a {type_str(recv_ty)}", node)

    def _expr_index(self, node, env, expected):
        cont_ty = self.check_expr(node["container"], env)
        idx_ty = self.check_expr(node["index"], env)
        if cont_ty == UNKNOWN or idx_ty == UNKNOWN:
            return UNKNOWN
        if idx_ty == ("range",):
            if cont_ty[0] == "list" or cont_ty == STR:
                return cont_ty
            raise err(f"cannot slice a {type_str(cont_ty)} with a range", node)
        if cont_ty[0] == "list":
            self._expect(node["index"], I64, idx_ty)
            return cont_ty[1]
        if cont_ty == STR:
            self._expect(node["index"], I64, idx_ty)
            return STR
        if cont_ty == ("json",):
            return ("json",)
        raise err(f"cannot index a {type_str(cont_ty)}", node)

    def _expr_assign(self, node, env, expected):
        result = self._expr_assign_inner(node, env, expected)
        # Post-check (value node now has a stamped type): storing an
        # arena-local heap value into an outer variable/container
        # would dangle after the arena rewind.
        if self._arena_top() is not None:
            root = self._arena_root_name(node["target"])
            if root is not None and not self._is_arena_local(root, env):
                self._check_arena_escape(node, env, node["value"],
                                         "assigned value")
        return result

    def _expr_assign_inner(self, node, env, expected):
        target = node["target"]
        op = node["op"]
        value = node["value"]
        if target["kind"] == "name":
            info = env.find(target["name"])
            if info is None:
                if target["name"] in self.consts:
                    raise err(f"cannot assign to constant {target['name']!r}", node)
                raise err(f"unknown variable {target['name']!r}", target)
            if info.is_const:
                raise err(f"cannot assign to constant {target['name']!r}", node)
            if not info.mutable and not (info.moved and info.mutable):
                raise err(f"cannot assign to immutable variable {target['name']!r} "
                          f"(declare it with `let mut`)", node)
            target_ty = info.ty
            self._check_not_moved_read(target, env, op)
            if op != "=":
                if info.moved:
                    raise err(f"use of moved value {target['name']!r}", node)
                value_ty = self.check_expr(value, env)
                result_ty = self._compound_result_ty(op, target_ty, value_ty, node)
                # result must fit back into target type
                self._expect(value, target_ty, result_ty)
            else:
                actual = self.check_expr(value, env, expected=target_ty)
                self._expect(value, target_ty, actual)
            if value["kind"] == "name" and not is_copy(target_ty):
                self._mark_moved(value, env)
            info.moved = False
            node["target_ty"] = target_ty
            return VOID
        if target["kind"] == "field":
            self._require_mutable_root(target, env, node, "assign to a field")
            recv_ty = self.check_expr(target["receiver"], env)
            if recv_ty == ("json",):
                actual = self.check_expr(value, env)
                node["target_ty"] = ("json",)
                return VOID  # assignment has no value
            if recv_ty[0] == "tuple":
                raise err("cannot assign to a tuple element (tuples are "
                          "immutable; build a new tuple instead)", target)
            if not (recv_ty[0] == "named" and recv_ty[1] in self.structs):
                raise err(f"cannot assign field {target['name']!r} on a "
                          f"{type_str(recv_ty)}", target)
            fields = {f["name"]: f["ty"] for f in self.structs[recv_ty[1]]["fields"]}
            if target["name"] not in fields:
                raise err(f"{recv_ty[1]} has no field {target['name']!r}", target)
            target_ty = fields[target["name"]]
            if op != "=":
                value_ty = self.check_expr(value, env)
                result_ty = self._compound_result_ty(op, target_ty, value_ty, node)
                self._expect(value, target_ty, result_ty)
            else:
                actual = self.check_expr(value, env, expected=target_ty)
                self._expect(value, target_ty, actual)
            node["target_ty"] = target_ty
            return VOID
        if target["kind"] == "index":
            self._require_mutable_root(target, env, node, "assign to an index")
            cont_ty = self.check_expr(target["container"], env)
            idx_ty = self.check_expr(target["index"], env)
            if cont_ty == ("json",):
                actual = self.check_expr(value, env)
                node["target_ty"] = ("json",)
                return VOID  # assignment has no value
            if cont_ty[0] != "list":
                raise err(f"cannot assign into a {type_str(cont_ty)}", target)
            self._expect(target["index"], I64, idx_ty)
            target_ty = cont_ty[1]
            if op != "=":
                value_ty = self.check_expr(value, env)
                result_ty = self._compound_result_ty(op, target_ty, value_ty, node)
                self._expect(value, target_ty, result_ty)
            else:
                actual = self.check_expr(value, env, expected=target_ty)
                self._expect(value, target_ty, actual)
            node["target_ty"] = target_ty
            return VOID
        raise err("invalid assignment target", node)

    def _check_not_moved_read(self, target, env, op):
        return None

    def _compound_result_ty(self, op, target_ty, value_ty, node):
        base_op = op[:-1]
        fake_left = target_ty
        if base_op == "+" and fake_left == STR and value_ty == STR:
            return STR
        if base_op == "+" and fake_left[0] == "list" and value_ty == fake_left:
            return fake_left
        if fake_left in (I64, F64) and value_ty in (I64, F64):
            return promote(fake_left, value_ty)
        raise err(f"operator `{op}` cannot combine {type_str(fake_left)} and "
                  f"{type_str(value_ty)}", node)

    def _call_builtin(self, node, env, name, args):
        resolved = {"kind": "builtin", "name": name}
        node["resolved"] = resolved

        def arity(lo, hi=None):
            hi = lo if hi is None else hi
            if not (lo <= len(args) <= hi):
                exp = str(lo) if lo == hi else f"{lo}..{hi}"
                raise err(f"{name} expects {exp} argument(s), got {len(args)}", node)

        def check_arg(i, expected=None):
            return self.check_expr(args[i], env, expected=expected)

        def expect_arg(i, ty):
            actual = check_arg(i, ty)
            self._expect(args[i], ty, actual)
            return actual

        if name == "print":
            for a in args:
                ty = self.check_expr(a, env)
                if ty in (VOID, ("range",)) or ty[0] in ("fn", "builtin", "typename", "enumctor"):
                    raise err(f"cannot print a {type_str(ty)} value", a)
            return VOID
        if name == "assert":
            arity(1, 2)
            self._expect(args[0], BOOL, check_arg(0))
            if len(args) == 2:
                expect_arg(1, STR)
            return VOID
        if name in ("assert_eq", "assert_ne"):
            arity(2)
            a = check_arg(0)
            b = check_arg(1)
            if a == VOID or b == VOID:
                raise err(f"{name}() arguments cannot be void", node)
            if a != UNKNOWN and b != UNKNOWN and a != b \
                    and promote(a, b) is None:
                raise err(f"{name}() arguments must have the same type "
                          f"(or both be numeric), got {type_str(a)} and "
                          f"{type_str(b)}", node)
            return VOID
        if name == "len":
            arity(1)
            ty = check_arg(0)
            if ty[0] == "list" or ty == STR or ty == ("json",) or ty == UNKNOWN:
                return I64
            raise err(f"len() does not accept a {type_str(ty)}", args[0])
        if name == "str_join":
            # Linear-time join of fragments (the string-builder primitive):
            # one allocation + one copy per fragment, vs `+` per append.
            arity(1)
            expect_arg(0, ("list", STR))
            return STR
        if name == "str":
            arity(1)
            ty = check_arg(0)
            if ty[0] in ("fn", "builtin", "typename", "enumctor", "range"):
                raise err(f"str() cannot convert a {type_str(ty)}", args[0])
            return STR
        if name in ("int", "float"):
            arity(1)
            ty = check_arg(0)
            if ty not in (I64, F64, STR, UNKNOWN):
                raise err(f"{name}() cannot convert a {type_str(ty)}", args[0])
            return I64 if name == "int" else F64
        if name == "abs":
            arity(1)
            ty = check_arg(0)
            if ty not in (I64, F64, UNKNOWN):
                raise err(f"abs() expects a number, got {type_str(ty)}", args[0])
            return ty
        if name in ("min", "max"):
            arity(1, 100000)
            if len(args) == 1:
                ty = check_arg(0)
                if ty[0] == "list":
                    if ty[1] not in (I64, F64):
                        raise err(f"{name}() of a list needs numbers", args[0])
                    return ty[1]
                if ty in (I64, F64):
                    return ty
                raise err(f"{name}() expects numbers or a numeric list", args[0])
            result = None
            for a in args:
                ty = self.check_expr(a, env)
                if ty not in (I64, F64):
                    raise err(f"{name}() expects numbers, got {type_str(ty)}", a)
                result = ty if result is None else promote(result, ty)
            return result if result else I64
        if name == "pow":
            arity(2)
            a = check_arg(0)
            b = check_arg(1)
            if a not in (I64, F64, UNKNOWN) or b not in (I64, F64, UNKNOWN):
                raise err("pow() expects numbers", node)
            return F64 if F64 in (a, b) else (a if a != UNKNOWN else b)
        if name in ("sqrt", "exp", "log", "sin", "cos", "tan"):
            arity(1)
            ty = check_arg(0)
            if ty not in (I64, F64, UNKNOWN):
                raise err(f"{name}() expects a number, got {type_str(ty)}", args[0])
            return F64
        if name in ("floor", "ceil", "round"):
            arity(1)
            ty = check_arg(0)
            if ty not in (I64, F64, UNKNOWN):
                raise err(f"{name}() expects a number, got {type_str(ty)}", args[0])
            return F64
        if name == "input":
            arity(0, 1)
            if args:
                expect_arg(0, STR)
            return STR
        if name == "exit":
            arity(0, 1)
            if args:
                expect_arg(0, I64)
            return VOID
        if name == "args":
            arity(0)
            return ("list", STR)
        if name == "env":
            arity(1, 2)
            expect_arg(0, STR)
            if len(args) == 2:
                expect_arg(1, STR)
            return STR
        if name == "cwd":
            arity(0)
            return STR
        if name == "read_text":
            arity(1)
            expect_arg(0, STR)
            return STR
        if name == "read_lines":
            arity(1)
            expect_arg(0, STR)
            return ("list", STR)
        if name == "write_text":
            arity(2)
            expect_arg(0, STR)
            expect_arg(1, STR)
            return VOID
        if name == "exists":
            arity(1)
            expect_arg(0, STR)
            return BOOL
        if name == "list_dir":
            arity(1)
            expect_arg(0, STR)
            return ("list", STR)
        if name == "json_parse":
            arity(1)
            expect_arg(0, STR)
            return ("json",)
        if name == "json_stringify":
            arity(1)
            ty = check_arg(0)
            if ty[0] in ("fn", "builtin", "typename", "enumctor", "range"):
                raise err("json_stringify() cannot convert that value", args[0])
            return STR
        raise err(f"unknown builtin {name!r}", node)
