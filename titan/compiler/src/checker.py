"""TITAN semantic analyzer.

Responsibilities (spec TITAN_SPEC.md §§3-5):
  * registration of records/enums/consts/functions under full dotted
    identities (`util.Point`), with `pub` visibility enforced
    cross-module (qualified and bare resolution),
  * type checking with generics (inference + monomorphization
    instances, shared with both backends via `info()`),
  * ownership: non-Copy values move on own-pass/assignment from a
    name; use-after-move is an error; `ref`/`mut ref` parameters
    borrow (mutref requires a mutable root; mutating methods too),
  * `defer` validation (expression checked in the current scope;
    backends capture plain local names by reference),
  * match exhaustiveness for enums/Option/Result/tuples/lists/records,
  * warnings for unused bindings (consumed by `titan lint`).
"""

import copy

from diag import Diag, TitanError, err
from typesys import (BOOL, F64, I64, STR, UNKNOWN, VOID, contains_var,
                     is_copy, named, promote, substitute, type_str, unify)

BUILTIN_FNS = {"print", "len", "args", "exit"}


class BindingInfo:
    __slots__ = ("ty", "mutable", "moved", "used", "node")

    def __init__(self, ty, mutable=False, node=None):
        self.ty = ty
        self.mutable = mutable
        self.moved = False
        self.used = False
        self.node = node


class Scope:
    def __init__(self, parent=None):
        self.parent = parent
        self.vars = {}

    def child(self):
        return Scope(self)

    def find(self, name):
        scope = self
        while scope is not None:
            if name in scope.vars:
                return scope.vars[name]
            scope = scope.parent
        return None

    def declare(self, name, info):
        self.vars[name] = info


class Checker:
    def __init__(self, programs):
        self.programs = programs
        self.records = {}     # full name -> {fields, node, module, pub, short}
        self.enums = {}       # full name -> {variants, order, node, ...}
        self.consts = {}      # full name -> (ty, value)
        self._const_decl = {}
        self.fns = {}         # full name -> decl (decl["name"] == full)
        self.fn_returns = {}  # full name -> declared/inferred return type
        self.instances = {}   # (name, type_args) -> record
        self._inst_in_progress = set()
        self.modules = {}     # module name -> {"types": {}, "fns": {}}
        self.entry_name = None
        self.diag = Diag()
        self._ctx = None

    # ------------------------------------------------------------------
    def check(self):
        self._register_types()
        self._validate_type_refs()
        self._register_consts()
        self._register_fns()
        # two passes: first infers returns of unannotated functions,
        # second (authoritative) re-checks with those known
        for _pass in range(2):
            for decl in list(self.fns.values()):
                if decl.get("type_params"):
                    continue
                self._check_fun_decl(decl, {}, authoritative=(_pass == 1))
        return self

    def info(self):
        return {
            "records": self.records,
            "enums": self.enums,
            "consts": self.consts,
            "fns": self.fns,
            "fn_returns": self.fn_returns,
            "instances": self.instances,
            "entry": self.entry_name,
        }

    # -- registration -------------------------------------------------------
    def _register_types(self):
        for prog in self.programs:
            mod = prog.get("module")
            for decl in prog["decls"]:
                if decl["kind"] not in ("record_decl", "enum_decl"):
                    continue
                decl["module"] = mod
                decl["imports"] = list(prog.get("imports") or [])
                decl.setdefault("pub", False)
                short = decl["name"]
                full = f"{mod}.{short}" if mod else short
                decl["full_name"] = full
                if full in self.records or full in self.enums:
                    raise err(f"type {full!r} is already declared", decl)
                self.modules.setdefault(mod, {"types": {}, "fns": {}})
                self.modules[mod]["types"][short] = decl
                if decl["kind"] == "record_decl":
                    self.records[full] = {
                        "fields": decl["fields"], "node": decl, "module": mod,
                        "pub": decl["pub"], "short": short}
                else:
                    variants = {}
                    order = []
                    for v in decl["variants"]:
                        variants[v["name"]] = list(v["payload"])
                        order.append(v["name"])
                    self.enums[full] = {
                        "variants": variants, "order": order, "node": decl,
                        "module": mod, "pub": decl["pub"], "short": short}

    def _type_ctx(self, node):
        if isinstance(node, dict) and "module" in node:
            return node.get("module"), node.get("imports") or []
        if self._ctx:
            return self._ctx.get("module"), self._ctx.get("imports") or []
        return None, []

    def _all_type_names(self):
        return set(self.records) | set(self.enums)

    def _type_info(self, full):
        return self.records.get(full) or self.enums.get(full)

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
            raise err(f"ambiguous constant {name!r}; qualify it with its module",
                      node)
        return None

    def _validate_type_refs(self, ty=None, node=None, type_params=()):
        """Validate and normalize a type reference (named -> full identity).
        No-arg form validates all record fields/enum payloads and field
        defaults."""
        if ty is None:
            for s in list(self.records.values()):
                sdecl = s["node"]
                for f in s["fields"]:
                    f["ty"] = self._validate_type_refs(f["ty"], sdecl, ())
            for e in list(self.enums.values()):
                nd = e["node"]
                for v in nd["variants"]:
                    v["payload"] = [self._validate_type_refs(t, nd, ())
                                    for t in v["payload"]]
                e["variants"] = {v["name"]: list(v["payload"])
                                 for v in nd["variants"]}
            empty = Scope()
            for s in list(self.records.values()):
                for f in s["fields"]:
                    if f["default"] is not None:
                        actual = self.check_expr(f["default"], empty,
                                                 expected=f["ty"])
                        self._expect(f["default"], f["ty"], actual)
            return None
        kind = ty[0]
        if kind == "var":
            if ty[1] not in type_params:
                raise err(f"unknown type variable {ty[1]!r}", node)
            return ty
        if kind == "named":
            if ty[1] in type_params:
                return ("var", ty[1])
            return ("named", self._resolve_named_type(ty[1], node))
        if kind in ("list", "option"):
            return (kind, self._validate_type_refs(ty[1], node, type_params))
        if kind == "result":
            return ("result",
                    self._validate_type_refs(ty[1], node, type_params),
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
                value = self._const_literal_value(decl["value"], decl)
                ty = decl["ty"]
                if ty == F64 and isinstance(value, int) \
                        and not isinstance(value, bool):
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

    def _const_literal_value(self, node, decl):
        kind = node["kind"] if isinstance(node, dict) else None
        if kind == "int":
            return node["value"]
        if kind == "float":
            return node["value"]
        if kind == "bool":
            return node["value"]
        if kind == "str" and all(k == "lit" for k, _ in node["parts"]):
            return "".join(part for _, part in node["parts"])
        if kind == "unary" and node["op"] == "-" \
                and node["operand"]["kind"] in ("int", "float"):
            return -node["operand"]["value"]
        raise err("constant initializer must be a literal "
                  "(int, float, str, bool)",
                  node if isinstance(node, dict) else decl)

    def _register_fns(self):
        mains = []
        for prog in self.programs:
            mod = prog.get("module")
            for decl in prog["decls"]:
                if decl["kind"] != "fun_decl":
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
                    if tfull not in self.records:
                        raise err(
                            f"method {short!r}: {base!r} is not a record type "
                            f"in module {mod!r} (methods attach to records "
                            f"in their own module)", decl)
                for p in decl["params"]:
                    p["ty"] = self._validate_type_refs(
                        p["ty"], decl, tuple(decl["type_params"]))
                if decl["return_type"] is not None:
                    decl["return_type"] = self._validate_type_refs(
                        decl["return_type"], decl, tuple(decl["type_params"]))
                decl["full_name"] = full
                decl["name"] = full
                self.fns[full] = decl
                self.modules.setdefault(mod, {"types": {}, "fns": {}})
                self.modules[mod].setdefault("fns", {})[short] = decl
                if "." not in short and short == "main":
                    mains.append(decl)
        if len(mains) > 1:
            raise err("multiple `main` functions (one per program)", mains[1])
        if mains:
            m = mains[0]
            if any(p["default"] is None for p in m["params"]):
                raise err("`main` must take no required parameters "
                          "(use `args()` for program arguments)", m)
            self.entry_name = m["name"]

    # -- function checking ----------------------------------------------------
    def _check_fun_decl(self, decl, subst, authoritative=True):
        ctx = {
            "name": decl["name"],
            "expected_return": (substitute(decl["return_type"], subst)
                                if decl["return_type"] is not None else None),
            "inferred": None,
            "subst": dict(subst),
            "type_params": list(decl["type_params"]),
            "loop_stack": [],
            "authoritative": authoritative,
            "module": decl.get("module"),
            "imports": list(decl.get("imports") or []),
        }
        prev, self._ctx = self._ctx, ctx
        try:
            env = Scope()
            for p in decl["params"]:
                pty = substitute(p["ty"], subst)
                env.declare(p["name"],
                            BindingInfo(pty, mutable=(p["mode"] == "mutref"),
                                        node=p))
            for p in decl["params"]:
                if p["default"] is not None:
                    empty = Scope()
                    actual = self.check_expr(
                        p["default"], empty,
                        expected=substitute(p["ty"], subst))
                    self._expect(p["default"], substitute(p["ty"], subst),
                                 actual)
            if decl["body_is_expr"]:
                body_ty = self.check_expr(decl["body"], env,
                                          expected=ctx["expected_return"])
                tail_ty = body_ty
            else:
                tail_ty = self.check_block(decl["body"], env, tail=True,
                                           expected=ctx["expected_return"])
            if ctx["expected_return"] is not None:
                if tail_ty != UNKNOWN and tail_ty != VOID:
                    self._expect(decl["body"], ctx["expected_return"], tail_ty)
                ret = ctx["expected_return"]
            else:
                ret = ctx["inferred"] if ctx["inferred"] is not None else tail_ty
            self.fn_returns[decl["name"]] = ret
            for p in decl["params"]:
                info = env.vars.get(p["name"])
                if info is not None and not info.used and p["name"] != "_":
                    self.diag.warn(f"unused parameter {p['name']!r}", p)
            return ret
        finally:
            self._ctx = prev

    def check_block(self, node, env, tail=False, expected=None):
        child = env.child()
        result = VOID
        body = node["body"]
        for i, stmt in enumerate(body):
            is_tail = tail and i == len(body) - 1
            ty = self.check_stmt(stmt, child,
                                 expected=expected if is_tail else None)
            if tail and i == len(body) - 1 and stmt["kind"] == "exprstmt" \
                    and expected != VOID:
                result = ty
        self._warn_unused(child)
        return result

    def _warn_unused(self, scope):
        for nm, info in scope.vars.items():
            node = info.node
            if not info.used and not nm.startswith("_") and node is not None \
                    and isinstance(node, dict) and node.get("kind") == "let":
                self.diag.warn(f"unused variable {nm!r}", node)

    # -- statements -----------------------------------------------------------
    def check_stmt(self, node, env, expected=None):
        kind = node["kind"]
        if kind == "let":
            if node.get("ann_ty") is not None:
                declared = self._validate_type_refs(
                    node["ann_ty"], node, tuple(self._ctx["type_params"]))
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
                    raise err(f"cannot destructure {type_str(ty)} into "
                              f"{len(names)} names", node)
                for j, nm in enumerate(names):
                    ety = ty[1][j] if ty != UNKNOWN else UNKNOWN
                    env.declare(nm, BindingInfo(ety, mutable=node["mutable"],
                                                node=node))
            else:
                env.declare(node["name"],
                            BindingInfo(ty, mutable=node["mutable"], node=node))
            node["declared_ty"] = ty
            return VOID
        if kind == "exprstmt":
            return self.check_expr(node["value"], env, expected=expected)
        if kind == "return":
            exp = self._ctx["expected_return"]
            if node["value"] is None:
                if exp is not None and exp != VOID:
                    raise err("return without a value in a function that "
                              "returns a value", node)
                return VOID
            if exp is None:
                inferred = self._ctx["inferred"]
                if inferred is None:
                    rt = self.check_expr(node["value"], env)
                    if rt != VOID:
                        self._ctx["inferred"] = rt
                else:
                    rt = self.check_expr(node["value"], env, expected=inferred)
                    self._expect(node["value"], inferred, rt)
            else:
                rt = self.check_expr(node["value"], env, expected=exp)
                self._expect(node["value"], exp, rt)
            return VOID
        if kind == "break":
            if not self._ctx["loop_stack"]:
                raise err("`break` outside a loop", node)
            return VOID
        if kind == "continue":
            if not self._ctx["loop_stack"]:
                raise err("`continue` outside a loop", node)
            return VOID
        if kind == "defer":
            self.check_expr(node["value"], env)
            return VOID
        if kind == "if":
            return self._check_if(node, env, expected)
        if kind == "while":
            ct = self.check_expr(node["cond"], env)
            self._expect(node["cond"], BOOL, ct)
            self._ctx["loop_stack"].append([])
            self.check_block(node["body"], env)
            self._ctx["loop_stack"].pop()
            return VOID
        if kind == "for":
            it_ty = self.check_expr(node["iter"], env)
            if it_ty == UNKNOWN:
                elem = UNKNOWN
            elif it_ty[0] == "list":
                elem = it_ty[1]
            elif it_ty == STR:
                elem = STR
            elif it_ty and it_ty[0] == "range":
                elem = I64
            else:
                raise err(f"cannot iterate over {type_str(it_ty)} "
                          f"(expected a list, string, or range)", node)
            child = env.child()
            child.declare(node["var"], BindingInfo(elem, node=node))
            self._ctx["loop_stack"].append([])
            self.check_block(node["body"], child)
            self._ctx["loop_stack"].pop()
            return VOID
        if kind == "block":
            return self.check_block(node, env)
        raise err(f"internal: unknown statement {kind!r}", node)

    def _check_if(self, node, env, expected=None):
        ct = self.check_expr(node["cond"], env)
        self._expect(node["cond"], BOOL, ct)
        then_ty = self.check_block(node["then"], env, tail=True,
                                   expected=expected)
        if node["otherwise"] is None:
            return VOID
        if node["otherwise"]["kind"] == "if":
            else_ty = self._check_if(node["otherwise"], env, expected)
        else:
            else_ty = self.check_block(node["otherwise"], env, tail=True,
                                       expected=expected)
        if then_ty == VOID:
            return else_ty
        if else_ty == VOID:
            return then_ty
        merged = promote(then_ty, else_ty)
        if merged is None:
            raise err(f"if branches have different types "
                      f"({type_str(then_ty)} vs {type_str(else_ty)})", node)
        return merged

    # -- expressions ----------------------------------------------------------
    def check_expr(self, node, env, expected=None):
        kind = node["kind"]
        handler = getattr(self, f"_expr_{kind}", None)
        if handler is None:
            raise err(f"internal: no checker for expression kind {kind!r}", node)
        ty = handler(node, env, expected)
        node["ty"] = ty
        return ty

    def _expect(self, node, expected, actual):
        if expected == UNKNOWN or actual == UNKNOWN:
            return
        if expected == actual:
            return
        if expected == F64 and actual == I64:
            return
        if expected and expected[0] == "var" \
                and expected[1] in self._ctx["subst"]:
            st = self._ctx["subst"][expected[1]]
            if st == actual or (st == F64 and actual == I64):
                return
        if expected and contains_var(expected):
            subst = {}
            if unify(expected, actual, subst):
                for k, v in subst.items():
                    self._ctx["subst"].setdefault(k, v)
                return
        raise err(f"expected {type_str(expected)}, got {type_str(actual)}", node)

    def _mark_moved(self, node, env):
        if node["kind"] == "name":
            info = env.find(node["name"])
            if info is not None:
                info.moved = True

    def _root_name(self, node):
        while isinstance(node, dict) and node.get("kind") in ("field", "index"):
            node = node.get("receiver") or node.get("container")
        return node if isinstance(node, dict) \
            and node.get("kind") == "name" else None

    def _require_mutable_root(self, node, env, errnode, what):
        root = self._root_name(node)
        if root is None:
            raise err(f"{what} needs a mutable variable", errnode)
        info = env.find(root["name"])
        if info is None or info.moved:
            raise err(f"{what} needs a mutable variable", errnode)
        if not info.mutable:
            raise err(f"cannot {what} on immutable binding "
                      f"{root['name']!r} (declare it with `let mut`)", errnode)

    def _expr_int(self, node, env, expected):
        return I64

    def _expr_float(self, node, env, expected):
        return F64

    def _expr_bool(self, node, env, expected):
        return BOOL

    def _expr_unit(self, node, env, expected):
        return VOID

    def _expr_str(self, node, env, expected):
        for kind, part in node["parts"]:
            if kind == "expr":
                self.check_expr(part, env)
        return STR

    def _expr_name(self, node, env, expected):
        name = node["name"]
        info = env.find(name)
        if info is not None:
            if info.moved:
                raise err(f"use of moved value {name!r} "
                          f"(it was moved earlier; use `.clone()` to copy)",
                          node)
            info.used = True
            return info.ty
        cfull = self._resolve_const_name(name, node)
        if cfull is not None:
            node["resolved"] = {"kind": "const", "name": cfull}
            return self.consts[cfull][0]
        decl = self._resolve_fn_name(name, node)
        if decl is not None:
            raise err(f"function {name!r} cannot be used as a value in "
                      f"TITAN 0.1 (functions are not first-class yet)", node)
        if name in BUILTIN_FNS:
            return ("builtin", name)
        if name == "None":
            if expected is not None and expected[0] == "option":
                node["resolved"] = {"kind": "ctor", "enum": "Option",
                                    "variant": "None"}
                return expected
            raise err("`None` needs a type annotation "
                      "(write `let x: Option<T> = None`)", node)
        if expected is not None and expected[0] == "named" \
                and expected[1] in self.enums:
            variants = self.enums[expected[1]]["variants"]
            if name in variants:
                if variants[name]:
                    raise err(f"variant {name!r} of {expected[1]} takes "
                              f"arguments; write `{expected[1]}.{name}(...)`",
                              node)
                node["resolved"] = {"kind": "ctor", "enum": expected[1],
                                    "variant": name}
                return expected
            raise err(f"unknown variant {name!r} of {expected[1]}", node)
        tfull = self._resolve_type_name_quiet(name, node)
        if tfull is not None:
            node["resolved"] = {"kind": "typename", "name": tfull}
            return ("typename", tfull)
        if name in ("Option", "Result"):
            node["resolved"] = {"kind": "typename", "name": name}
            return ("typename", name)
        raise err(f"unknown variable or type {name!r}", node)

    def _expr_list(self, node, env, expected):
        elem_expected = expected[1] if expected is not None \
            and expected[0] == "list" else None
        elem_ty = elem_expected if elem_expected is not None else UNKNOWN
        for e in node["elements"]:
            et = self.check_expr(e, env, expected=elem_expected)
            if elem_ty == UNKNOWN:
                elem_ty = et
            elif contains_var(elem_ty):
                subst = {}
                if unify(elem_ty, et, subst):
                    for k, v in subst.items():
                        self._ctx["subst"].setdefault(k, v)
                    elem_ty = substitute(elem_ty, self._ctx["subst"])
                else:
                    raise err(f"list elements have different types "
                              f"({type_str(elem_ty)} vs {type_str(et)})", e)
            elif et != elem_ty and not (elem_ty == F64 and et == I64):
                raise err(f"list elements have different types "
                          f"({type_str(elem_ty)} vs {type_str(et)})", e)
            if e["kind"] == "name" and not is_copy(et):
                self._mark_moved(e, env)
        node["elem_ty"] = elem_ty if elem_ty != UNKNOWN else I64
        return ("list", node["elem_ty"])

    def _expr_tuple(self, node, env, expected):
        elem_tys = []
        for i, e in enumerate(node["elements"]):
            exp = expected[1][i] if expected is not None \
                and expected[0] == "tuple" and i < len(expected[1]) else None
            elem_tys.append(self.check_expr(e, env, expected=exp))
        return ("tuple", tuple(elem_tys))

    def _expr_unary(self, node, env, expected):
        ot = self.check_expr(node["operand"], env)
        if node["op"] == "-":
            if ot in (I64, F64):
                return ot
            raise err(f"cannot negate {type_str(ot)}", node)
        if node["op"] == "!":
            self._expect(node["operand"], BOOL, ot)
            return BOOL
        raise err(f"unknown unary operator {node['op']!r}", node)

    def _expr_binary(self, node, env, expected):
        op = node["op"]
        if op in ("&&", "||"):
            lt = self.check_expr(node["left"], env)
            self._expect(node["left"], BOOL, lt)
            rt = self.check_expr(node["right"], env)
            self._expect(node["right"], BOOL, rt)
            return BOOL
        lt = self.check_expr(node["left"], env)
        rt = self.check_expr(node["right"], env, expected=lt)
        if op == "+":
            if lt == STR and rt == STR:
                return STR
            if lt in (I64, F64) and rt in (I64, F64):
                return promote(lt, rt)
            raise err(f"cannot add {type_str(lt)} and {type_str(rt)}", node)
        if op in ("-", "*", "/", "%"):
            if lt in (I64, F64) and rt in (I64, F64):
                return promote(lt, rt)
            raise err(f"operator {op} needs numbers, got "
                      f"{type_str(lt)} and {type_str(rt)}", node)
        if op in ("==", "!="):
            if lt == UNKNOWN or rt == UNKNOWN or lt == rt:
                return BOOL
            if lt in (I64, F64) and rt in (I64, F64):
                return BOOL
            subst = {}
            if unify(lt, rt, subst):
                for k, v in subst.items():
                    self._ctx["subst"].setdefault(k, v)
                return BOOL
            raise err(f"cannot compare {type_str(lt)} with "
                      f"{type_str(rt)}", node)
        if op in ("<", "<=", ">", ">="):
            if lt in (I64, F64) and rt in (I64, F64):
                return BOOL
            if lt == STR and rt == STR:
                return BOOL
            raise err(f"operator {op} needs numbers or strings, got "
                      f"{type_str(lt)} and {type_str(rt)}", node)
        raise err(f"unknown operator {op!r}", node)

    def _expr_range(self, node, env, expected):
        for side in ("start", "end"):
            sub = node.get(side)
            if sub is not None:
                st = self.check_expr(sub, env)
                self._expect(sub, I64, st)
        return ("range",)

    def _expr_if(self, node, env, expected):
        return self._check_if(node, env, expected)

    def _expr_block(self, node, env, expected):
        return self.check_block(node, env, tail=True, expected=expected)

    def _expr_index(self, node, env, expected):
        ct = self.check_expr(node["container"], env)
        idx = node["index"]
        if idx["kind"] == "range":
            self.check_expr(idx, env)
            if ct == STR:
                return STR
            if ct[0] == "list":
                return ct
            raise err(f"cannot slice {type_str(ct)}", node)
        it = self.check_expr(idx, env)
        self._expect(idx, I64, it)
        if ct == STR:
            return STR
        if ct[0] == "list":
            return ct[1]
        raise err(f"cannot index {type_str(ct)}", node)

    def _expr_assign(self, node, env, expected):
        target = node["target"]
        op = node["op"]
        tty = self.check_expr(target, env)
        if op != "=":
            self._require_mutable_root(target, env, node, f"assign with `{op}`")
            if tty == STR and op == "+=":
                vty = self.check_expr(node["value"], env, expected=STR)
                self._expect(node["value"], STR, vty)
                return STR
            if tty not in (I64, F64):
                raise err(f"operator {op} needs numbers, got "
                          f"{type_str(tty)}", node)
            vty = self.check_expr(node["value"], env, expected=tty)
            self._expect(node["value"], tty, vty)
            return tty
        root = self._root_name(target)
        if root is None:
            raise err("assignment target must be a variable, field, or index",
                      target)
        info = env.find(root["name"])
        if info is None:
            raise err(f"cannot assign to {root['name']!r} (not a variable)",
                      target)
        if target["kind"] == "name":
            if not info.mutable:
                raise err(f"cannot assign to immutable binding "
                          f"{root['name']!r} (declare it with `let mut`)",
                          target)
        else:
            self._require_mutable_root(target, env, node, "assign")
        vty = self.check_expr(node["value"], env, expected=tty)
        self._expect(node["value"], tty, vty)
        if node["value"]["kind"] == "name" and not is_copy(vty):
            self._mark_moved(node["value"], env)
        return tty

    def _expr_record_lit(self, node, env, expected):
        tname = node["type_name"]
        full = self._resolve_type_name_quiet(tname, node)
        if full is None or full not in self.records:
            if tname in self.records:
                full = tname
            elif full is not None and full in self.enums:
                raise err(f"{tname} is an enum; construct a variant like "
                          f"`{tname}.Variant(...)`", node)
            else:
                raise err(f"unknown type {tname!r}", node)
        self._check_type_access(full, node)
        node["type_name"] = full
        spec = self.records[full]
        known = {f["name"]: f for f in spec["fields"]}
        provided = set()
        for fname, fnode in node["fields"]:
            if fname not in known:
                raise err(f"{full} has no field {fname!r} "
                          f"(fields: {', '.join(known)})", fnode)
            if fname in provided:
                raise err(f"duplicate field {fname!r} in {full} literal",
                          fnode)
            provided.add(fname)
            fty = known[fname]["ty"]
            actual = self.check_expr(fnode, env, expected=fty)
            self._expect(fnode, fty, actual)
            if fnode["kind"] == "name" and not is_copy(fty):
                self._mark_moved(fnode, env)
        for f in spec["fields"]:
            if f["name"] not in provided and f["default"] is None:
                raise err(f"missing field {f['name']!r} in {full} literal "
                          f"(no default declared)", node)
        return named(full)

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
            raise err(f"Option has no variant {variant!r}", node)
        if expected[0] == "result":
            ok_ty, err_ty = expected[1], expected[2]
            if variant == "Ok":
                self._check_ctor_args(node, env, [ok_ty], args)
                node["resolved"] = {"kind": "ctor", "enum": "Result",
                                    "variant": "Ok"}
                return expected
            if variant == "Err":
                self._check_ctor_args(node, env, [err_ty], args)
                node["resolved"] = {"kind": "ctor", "enum": "Result",
                                    "variant": "Err"}
                return expected
            raise err(f"Result has no variant {variant!r}", node)
        if expected[0] == "named" and expected[1] in self.enums:
            variants = self.enums[expected[1]]["variants"]
            if variant not in variants:
                raise err(f"{expected[1]} has no variant {variant!r} "
                          f"(variants: {', '.join(variants)})", node)
            self._check_ctor_args(node, env, variants[variant], args)
            node["resolved"] = {"kind": "ctor", "enum": expected[1],
                                "variant": variant}
            return expected
        raise err(f"constructor `.{variant}` needs an enum/Option/Result "
                  f"expected type", node)

    def _expr_ctor_shorthand(self, node, env, expected):
        if expected is None:
            raise err(f"`.{node['name']}` needs an explicit type "
                      f"(annotate the binding or write "
                      f"`Type.{node['name']}(...)`)", node)
        return self._resolve_ctor(node, env, expected, node["name"],
                                  node["args"])

    def _try_ctor_call(self, node, env, expected, func, args):
        if func["kind"] != "field":
            return None
        recv = func["receiver"]
        if recv["kind"] != "name" or env.find(recv["name"]) is not None:
            return None
        enum_name = recv["name"]
        variant = func["name"]
        if enum_name in ("Option", "Result"):
            if expected is None or expected[0] not in ("option", "result"):
                raise err(f"`{enum_name}.{variant}(...)` needs an expected "
                          f"type (annotate the binding)", func)
            return self._resolve_ctor(node, env, expected, variant, args)
        efull = self._resolve_type_name_quiet(enum_name, func)
        if efull is not None and efull in self.enums \
                and variant in self.enums[efull]["variants"]:
            self._check_type_access(efull, func)
            return self._resolve_ctor(node, env, named(efull), variant, args)
        return None

    def _expr_call(self, node, env, expected):
        func = node["func"]
        args = node["args"]
        if func["kind"] == "name":
            fname = func["name"]
            if env.find(fname) is not None:
                raise err(f"value {fname!r} is not callable in TITAN 0.1 "
                          f"(functions are not first-class yet)", func)
            decl = self._resolve_fn_name(fname, func)
            if decl is not None:
                return self._check_decl_call(node, env, decl, args, expected)
            if self._resolve_const_name(fname, func) is not None:
                raise err(f"constant {fname!r} is not callable", func)
            if fname in BUILTIN_FNS:
                return self._check_builtin_call(node, env, fname, args,
                                                expected)
            ctor = self._try_ctor_call(node, env, expected, func, args)
            if ctor is not None:
                return ctor
            raise err(f"unknown function {fname!r}", func)
        if func["kind"] == "field":
            path = self._dotted_path(func)
            if path is not None and env.find(path[0]) is None:
                full = ".".join(path)
                if full in self.fns:
                    decl = self.fns[full]
                    self._check_decl_access(decl, func,
                                            f"function {full!r}")
                    return self._check_decl_call(node, env, decl, args,
                                                  expected)
            ctor = self._try_ctor_call(node, env, expected, func, args)
            if ctor is not None:
                return ctor
            raise err("only named functions and type-qualified calls can "
                      "be called directly (methods use dot syntax on "
                      "values)", func)
        raise err("expression is not callable in TITAN 0.1", func)

    def _check_builtin_call(self, node, env, name, args, expected):
        node["resolved"] = {"kind": "builtin", "name": name}
        if name == "print":
            if len(args) != 1:
                raise err("`print` expects 1 argument(s), got "
                          f"{len(args)}", node)
            self.check_expr(args[0], env)
            return VOID
        if name == "len":
            if len(args) != 1:
                raise err("`len` expects 1 argument(s)", node)
            at = self.check_expr(args[0], env)
            if at == STR or (at and at[0] == "list"):
                return I64
            raise err(f"`len` needs a list or string, got "
                      f"{type_str(at)}", args[0])
        if name == "args":
            if args:
                raise err("`args` expects 0 arguments", node)
            return ("list", STR)
        if name == "exit":
            if len(args) != 1:
                raise err("`exit` expects 1 argument(s)", node)
            at = self.check_expr(args[0], env)
            self._expect(args[0], I64, at)
            return VOID
        raise err(f"unknown builtin {name!r}", node)

    def _dotted_path(self, node):
        parts = []
        while isinstance(node, dict) and node.get("kind") == "field":
            parts.append(node["name"])
            node = node["receiver"]
        if isinstance(node, dict) and node.get("kind") == "name":
            parts.append(node["name"])
            return list(reversed(parts))
        return None

    def _preserve_instance(self, node):
        prev = node.get("resolved") or {}
        keep = {}
        if "instance" in prev:
            keep["instance"] = prev["instance"]
            keep["type_args"] = prev.get("type_args")
        return keep

    def _check_decl_call(self, node, env, decl, args, expected,
                         receiver_node=None, receiver_ty=None):
        params = decl["params"]
        type_params = list(decl["type_params"])
        generic = len(type_params) > 0
        subst = {}
        first = 1 if receiver_node is not None else 0
        required = sum(1 for p in params[first:] if p["default"] is None)
        if len(args) < required or len(args) > len(params) - first:
            raise err(f"`{decl['name']}` expects {len(params) - first} "
                      f"argument(s), got {len(args)}", node)
        for i, p in enumerate(params[first:]):
            pty_raw = p["ty"]
            if i < len(args):
                arg = args[i]
                if contains_var(pty_raw):
                    actual = self.check_expr(arg, env, expected=None)
                    if not unify(pty_raw, actual, subst):
                        raise err(f"argument {i + first + 1} of "
                                  f"`{decl['name']}`: expected "
                                  f"{type_str(pty_raw)}, got "
                                  f"{type_str(actual)}", arg)
                    self._expect(arg, substitute(pty_raw, subst), actual)
                else:
                    exp = substitute(pty_raw, subst)
                    actual = self.check_expr(arg, env, expected=exp)
                    self._expect(arg, exp, actual)
            else:
                if p["default"] is not None:
                    self.check_expr(p["default"], env)
            if i < len(args):
                arg = args[i]
                pty_eff = substitute(pty_raw, subst)
                if p["mode"] == "own" and arg["kind"] == "name" \
                        and not is_copy(pty_eff):
                    self._mark_moved(arg, env)
                if p["mode"] in ("ref", "mutref") and arg["kind"] != "name":
                    raise err(f"argument for `{p['mode']}` parameter "
                              f"{p['name']!r} must be a variable", arg)
                if p["mode"] == "mutref":
                    self._require_mutable_root(
                        arg, env, node,
                        f"pass a mutable borrow to {decl['name']}")
        node["arg_count"] = len(args)
        node["param_tys"] = [substitute(p["ty"], subst) for p in params]
        if generic:
            if expected is not None and decl["return_type"] is not None:
                unify(substitute(decl["return_type"], {}), expected, subst)
            missing = [tp for tp in type_params if tp not in subst]
            if missing:
                raise err(f"cannot infer type parameter(s) "
                          f"{', '.join(missing)} for {decl['name']} "
                          f"(annotate the call or give the parameter a "
                          f"concrete value)", node)
            type_args = tuple(subst[tp] for tp in type_params)
            key = (decl["name"], type_args)
            node["resolved"] = {"kind": "fn", "name": decl["name"],
                                "instance": key,
                                "type_args": list(type_args)}
            if key in self.instances:
                return self.instances[key]["ret"]
            if key in self._inst_in_progress:
                if decl["return_type"] is not None:
                    return substitute(decl["return_type"], subst)
                raise err(f"recursive generic function {decl['name']!r} "
                          f"needs a return type annotation", node)
            self._inst_in_progress.add(key)
            try:
                cloned = copy.deepcopy(decl)
                ret = self._check_fun_decl(cloned, subst, authoritative=True)
            finally:
                self._inst_in_progress.discard(key)
            self.instances[key] = {"name": decl["name"], "decl": cloned,
                                   "subst": dict(subst), "ret": ret,
                                   "type_args": list(type_args)}
            return ret
        node["resolved"] = {"kind": "fn", "name": decl["name"]}
        if decl["return_type"] is not None:
            return substitute(decl["return_type"], self._ctx["subst"])
        return self.fn_returns.get(decl["name"], UNKNOWN)

    def _expr_method(self, node, env, expected):
        name = node["name"]
        args = node["args"]
        recv_node = node["receiver"]
        path = self._dotted_path(recv_node)
        if path is not None and env.find(path[0]) is None \
                and (len(path) >= 2 or path[0] in self.modules):
            full = ".".join(path + [name])
            if full in self.fns:
                decl = self.fns[full]
                self._check_decl_access(decl, node, f"function {full!r}")
                ret = self._check_decl_call(node, env, decl, args, expected)
                node["resolved"] = {"kind": "method", "name": name,
                                    "fn": full,
                                    "mode": decl["params"][0]["mode"]
                                    if decl["params"] else "own",
                                    "typename": True,
                                    **self._preserve_instance(node)}
                return ret
            tname = ".".join(path)
            if tname in self.enums and name in self.enums[tname]["variants"]:
                self._check_type_access(tname, node)
                return self._resolve_ctor(node, env, named(tname), name, args)
            if path[0] in self.modules or tname in self.records \
                    or tname in self.enums:
                raise err(f"{tname!r} has no member {name!r}", node)
        ctor = self._try_type_ctor_method(node, env, expected, recv_node,
                                          name, args)
        if ctor is not None:
            return ctor
        recv_ty = self.check_expr(recv_node, env)
        if recv_ty == UNKNOWN:
            for a in args:
                self.check_expr(a, env)
            node["resolved"] = {"kind": "method", "name": name}
            return UNKNOWN
        if name == "clone" and recv_ty[0] in ("named", "list", "tuple") \
                and not (recv_ty[0] == "named" and recv_ty[1] in self.enums
                         and False):
            self._arity(node, name, args, 0)
            node["resolved"] = {"kind": "method", "name": name}
            return recv_ty
        if recv_ty[0] == "named" and recv_ty[1] in self.records:
            full = f"{recv_ty[1]}.{name}"
            decl = self.fns.get(full)
            if decl is None:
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
        raise err(f"values of type {type_str(recv_ty)} have no method "
                  f"{name!r}", node)

    def _try_type_ctor_method(self, node, env, expected, recv_node, name,
                              args):
        if recv_node["kind"] != "name" or env.find(recv_node["name"]) is not None:
            return None
        tname = recv_node["name"]
        if tname in ("Option", "Result"):
            if expected is not None and expected[0] in ("option", "result"):
                return self._resolve_ctor(node, env, expected, name, args)
            raise err(f"`{tname}.{name}(...)` needs an expected type "
                      f"(annotate the binding)", node)
        tfull = self._resolve_type_name_quiet(tname, node)
        if tfull is not None and tfull in self.enums \
                and name in self.enums[tfull]["variants"]:
            self._check_type_access(tfull, node)
            return self._resolve_ctor(node, env, named(tfull), name, args)
        if tfull is not None and tfull in self.records:
            full = f"{tfull}.{name}"
            if full in self.fns:
                self._check_decl_access(self.fns[full], node,
                                        f"function {full!r}")
                ret = self._check_decl_call(node, env, self.fns[full], args,
                                            expected)
                node["resolved"] = {"kind": "method", "name": name,
                                    "fn": full, "mode": "own",
                                    "typename": True,
                                    **self._preserve_instance(node)}
                return ret
            raise err(f"type {tname!r} has no method {name!r}", node)
        return None

    def _method_mutation_root(self, node, env, what):
        self._require_mutable_root(node["receiver"], env, node, what)

    def _list_method(self, node, env, recv_ty, name, args):
        elem = recv_ty[1]
        node["resolved"] = {"kind": "method", "name": name}
        if name == "len":
            self._arity(node, name, args, 0)
            return I64
        if name == "is_empty":
            self._arity(node, name, args, 0)
            return BOOL
        if name == "push":
            self._arity(node, name, args, 1)
            self._method_mutation_root(node, env,
                                       "call mutating method `push`")
            at = self.check_expr(args[0], env, expected=elem)
            self._expect(args[0], elem, at)
            if args[0]["kind"] == "name" and not is_copy(elem):
                self._mark_moved(args[0], env)
            return VOID
        if name == "pop":
            self._arity(node, name, args, 0)
            self._method_mutation_root(node, env, "call mutating method `pop`")
            return ("option", elem)
        if name == "get":
            self._arity(node, name, args, 1)
            at = self.check_expr(args[0], env)
            self._expect(args[0], I64, at)
            return ("option", elem)
        if name == "clone":
            self._arity(node, name, args, 0)
            return recv_ty
        raise err(f"list has no method {name!r}", node)

    def _str_method(self, node, env, name, args):
        node["resolved"] = {"kind": "method", "name": name}
        if name == "len":
            self._arity(node, name, args, 0)
            return I64
        if name == "is_empty":
            self._arity(node, name, args, 0)
            return BOOL
        if name == "clone":
            self._arity(node, name, args, 0)
            return STR
        if name in ("upper", "lower", "trim"):
            self._arity(node, name, args, 0)
            return STR
        if name == "chars":
            self._arity(node, name, args, 0)
            return ("list", STR)
        raise err(f"str has no method {name!r}", node)

    def _option_method(self, node, env, recv_ty, name, args):
        elem = recv_ty[1]
        node["resolved"] = {"kind": "method", "name": name}
        if name == "unwrap_or":
            self._arity(node, name, args, 1)
            at = self.check_expr(args[0], env, expected=elem)
            self._expect(args[0], elem, at)
            return elem
        if name == "is_some":
            self._arity(node, name, args, 0)
            return BOOL
        if name == "is_none":
            self._arity(node, name, args, 0)
            return BOOL
        raise err(f"Option has no method {name!r}", node)

    def _result_method(self, node, env, recv_ty, name, args):
        ok_ty = recv_ty[1]
        node["resolved"] = {"kind": "method", "name": name}
        if name == "unwrap_or":
            self._arity(node, name, args, 1)
            at = self.check_expr(args[0], env, expected=ok_ty)
            self._expect(args[0], ok_ty, at)
            return ok_ty
        if name == "is_ok":
            self._arity(node, name, args, 0)
            return BOOL
        if name == "is_err":
            self._arity(node, name, args, 0)
            return BOOL
        raise err(f"Result has no method {name!r}", node)

    def _arity(self, node, name, args, want):
        if len(args) != want:
            raise err(f"method `{name}` expects {want} argument(s), "
                      f"got {len(args)}", node)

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
        recv_ty = self.check_expr(recv, env)
        tname = node["name"]
        if recv_ty != UNKNOWN and recv_ty[0] == "tuple":
            idx = int(tname) if str(tname).isdigit() else None
            if idx is None or not (0 <= idx < len(recv_ty[1])):
                raise err(f"tuple index {tname!r} out of range", node)
            return recv_ty[1][idx]
        if recv_ty != UNKNOWN and recv_ty[0] == "named" \
                and recv_ty[1] in self.records:
            for f in self.records[recv_ty[1]]["fields"]:
                if f["name"] == tname:
                    return f["ty"]
            raise err(f"{recv_ty[1]} has no field {tname!r} (fields: "
                      f"{', '.join(f['name'] for f in self.records[recv_ty[1]]['fields'])})",
                      node)
        if recv_ty != UNKNOWN and recv_ty[0] == "typename":
            ename = recv_ty[1]
            if ename in self.enums and tname in self.enums[ename]["variants"]:
                self._check_type_access(ename, node)
                if self.enums[ename]["variants"][tname]:
                    node["resolved"] = {"kind": "ctorref", "enum": ename,
                                        "variant": tname}
                    return ("enumctor", ename, tname)
                node["resolved"] = {"kind": "ctor", "enum": ename,
                                    "variant": tname}
                return named(ename)
            if ename == "Option" and tname == "None":
                if expected is not None and expected[0] == "option":
                    node["resolved"] = {"kind": "ctor", "enum": "Option",
                                        "variant": "None"}
                    return expected
                raise err("`Option.None` needs an expected Option type", node)
            if ename == "Result" and tname in ("Ok", "Err"):
                raise err(f"`Result.{tname}` is a constructor; call it like "
                          f"`Result.{tname}(...)` with an annotated binding",
                          node)
            raise err(f"type {ename!r} has no field {tname!r}", node)
        if recv_ty == UNKNOWN:
            return UNKNOWN
        raise err(f"cannot access field {tname!r} on "
                  f"{type_str(recv_ty)}", node)

    # -- match ------------------------------------------------------------------
    def _expr_match(self, node, env, expected):
        scrut_ty = self.check_expr(node["scrut"], env)
        result_ty = expected
        required = self._required_coverage(scrut_ty)
        remaining = set(required) if required != "all" else "all"
        node["scrut_ty"] = scrut_ty
        for arm in node["arms"]:
            pat = arm["pattern"]
            pat_env = env.child()
            binds = []
            self._check_pattern(pat, scrut_ty, pat_env, binds)
            arm["bindings"] = binds
            if arm.get("guard") is not None:
                gt = self.check_expr(arm["guard"], pat_env)
                self._expect(arm["guard"], BOOL, gt)
            body = arm["body"]
            if body["kind"] == "block":
                bt = self.check_block(body, pat_env, tail=True)
            else:
                bt = self.check_expr(body, pat_env, expected=result_ty)
            if result_ty is None:
                result_ty = bt
            elif bt != UNKNOWN and result_ty != UNKNOWN and bt != result_ty:
                merged = promote(result_ty, bt)
                if merged is None:
                    raise err(f"match arms have different types "
                              f"({type_str(result_ty)} vs {type_str(bt)})",
                              node)
                result_ty = merged
            if arm.get("guard") is None and remaining != "all":
                remaining -= self._pattern_coverage(pat, scrut_ty)
                if not remaining:
                    break
            elif arm.get("guard") is None and remaining == "all":
                if self._pattern_covers_all(pat, scrut_ty):
                    remaining = set()
                    break
        if remaining == "all" or (isinstance(remaining, set) and remaining):
            missing = "all patterns" if remaining == "all" \
                else ", ".join(sorted(remaining))
            raise err(f"non-exhaustive match: missing {missing} "
                      f"for {type_str(scrut_ty)}", node)
        if node["scrut"]["kind"] == "name" and scrut_ty != UNKNOWN \
                and not is_copy(scrut_ty):
            # binds by move only when a non-Copy component is bound
            if any(not is_copy(bty) for arm in node["arms"]
                   for _nm, bty in arm.get("bindings", [])):
                self._mark_moved(node["scrut"], env)
        return result_ty if result_ty is not None else UNKNOWN

    def _required_coverage(self, scrut_ty):
        if scrut_ty == UNKNOWN:
            return "all"
        if scrut_ty[0] == "option":
            return {"Some", "None"}
        if scrut_ty[0] == "result":
            return {"Ok", "Err"}
        if scrut_ty[0] == "named" and scrut_ty[1] in self.enums:
            return set(self.enums[scrut_ty[1]]["variants"].keys())
        if scrut_ty[0] == "named" and scrut_ty[1] in self.records:
            return {scrut_ty[1]}
        return "all"

    def _pattern_covers_all(self, pat, scrut_ty):
        kind = pat["kind"]
        if kind in ("wildcard", "binding"):
            return True
        if kind == "tuple" and scrut_ty[0] == "tuple":
            return all(self._pattern_covers_all(p, t)
                       for p, t in zip(pat["patterns"], scrut_ty[1]))
        if kind == "list":
            return not pat["patterns"] and pat.get("rest") is not None
        if kind == "record" and scrut_ty[0] == "named" \
                and scrut_ty[1] in self.records:
            known = {f["name"]: f["ty"]
                     for f in self.records[scrut_ty[1]]["fields"]}
            return all(fname in known
                       and self._pattern_covers_all(p, known[fname])
                       for fname, p in pat["fields"])
        return False

    def _pattern_coverage(self, pat, scrut_ty):
        kind = pat["kind"]
        if kind == "ctor":
            return {pat["variant"]}
        if kind == "enum":
            return {pat["variant"]}
        if kind == "record":
            return {scrut_ty[1]}
        return set()

    def _pattern_binds(self, pat):
        out = []
        kind = pat["kind"]
        if kind == "binding":
            out.append(pat["name"])
        elif kind in ("ctor", "enum"):
            for p in (pat.get("patterns") or []):
                out += self._pattern_binds(p)
        elif kind == "tuple":
            for p in pat["patterns"]:
                out += self._pattern_binds(p)
        elif kind == "list":
            for p in pat["patterns"]:
                out += self._pattern_binds(p)
            if pat.get("rest"):
                out.append(pat["rest"])
        elif kind == "record":
            for _, p in pat["fields"]:
                out += self._pattern_binds(p)
        return out

    def _check_pattern(self, pat, scrut_ty, env, binds):
        kind = pat["kind"]
        names = self._pattern_binds(pat)
        if len(names) != len(set(names)):
            raise err("duplicate binding name in pattern", pat)
        if kind == "wildcard":
            return
        if kind == "binding":
            env.declare(pat["name"], BindingInfo(scrut_ty, node=pat))
            binds.append((pat["name"], scrut_ty))
            return
        if kind in ("int", "float", "str", "bool"):
            want = {"int": I64, "float": F64, "str": STR, "bool": BOOL}[kind]
            if scrut_ty != UNKNOWN and scrut_ty != want:
                raise err(f"pattern {pat['value']!r} does not match "
                          f"scrutinee type {type_str(scrut_ty)}", pat)
            return
        if kind == "tuple":
            if scrut_ty != UNKNOWN:
                if scrut_ty[0] != "tuple" \
                        or len(scrut_ty[1]) != len(pat["patterns"]):
                    raise err(f"tuple pattern does not match "
                              f"{type_str(scrut_ty)}", pat)
                for p, t in zip(pat["patterns"], scrut_ty[1]):
                    self._check_pattern(p, t, env, binds)
            return
        if kind == "list":
            if scrut_ty != UNKNOWN:
                if scrut_ty[0] != "list":
                    raise err(f"list pattern does not match "
                              f"{type_str(scrut_ty)}", pat)
                elem = scrut_ty[1]
                for p in pat["patterns"]:
                    self._check_pattern(p, elem, env, binds)
                if pat.get("rest"):
                    env.declare(pat["rest"], BindingInfo(scrut_ty, node=pat))
                    binds.append((pat["rest"], scrut_ty))
            return
        if kind == "record":
            if scrut_ty[0] != "named" or scrut_ty[1] not in self.records:
                raise err(f"record pattern cannot match "
                          f"{type_str(scrut_ty)}", pat)
            tname = pat["type"]
            full = self._resolve_type_name_quiet(tname, pat)
            if full is None:
                if tname != scrut_ty[1].split(".")[-1]:
                    raise err(f"pattern type {tname!r} does not match "
                              f"scrutinee {scrut_ty[1]!r}", pat)
                full = scrut_ty[1]
            elif full != scrut_ty[1]:
                raise err(f"pattern type {tname!r} does not match "
                          f"scrutinee {scrut_ty[1]!r}", pat)
            self._check_type_access(full, pat)
            pat["type"] = full
            known = {f["name"]: f["ty"]
                     for f in self.records[full]["fields"]}
            for fname, fpat in pat["fields"]:
                if fname not in known:
                    raise err(f"{full} has no field {fname!r}", fpat)
                self._check_pattern(fpat, known[fname], env, binds)
            return
        if kind in ("ctor", "enum"):
            variant = pat["variant"]
            type_name = pat.get("type")
            if kind == "enum" and pat.get("module") is not None \
                    and type_name is not None:
                type_name = f"{pat['module']}.{type_name}"
            if scrut_ty == UNKNOWN:
                return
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
                if type_name is not None:
                    if "." in type_name:
                        if type_name != scrut_ty[1]:
                            raise err(f"pattern type {type_name!r} does not "
                                      f"match scrutinee {scrut_ty[1]!r}", pat)
                        self._check_type_access(type_name, pat)
                    elif type_name != scrut_ty[1].split(".")[-1]:
                        raise err(f"pattern type {type_name!r} does not match "
                                  f"scrutinee {scrut_ty[1]!r}", pat)
                payload_tys = variants[variant]
            else:
                raise err(f"cannot use variant pattern {variant!r} against "
                          f"{type_str(scrut_ty)}", pat)
            subs = pat.get("patterns") or []
            if len(subs) != len(payload_tys):
                raise err(f"variant {variant!r} pattern expects "
                          f"{len(payload_tys)} sub-pattern(s), "
                          f"got {len(subs)}", pat)
            for p, t in zip(subs, payload_tys):
                self._check_pattern(p, t, env, binds)
            return
        raise err(f"unknown pattern kind {kind!r}", pat)
