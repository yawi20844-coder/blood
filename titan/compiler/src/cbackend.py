"""TITAN C backend (the v0.1 production backend; LLVM is M6).

Generates C11 from the checked AST. Conventions:
  * records/enums: C structs named by sanitized full identity
    (`util_Point`); enum tags `TitanTag_<Type>_<Variant>`.
  * parametric types: `TitanList_<mangle>` etc. with generated
    new/push/clone/eq/fmt helpers; Option/Result ctors are
    functions `<Base>_Some(...)` like record enum ctors.
  * functions: dotted names mangled with `__`; the entry point is
    `titan_main`, called by the generated C `main`.
  * `defer`: per-function stacks of (fn, ctx) pairs; ctx structs
    hold pointers to captured locals (by-reference captures).
  * allocation: the runtime prelude (runtime/titan_prelude.h)
    leaks via malloc in v0.1 (arena/custom allocators are M4+).
"""

import os

from diag import TitanError
from typesys import (BOOL, F64, I64, STR, VOID, mangle, named, sanitize,
                     substitute, type_str)


def _load_prelude():
    here = os.path.dirname(os.path.abspath(__file__))
    path = os.path.normpath(os.path.join(
        here, "..", "..", "runtime", "titan_prelude.h"))
    with open(path, "r", encoding="utf-8") as fh:
        return fh.read()


class CBackend:
    def __init__(self, info):
        self.info = info
        self.entry_name = info.get("entry")
        self.records = info["records"]
        self.enums = info["enums"]
        self.fns = info["fns"]
        self.param_types = set()
        self.named_needed = set()
        self.defer_sites = []       # dicts: name, captures, text, typedef
        self._instances = {}

    # ------------------------------------------------------------------
    def generate(self, programs, instances):
        self._instances = instances
        self._collect_types(programs, instances)
        self._fn_list = []  # (c_name, decl, param_tys, ret_ty)
        for name, decl in self.fns.items():
            if decl["type_params"]:
                continue
            param_tys = [p["ty"] for p in decl["params"]]
            ret = decl["return_type"] if decl["return_type"] is not None \
                else self.info["fn_returns"].get(name, VOID)
            self._fn_list.append((self._c_fn_name(name), decl, param_tys, ret))
        for key, inst in instances.items():
            decl = inst["decl"]
            subst = inst["subst"]
            param_tys = [substitute(p["ty"], subst) for p in decl["params"]]
            c_name = self._c_fn_name(decl["name"]) + "__" + \
                "_".join(mangle(t) for t in inst["type_args"])
            decl["_cname"] = c_name
            self._fn_list.append((c_name, decl, param_tys, inst["ret"]))
        for _n, _d, param_tys, ret in self._fn_list:
            for t in param_tys:
                self._ensure_type(t)
            self._ensure_type(ret)

        bodies = []
        for c_name, decl, param_tys, ret in self._fn_list:
            gen = _FnGen(self, decl, param_tys, ret)
            bodies.append(gen.generate())

        lines = [_load_prelude()]
        lines.extend(self._emit_fwd_typedefs())
        lines.extend(self._emit_type_definitions())
        lines.extend(self._emit_helper_prototypes())
        lines.extend(self._emit_type_helpers())
        for site in self.defer_sites:
            lines.append(site["typedef"])
        for site in self.defer_sites:
            lines.append(site["text"])
        lines.extend(self._emit_consts())
        lines.extend(self._emit_prototypes())
        lines.extend(bodies)
        lines.append(self._emit_main_wrapper())
        return "\n".join(lines) + "\n"

    # -- naming ------------------------------------------------------------
    def _c_fn_name(self, devx_name):
        if devx_name == self.entry_name:
            return "titan_main"
        return devx_name.replace(".", "__")

    def instance_c_name(self, node):
        res = node.get("resolved") or {}
        if "instance" in res:
            nm, type_args = res["instance"]
            return self._c_fn_name(nm) + "__" + \
                "_".join(mangle(t) for t in type_args)
        return self._c_fn_name(res.get("fn") or res.get("name", ""))

    def c_type(self, ty):
        if ty is None:
            return "int64_t"
        kind = ty[0]
        if kind == "void":
            return "void"
        if kind == "bool":
            return "bool"
        if kind == "i64":
            return "int64_t"
        if kind == "f64":
            return "double"
        if kind == "str":
            return "const char *"
        if kind == "named":
            return sanitize(ty[1])
        if kind == "list":
            return f"TitanList_{mangle(ty)} *"
        if kind == "option":
            return f"TitanOption_{mangle(ty)}"
        if kind == "result":
            return f"TitanResult_{mangle(ty)}"
        if kind == "tuple":
            return f"TitanTuple_{mangle(ty)}"
        if kind == "var":
            return "int64_t"
        raise TitanError(f"the C backend does not support type "
                         f"{type_str(ty)} in TITAN 0.1")

    # -- type collection -----------------------------------------------------
    def _collect_types(self, programs, instances):
        def walk(node):
            if isinstance(node, dict):
                ty = node.get("ty")
                if isinstance(ty, tuple) and ty:
                    self._ensure_type(ty)
                et = node.get("elem_ty")
                if isinstance(et, tuple) and et:
                    self._ensure_type(et)
                dt = node.get("declared_ty")
                if isinstance(dt, tuple) and dt:
                    self._ensure_type(dt)
                for t in node.get("param_tys", []) or []:
                    if isinstance(t, tuple):
                        self._ensure_type(t)
                for v in node.values():
                    walk(v)
            elif isinstance(node, (list, tuple)):
                for v in node:
                    walk(v)

        for prog in programs:
            for decl in prog["decls"]:
                if decl["kind"] == "fun_decl" and decl.get("type_params"):
                    continue
                walk(decl)
        for inst in instances.values():
            walk(inst["decl"]["body"])
            for ta in inst["type_args"]:
                self._ensure_type(ta)

    def _ensure_type(self, ty):
        if not isinstance(ty, tuple) or not ty:
            return
        kind = ty[0]
        if kind in ("list", "option"):
            if ty not in self.param_types:
                self.param_types.add(ty)
                self._ensure_type(ty[1])
        elif kind == "result":
            if ty not in self.param_types:
                self.param_types.add(ty)
                self._ensure_type(ty[1])
                self._ensure_type(ty[2])
        elif kind == "tuple":
            if ty not in self.param_types:
                self.param_types.add(ty)
                for e in ty[1]:
                    self._ensure_type(e)
        elif kind == "named":
            if ty[1] not in self.named_needed:
                self.named_needed.add(ty[1])
                spec = self.records.get(ty[1])
                if spec is not None:
                    for f in spec["fields"]:
                        self._ensure_type(f["ty"])
                espec = self.enums.get(ty[1])
                if espec is not None:
                    for payload in espec["variants"].values():
                        for t in payload:
                            self._ensure_type(t)

    def _param_base(self, ty):
        kind = ty[0]
        if kind == "list":
            return f"TitanList_{mangle(ty)}"
        if kind == "option":
            return f"TitanOption_{mangle(ty)}"
        if kind == "result":
            return f"TitanResult_{mangle(ty)}"
        if kind == "tuple":
            return f"TitanTuple_{mangle(ty)}"
        raise AssertionError(ty)

    def _complete_deps(self, ty):
        kind = ty[0]
        deps = []
        if kind == "list":
            return deps
        if kind == "option":
            inner = ty[1]
            if inner[0] in ("named", "option", "result", "tuple"):
                deps.append(inner)
            return deps
        if kind == "result":
            for inner in (ty[1], ty[2]):
                if inner[0] in ("named", "option", "result", "tuple"):
                    deps.append(inner)
            return deps
        if kind == "tuple":
            return [e for e in ty[1]
                    if e[0] in ("named", "option", "result", "tuple")]
        if kind == "named":
            name = ty[1]
            if name in self.records:
                for f in self.records[name]["fields"]:
                    ft = f["ty"]
                    if ft[0] in ("named", "option", "result", "tuple"):
                        deps.append(ft)
            elif name in self.enums:
                for payload in self.enums[name]["variants"].values():
                    for t in payload:
                        if t[0] in ("named", "option", "result", "tuple"):
                            deps.append(t)
            return deps
        return deps

    # -- emission: typedefs and definitions ----------------------------------
    def _emit_fwd_typedefs(self):
        lines = []
        for name in sorted(self.named_needed):
            cn = sanitize(name)
            lines.append(f"typedef struct {cn} {cn};")
        for ty in sorted(self.param_types, key=lambda t: mangle(t)):
            base = self._param_base(ty)
            lines.append(f"typedef struct {base} {base};")
        if lines:
            lines.append("")
        return lines

    def _emit_type_definitions(self):
        all_types = list(self.param_types) + \
            [named(n) for n in self.named_needed]
        order = []
        state = {}

        def visit(ty):
            st = state.get(ty)
            if st == "done":
                return
            if st == "visiting":
                raise TitanError(
                    f"recursive type layout through {type_str(ty)} is not "
                    f"supported by the C backend in TITAN 0.1 "
                    f"(wrap it in a list)")
            state[ty] = "visiting"
            for dep in self._complete_deps(ty):
                visit(dep)
            state[ty] = "done"
            order.append(ty)

        for ty in all_types:
            visit(ty)
        lines = []
        for ty in order:
            lines.extend(self._define_type(ty))
        if lines:
            lines.append("")
        return lines

    def _define_type(self, ty):
        kind = ty[0]
        lines = []
        if kind == "list":
            elem_c = self.c_type(ty[1])
            base = self._param_base(ty)
            lines.append(f"struct {base} {{ {elem_c} *data; "
                         f"int64_t len; int64_t cap; }};")
            return lines
        if kind == "option":
            elem_c = self.c_type(ty[1]) if ty[1] != VOID else "int64_t"
            base = self._param_base(ty)
            lines.append(f"struct {base} {{ bool some; {elem_c} val; }};")
            return lines
        if kind == "result":
            ok_c = self.c_type(ty[1]) if ty[1] != VOID else "int64_t"
            err_c = self.c_type(ty[2]) if ty[2] != VOID else "int64_t"
            base = self._param_base(ty)
            lines.append(f"struct {base} {{ bool ok; {ok_c} val; "
                         f"{err_c} err; }};")
            return lines
        if kind == "tuple":
            base = self._param_base(ty)
            fields = " ".join(f"{self.c_type(et)} a{i};"
                              for i, et in enumerate(ty[1]))
            lines.append(f"struct {base} {{ {fields} }};")
            return lines
        if kind == "named":
            full = ty[1]
            name = sanitize(full)
            if full in self.records:
                lines.append(f"struct {name} {{")
                for f in self.records[full]["fields"]:
                    lines.append(f"    {self.c_type(f['ty'])} {f['name']};")
                lines.append("};")
                return lines
            if full in self.enums:
                variants = self.enums[full]["order"]
                for i, v in enumerate(variants):
                    lines.append(f"enum {{ TitanTag_{name}_{v} = {i} }};")
                lines.append(f"struct {name} {{ int tag; union {{")
                for v in variants:
                    payload = self.enums[full]["variants"][v]
                    if payload:
                        fields = " ".join(
                            f"{self.c_type(t)} a{i};"
                            for i, t in enumerate(payload))
                        lines.append(f"    struct {{ {fields} }} v_{v};")
                    else:
                        lines.append(f"    struct {{ int _empty; }} v_{v};")
                lines.append("} u; };")
                return lines
        return lines

    # -- emission: type helpers ----------------------------------------------
    def _clone_expr(self, expr, ty):
        if ty in (I64, F64, BOOL):
            return expr
        if ty == STR:
            return f"titan_str_dup({expr})"
        return f"titan_clone_{mangle(ty)}({expr})"

    def _eq_expr(self, a, b, ty):
        if ty in (I64, F64, BOOL):
            return f"({a} == {b})"
        if ty == STR:
            return f"(titan_str_cmp({a}, {b}) == 0)"
        return f"titan_eq_{mangle(ty)}({a}, {b})"

    def _fmt_expr(self, expr, ty):
        if ty == I64:
            return f"titan_fmt_i64({expr})"
        if ty == F64:
            return f"titan_fmt_f64({expr})"
        if ty == BOOL:
            return f"titan_fmt_bool({expr})"
        if ty == STR:
            return f"titan_fmt_str({expr})"
        return f"titan_fmt_{mangle(ty)}({expr})"

    def _helper_types(self):
        tys = list(self.param_types)
        tys.extend(named(n) for n in self.named_needed)
        return tys

    def _emit_helper_prototypes(self):
        lines = []
        for ty in sorted(self._helper_types(), key=lambda t: mangle(t)):
            m = mangle(ty)
            ct = self.c_type(ty)
            lines.append(f"static {ct} titan_clone_{m}({ct});")
            lines.append(f"static bool titan_eq_{m}({ct}, {ct});")
            lines.append(f"static char *titan_fmt_{m}({ct});")
        if lines:
            lines.append("")
        return lines

    def _emit_type_helpers(self):
        lines = []
        for ty in sorted(self.param_types, key=lambda t: mangle(t)):
            if ty[0] == "list":
                lines.extend(self._gen_list_ops(ty))
            lines.extend(self._gen_clone(ty))
            lines.extend(self._gen_eq(ty))
            lines.extend(self._gen_fmt(ty))
            if ty[0] in ("option", "result"):
                lines.extend(self._gen_param_ctors(ty))
        for name in sorted(self.named_needed):
            ty = named(name)
            lines.extend(self._gen_clone(ty))
            lines.extend(self._gen_eq(ty))
            lines.extend(self._gen_fmt(ty))
            if name in self.enums:
                lines.extend(self._gen_enum_ctors(name))
        if lines:
            lines.append("")
        return lines

    def _gen_list_ops(self, ty):
        m = mangle(ty)
        base = self._param_base(ty)
        elem_c = self.c_type(ty[1])
        L = []
        L.append(f"static {base} *titan_{m}_new(void) {{")
        L.append(f"    {base} *xs = ({base} *)titan_alloc(sizeof({base}));")
        L.append("    xs->cap = 8; xs->len = 0;")
        L.append(f"    xs->data = ({elem_c} *)titan_alloc("
                 f"xs->cap * sizeof({elem_c}));")
        L.append("    return xs;")
        L.append("}")
        L.append(f"static void titan_{m}_push({base} *xs, {elem_c} v) {{")
        L.append("    if (xs->len >= xs->cap) {")
        L.append("        xs->cap *= 2;")
        L.append(f"        xs->data = ({elem_c} *)titan_realloc("
                 f"xs->data, xs->cap * sizeof({elem_c}));")
        L.append("    }")
        L.append("    xs->data[xs->len++] = v;")
        L.append("}")
        L.append(f"static {base} *titan_{m}_slice({base} *xs, int64_t lo, "
                 f"int64_t hi) {{")
        L.append("    if (lo < 0) lo = 0;")
        L.append("    if (hi < lo) hi = lo;")
        L.append("    if (hi > xs->len) hi = xs->len;")
        L.append(f"    {base} *out = titan_{m}_new();")
        L.append("    for (int64_t i = lo; i < hi; i++)")
        L.append(f"        titan_{m}_push(out, {self._clone_expr('xs->data[i]', ty[1])});")
        L.append("    return out;")
        L.append("}")
        L.append("")
        return L

    def _gen_clone(self, ty):
        m = mangle(ty)
        ct = self.c_type(ty)
        L = [f"static {ct} titan_clone_{m}({ct} v) {{"]
        kind = ty[0]
        if kind == "list":
            base = self._param_base(ty)
            L.append(f"    {base} *out = titan_{m}_new();")
            L.append("    for (int64_t i = 0; i < v->len; i++)")
            L.append(f"        titan_{m}_push(out, "
                     f"{self._clone_expr('v->data[i]', ty[1])});")
            L.append("    return out;")
        elif kind == "option":
            L.append(f"    {ct} out; out.some = v.some;")
            if ty[1] != VOID:
                L.append(f"    out.val = {self._clone_expr('v.val', ty[1])};")
            L.append("    return out;")
        elif kind == "result":
            L.append(f"    {ct} out; out.ok = v.ok;")
            if ty[1] != VOID:
                L.append(f"    out.val = {self._clone_expr('v.val', ty[1])};")
            if ty[2] != VOID:
                L.append(f"    out.err = {self._clone_expr('v.err', ty[2])};")
            L.append("    return out;")
        elif kind == "tuple":
            L.append(f"    {ct} out;")
            for i, et in enumerate(ty[1]):
                L.append(f"    out.a{i} = {self._clone_expr(f'v.a{i}', et)};")
            L.append("    return out;")
        elif kind == "named" and ty[1] in self.records:
            L.append(f"    {ct} out;")
            for f in self.records[ty[1]]["fields"]:
                L.append(f"    out.{f['name']} = "
                         f"{self._clone_expr('v.' + f['name'], f['ty'])};")
            L.append("    return out;")
        elif kind == "named" and ty[1] in self.enums:
            L.append(f"    {ct} out; out.tag = v.tag;")
            L.append("    switch (v.tag) {")
            for vname in self.enums[ty[1]]["order"]:
                payload = self.enums[ty[1]]["variants"][vname]
                L.append(f"    case TitanTag_{sanitize(ty[1])}_{vname}:")
                for i, pt in enumerate(payload):
                    L.append(f"        out.u.v_{vname}.a{i} = "
                             f"{self._clone_expr(f'v.u.v_{vname}.a{i}', pt)};")
                L.append("        break;")
            L.append("    }")
            L.append("    return out;")
        L.append("}")
        L.append("")
        return L

    def _gen_eq(self, ty):
        m = mangle(ty)
        ct = self.c_type(ty)
        L = [f"static bool titan_eq_{m}({ct} a, {ct} b) {{"]
        kind = ty[0]
        if kind == "list":
            L.append("    if (a->len != b->len) return false;")
            L.append("    for (int64_t i = 0; i < a->len; i++)")
            L.append(f"        if (!{self._eq_expr('a->data[i]', 'b->data[i]', ty[1])}) return false;")
            L.append("    return true;")
        elif kind == "option":
            cond = self._eq_expr("a.val", "b.val", ty[1]) \
                if ty[1] != VOID else "true"
            L.append(f"    return a.some == b.some && (!a.some || {cond});")
        elif kind == "result":
            conds = ["a.ok == b.ok"]
            if ty[1] != VOID:
                conds.append(f"(!a.ok || {self._eq_expr('a.val', 'b.val', ty[1])})")
            if ty[2] != VOID:
                conds.append(f"(a.ok || {self._eq_expr('a.err', 'b.err', ty[2])})")
            L.append("    return " + " && ".join(conds) + ";")
        elif kind == "tuple":
            conds = [self._eq_expr(f"a.a{i}", f"b.a{i}", et)
                     for i, et in enumerate(ty[1])]
            L.append("    return " + (" && ".join(conds) if conds else "true") + ";")
        elif kind == "named" and ty[1] in self.records:
            conds = [self._eq_expr(f"a.{f['name']}", f"b.{f['name']}", f["ty"])
                     for f in self.records[ty[1]]["fields"]]
            L.append("    return " + (" && ".join(conds) if conds else "true") + ";")
        elif kind == "named" and ty[1] in self.enums:
            L.append("    if (a.tag != b.tag) return false;")
            L.append("    switch (a.tag) {")
            for vname in self.enums[ty[1]]["order"]:
                payload = self.enums[ty[1]]["variants"][vname]
                L.append(f"    case TitanTag_{sanitize(ty[1])}_{vname}:")
                if payload:
                    conds = [self._eq_expr(f"a.u.v_{vname}.a{i}",
                                           f"b.u.v_{vname}.a{i}", pt)
                             for i, pt in enumerate(payload)]
                    L.append("        return " + " && ".join(conds) + ";")
                else:
                    L.append("        return true;")
            L.append("    }")
            L.append("    return true;")
        L.append("}")
        L.append("")
        return L

    def _gen_fmt(self, ty):
        m = mangle(ty)
        ct = self.c_type(ty)
        L = [f"static char *titan_fmt_{m}({ct} v) {{"]
        L.append("    TitanSB sb; titan_sb_init(&sb);")
        kind = ty[0]
        if kind == "list":
            L.append('    titan_sb_app(&sb, "[");')
            L.append("    for (int64_t i = 0; i < v->len; i++) {")
            L.append('        if (i > 0) titan_sb_app(&sb, ", ");')
            L.append(f"        titan_sb_app(&sb, "
                     f"{self._fmt_expr('v->data[i]', ty[1])});")
            L.append("    }")
            L.append('    titan_sb_app(&sb, "]");')
        elif kind == "option":
            if ty[1] == VOID:
                L.append('    titan_sb_app(&sb, v.some ? "Some(())" : "None");')
            else:
                L.append('    if (v.some) { titan_sb_app(&sb, "Some(");')
                L.append(f"        titan_sb_app(&sb, "
                         f"{self._fmt_expr('v.val', ty[1])});")
                L.append('        titan_sb_app(&sb, ")"); }')
                L.append('    else titan_sb_app(&sb, "None");')
        elif kind == "result":
            L.append('    titan_sb_app(&sb, v.ok ? "Ok(" : "Err(");')
            if ty[1] != VOID:
                L.append(f"    if (v.ok) titan_sb_app(&sb, "
                         f"{self._fmt_expr('v.val', ty[1])});")
            if ty[2] != VOID:
                L.append(f"    if (!v.ok) titan_sb_app(&sb, "
                         f"{self._fmt_expr('v.err', ty[2])});")
            L.append('    titan_sb_app(&sb, ")");')
        elif kind == "tuple":
            L.append('    titan_sb_app(&sb, "(");')
            for i, et in enumerate(ty[1]):
                if i:
                    L.append('    titan_sb_app(&sb, ", ");')
                L.append(f"    titan_sb_app(&sb, "
                         f"{self._fmt_expr(f'v.a{i}', et)});")
            if len(ty[1]) == 1:
                L.append('    titan_sb_app(&sb, ",");')
            L.append('    titan_sb_app(&sb, ")");')
        elif kind == "named" and ty[1] in self.records:
            short = ty[1].rsplit(".", 1)[-1]
            L.append(f'    titan_sb_app(&sb, "{short} {{ ");')
            for i, f in enumerate(self.records[ty[1]]["fields"]):
                if i:
                    L.append('    titan_sb_app(&sb, ", ");')
                L.append(f'    titan_sb_app(&sb, "{f["name"]}: ");')
                L.append(f"    titan_sb_app(&sb, "
                         f"{self._fmt_expr('v.' + f['name'], f['ty'])});")
            L.append('    titan_sb_app(&sb, " }");')
        elif kind == "named" and ty[1] in self.enums:
            short = ty[1].rsplit(".", 1)[-1]
            L.append("    switch (v.tag) {")
            for vname in self.enums[ty[1]]["order"]:
                payload = self.enums[ty[1]]["variants"][vname]
                L.append(f"    case TitanTag_{sanitize(ty[1])}_{vname}:")
                if not payload:
                    L.append(f'        titan_sb_app(&sb, "{short}.{vname}");')
                else:
                    L.append(f'        titan_sb_app(&sb, "{short}.{vname}(");')
                    for i, pt in enumerate(payload):
                        if i:
                            L.append('        titan_sb_app(&sb, ", ");')
                        L.append(f"        titan_sb_app(&sb, "
                                 f"{self._fmt_expr(f'v.u.v_{vname}.a{i}', pt)});")
                    L.append('        titan_sb_app(&sb, ")");')
                L.append("        break;")
            L.append("    }")
        L.append("    return sb.buf;")
        L.append("}")
        L.append("")
        return L

    def _gen_param_ctors(self, ty):
        base = self._param_base(ty)
        ct = self.c_type(ty)
        L = []
        if ty[0] == "option":
            elem_c = self.c_type(ty[1]) if ty[1] != VOID else "int64_t"
            L.append(f"static {ct} {base}_Some({elem_c} v) {{")
            L.append(f"    {ct} m; m.some = true; m.val = v; return m;")
            L.append("}")
            L.append(f"static {ct} {base}_None(void) {{")
            L.append(f"    {ct} m; m.some = false; m.val = ({elem_c}){{0}}; "
                     f"return m;")
            L.append("}")
        elif ty[0] == "result":
            ok_c = self.c_type(ty[1]) if ty[1] != VOID else "int64_t"
            err_c = self.c_type(ty[2]) if ty[2] != VOID else "int64_t"
            L.append(f"static {ct} {base}_Ok({ok_c} v) {{")
            L.append(f"    {ct} m; m.ok = true; m.val = v; m.err = ({err_c}){{0}}; "
                     f"return m;")
            L.append("}")
            L.append(f"static {ct} {base}_Err({err_c} e) {{")
            L.append(f"    {ct} m; m.ok = false; m.val = ({ok_c}){{0}}; "
                     f"m.err = e; return m;")
            L.append("}")
        if L:
            L.append("")
        return L

    def _gen_enum_ctors(self, name):
        cname = sanitize(name)
        L = []
        for vname in self.enums[name]["order"]:
            payload = self.enums[name]["variants"][vname]
            params = ", ".join(f"{self.c_type(t)} a{i}"
                               for i, t in enumerate(payload))
            L.append(f"static {cname} {cname}_{vname}({params or 'void'}) {{")
            L.append(f"    {cname} m; m.tag = TitanTag_{cname}_{vname};")
            for i in range(len(payload)):
                L.append(f"    m.u.v_{vname}.a{i} = a{i};")
            L.append("    return m;")
            L.append("}")
        L.append("")
        return L

    def _gen_list_slice_expr(self, value_expr, ty, lo):
        m = mangle(ty)
        return f"titan_{m}_slice({value_expr}, {lo}, {value_expr}->len)"

    # -- emission: consts, prototypes, wrapper --------------------------------
    def _emit_consts(self):
        lines = []
        for name, (ty, value) in sorted(self.info["consts"].items()):
            ct = self.c_type(ty)
            if ty == STR:
                lit = _c_str_literal(value)
            elif ty == BOOL:
                lit = "true" if value else "false"
            elif ty == F64:
                lit = repr(float(value))
            else:
                lit = f"{value}LL"
            lines.append(f"static const {ct} titan_const_{sanitize(name)} "
                         f"= {lit};")
        if lines:
            lines.append("")
        return lines

    def _param_decl_c(self, p, ty):
        ct = self.c_type(ty)
        if p["mode"] in ("ref", "mutref"):
            return f"{ct} *v_{p['name']}"
        return f"{ct} v_{p['name']}"

    def _emit_prototypes(self):
        lines = []
        for c_name, decl, param_tys, ret in self._fn_list:
            params = ", ".join(self._param_decl_c(p, t)
                               for p, t in zip(decl["params"], param_tys))
            lines.append(f"static {self.c_type(ret)} {c_name}"
                         f"({params or 'void'});")
        if lines:
            lines.append("")
        return lines

    def _emit_main_wrapper(self):
        main_info = None
        for c_name, decl, param_tys, ret in self._fn_list:
            if decl["name"] == self.entry_name:
                main_info = (c_name, ret)
                break
        if main_info is None:
            return ('int main(void) { titan_die("no `main` function"); '
                    'return 1; }\n')
        c_name, ret = main_info
        L = ["int main(int argc, char **argv) {"]
        L.append("    titan_argc = argc; titan_argv = argv;")
        if ret == I64:
            L.append(f"    return (int){c_name}();")
        else:
            L.append(f"    {c_name}();")
            L.append("    return 0;")
        L.append("}")
        return "\n".join(L) + "\n"


def _c_str_literal(s):
    out = ['"']
    for ch in s:
        if ch == '"':
            out.append('\\"')
        elif ch == "\\":
            out.append("\\\\")
        elif ch == "\n":
            out.append("\\n")
        elif ch == "\t":
            out.append("\\t")
        elif ch == "\r":
            out.append("\\r")
        elif ord(ch) < 32:
            out.append(f"\\x{ord(ch):02x}")
        else:
            out.append(ch)
    out.append('"')
    return "".join(out)


from typesys import is_copy

_SEQ_KINDS = ("call", "method", "assign", "record_lit", "list_lit", "match")


class _FnGen:
    """Generates one C function. Buffers body lines so defer frame
    arrays can be prepended once the body is known to use defers."""

    def __init__(self, backend, decl, param_tys, ret_ty):
        self.b = backend
        self.decl = decl
        self.param_tys = param_tys
        self.ret_ty = ret_ty
        self.lines = []
        self.scopes = [{}]
        self.counter = 0
        self.defer_count = 0
        self.ctx_name = None  # set only in defer functions
        self.loop_stack = []  # ("while", cond_label, end_label) | ("for",)

    # -- scaffolding ---------------------------------------------------------
    def error(self, message, node=None):
        if isinstance(node, dict):
            return TitanError(message, node.get("line"), node.get("col"),
                              node.get("file"))
        return TitanError(message)

    def emit(self, line):
        self.lines.append(line)

    def fresh(self, prefix="__t"):
        self.counter += 1
        return f"{prefix}{self.counter}"

    def push_scope(self):
        self.scopes.append({})

    def pop_scope(self):
        self.scopes.pop()

    def declare(self, name, ty, mode="own"):
        self.scopes[-1][name] = (ty, mode)

    def lookup_var(self, name):
        for scope in reversed(self.scopes):
            if name in scope:
                return scope[name]
        return None

    def cast(self, expr, from_ty, to_ty):
        if from_ty is None or to_ty is None or from_ty == to_ty:
            return expr
        if to_ty == F64 and from_ty == I64:
            return f"(double)({expr})"
        return expr

    def generate(self):
        decl = self.decl
        params = decl["params"]
        ret_c = self.b.c_type(self.ret_ty)
        c_name = decl.get("_cname") or self.b._c_fn_name(decl["name"])
        param_strs = []
        for p, t in zip(params, self.param_tys):
            self.declare(p["name"], t, p["mode"])
            param_strs.append(self.b._param_decl_c(p, t))
        if not param_strs:
            param_strs = ["void"]
        header = f"static {ret_c} {c_name}({', '.join(param_strs)}) {{"
        # body
        if decl["body_is_expr"]:
            value = self._seq_expr(decl["body"])
            value = self.cast(value, decl["body"].get("ty"), self.ret_ty)
            if self.ret_ty == VOID:
                self.emit(f"{value};")
            else:
                t = self.fresh("__ret")
                self.emit(f"{ret_c} {t} = {value};")
                self._emit_run_defers()
                self.emit(f"return {t};")
                self._emit_fallthrough(header)
                return self._assemble(header, c_name, ret_c)
            self._emit_run_defers()
            self.emit("}")
            return self._assemble(header, c_name, ret_c, closed=True)
        if self.ret_ty != VOID:
            t = self.fresh("__ret")
            self.emit(f"    {ret_c} {t} = {self._zero_value(self.ret_ty)};")
            self._gen_block(decl["body"], tail_var=t, tail_ty=self.ret_ty)
            self._emit_run_defers()
            self.emit(f"    return {t};")
        else:
            self._gen_block(decl["body"], tail_var=None)
            self._emit_run_defers()
        self._emit_fallthrough(header)
        return self._assemble(header, c_name, ret_c)

    def _assemble(self, header, c_name, ret_c, closed=False):
        lines = [header]
        if self.defer_count:
            lines.append("    TitanDeferFn __defers[256];")
            lines.append("    void *__dctxs[256];")
            lines.append("    int64_t __ndef = 0;")
        lines.extend(self.lines)
        return "\n".join(lines) + "\n"

    def _emit_fallthrough(self, header):
        ret_ty = self.ret_ty
        if ret_ty == VOID:
            self.emit("}")
        elif ret_ty == I64:
            self.emit("    return 0;")
            self.emit("}")
        elif ret_ty == F64:
            self.emit("    return 0.0;")
            self.emit("}")
        elif ret_ty == BOOL:
            self.emit("    return false;")
            self.emit("}")
        elif ret_ty == STR:
            self.emit('    return "";')
            self.emit("}")
        else:
            zero = self._zero_value(ret_ty)
            self.emit(f"    return {zero};")
            self.emit("}")

    def _zero_value(self, ty):
        if ty == I64:
            return "0"
        if ty == F64:
            return "0.0"
        if ty == BOOL:
            return "false"
        if ty == STR:
            return '""'
        return f"(({self.b.c_type(ty)}){{0}})"

    def _emit_run_defers(self):
        if not self.defer_count:
            return
        self.emit("    titan_run_defers(__defers, __dctxs, __ndef);")

    # -- statements ------------------------------------------------------------
    def gen_stmt(self, node):
        kind = node["kind"]
        handler = getattr(self, f"gen_stmt_{kind}", None)
        if handler is None:
            raise self.error(f"C backend: unsupported statement {kind!r}", node)
        return handler(node)

    def _gen_block(self, node, tail_var=None, tail_ty=None):
        self.push_scope()
        body = node["body"]
        for i, stmt in enumerate(body):
            is_last = i == len(body) - 1
            if tail_var is not None and is_last \
                    and stmt["kind"] in ("exprstmt", "if"):
                snode = stmt["value"] if stmt["kind"] == "exprstmt" else stmt
                value = self._seq_expr(snode)
                value = self.cast(value, snode.get("ty"), tail_ty)
                self.emit(f"    {tail_var} = {value};")
            else:
                self.gen_stmt(stmt)
        self.pop_scope()

    def gen_stmt_block(self, node):
        self._gen_block(node)

    def gen_stmt_let(self, node):
        ty = node.get("declared_ty") or node["init"].get("ty")
        names = node.get("names")
        if names:
            value = self._seq_expr(node["init"])
            tt = self.fresh("__tup")
            self.emit(f"    {self.b.c_type(ty)} {tt} = {value};")
            for j, nm in enumerate(names):
                ety = ty[1][j]
                self.declare(nm, ety, "mut" if node["mutable"] else "own")
                mode_suffix = " *" if node["mutable"] else ""
                self.emit(f"    {self.b.c_type(ety)} v_{nm} = {tt}.a{j};")
            return
        value = self.gen_expr(node["init"])
        value = self.cast(value, node["init"].get("ty"), ty)
        self.declare(node["name"], ty, "mut" if node["mutable"] else "own")
        self.emit(f"    {self.b.c_type(ty)} v_{node['name']} = {value};")

    def gen_stmt_exprstmt(self, node):
        expr = self.gen_expr(node["value"])
        kind = node["value"]["kind"]
        if kind in ("assign", "match", "record_lit", "list_lit"):
            return  # generator already emitted the effect lines
        if expr == "((int64_t)0)":
            return  # side effect already emitted (push/print/exit)
        self.emit(f"    ({expr});")

    def gen_stmt_return(self, node):
        if node["value"] is None:
            self._emit_run_defers()
            self.emit("    return;")
            return
        value = self._seq_expr(node["value"])
        value = self.cast(value, node["value"].get("ty"), self.ret_ty)
        if self.ret_ty == VOID:
            self.emit(f"    ({value});")
            self._emit_run_defers()
            self.emit("    return;")
            return
        t = self.fresh("__ret")
        self.emit(f"    {self.b.c_type(self.ret_ty)} {t} = {value};")
        self._emit_run_defers()
        self.emit(f"    return {t};")

    def gen_stmt_break(self, node):
        for ctx in reversed(self.loop_stack):
            if ctx[0] == "while":
                self.emit(f"    goto {ctx[2]};")
                return
            break
        self.emit("    break;")

    def gen_stmt_continue(self, node):
        for ctx in reversed(self.loop_stack):
            if ctx[0] == "while":
                self.emit(f"    goto {ctx[1]};")
                return
            break
        self.emit("    continue;")

    def gen_stmt_defer(self, node):
        self._gen_defer_stmt(node)

    def gen_stmt_if(self, node):
        self._gen_if(node, tail_var=None)

    def _gen_if(self, node, tail_var, tail_ty=None):
        cond = self._seq_expr(node["cond"])
        self.emit(f"    if ({cond}) {{")
        self._gen_block(node["then"], tail_var=tail_var, tail_ty=tail_ty)
        other = node["otherwise"]
        if other is not None:
            self.emit("    } else {")
            if other["kind"] == "if":
                # nested if as else-branch statement: gen with its own
                # block-less handling via a synthetic single-stmt block
                self.push_scope()
                self._gen_if(other, tail_var, tail_ty)
                self.pop_scope()
            else:
                self._gen_block(other, tail_var=tail_var, tail_ty=tail_ty)
            self.emit("    }")
        else:
            self.emit("    }")

    def gen_stmt_while(self, node):
        cond_label = self.fresh("__wcond")
        end_label = self.fresh("__wend")
        self.loop_stack.append(("while", cond_label, end_label))
        self.emit(f"    goto {cond_label};")
        self.emit(f"    {cond_label}:;")
        cond = self._seq_expr(node["cond"])
        self.emit(f"    if (!({cond})) goto {end_label};")
        self._gen_block(node["body"])
        self.emit(f"    goto {cond_label};")
        self.emit(f"    {end_label}:;")
        self.loop_stack.pop()

    def gen_stmt_for(self, node):
        self.loop_stack.append(("for",))
        try:
            self._gen_for_inner(node)
        finally:
            self.loop_stack.pop()

    def _gen_for_inner(self, node):
        it_node = node["iter"]
        it_ty = it_node.get("ty")
        self.push_scope()
        if it_ty is not None and it_ty[0] == "range":
            lo = self._seq_expr(it_node["start"]) \
                if it_node.get("start") is not None else "0"
            hi = self._seq_expr(it_node["end"]) \
                if it_node.get("end") is not None else "0"
            self.emit(f"    for (int64_t v_{node['var']} = {lo}; "
                      f"v_{node['var']} {'<=' if it_node['inclusive'] else '<'} {hi}; "
                      f"v_{node['var']}++) {{")
            self.declare(node["var"], I64, "own")
            self._gen_block_body(node["body"])
        elif it_ty == STR:
            cont = self._seq_expr(it_node)
            t = self.fresh("__str")
            self.emit(f"    const char *{t} = {cont};")
            self.emit(f"    for (int64_t __fi = 0; "
                      f"__fi < titan_str_len({t}); __fi++) {{")
            self.emit(f"    const char *v_{node['var']} = "
                      f"titan_str_at({t}, __fi);")
            self.declare(node["var"], STR, "own")
            self._gen_block_body(node["body"])
        else:
            cont = self._seq_expr(it_node)
            t = self.fresh("__xs")
            elem_ty = it_ty[1] if it_ty and it_ty[0] == "list" else I64
            self.emit(f"    {self.b.c_type(it_ty)} {t} = {cont};")
            self.emit(f"    for (int64_t __fi = 0; __fi < {t}->len; __fi++) {{")
            self.emit(f"    {self.b.c_type(elem_ty)} v_{node['var']} = "
                      f"{t}->data[__fi];")
            self.declare(node["var"], elem_ty, "own")
            self._gen_block_body(node["body"])
        self.pop_scope()
        self.emit("    }")

    def _gen_block_body(self, block_node):
        # body statements without an extra scope (loop var already declared)
        body = block_node["body"]
        for stmt in body:
            self.gen_stmt(stmt)

    # -- expressions -----------------------------------------------------------
    def _seq_expr(self, node):
        kind = node["kind"]
        if kind == "call":
            return self._gen_call(node)
        if kind == "method":
            return self._gen_method_call(node)
        if kind == "assign":
            return self._gen_assign(node)
        if kind == "match":
            return self._gen_match(node)
        if kind == "ctor_shorthand":
            return self._gen_ctor_shorthand(node)
        if kind == "record_lit":
            return self._gen_record_lit(node)
        if kind == "list_lit":
            return self._gen_list_lit(node)
        if kind == "block":
            t = self.fresh("__blk")
            ty = node.get("ty")
            self.emit(f"    {self.b.c_type(ty)} {t} = "
                      f"{self._zero_value(ty)};")
            self._gen_block(node, tail_var=t, tail_ty=ty)
            return t
        if kind == "if":
            t = self.fresh("__if")
            ty = node.get("ty")
            self.emit(f"    {self.b.c_type(ty)} {t} = "
                      f"{self._zero_value(ty)};")
            self._gen_if(node, tail_var=t, tail_ty=ty)
            return t
        return self.gen_expr(node)

    def gen_expr(self, node):
        kind = node["kind"]
        handler = getattr(self, f"gen_{kind}", None)
        if handler is None:
            raise self.error(f"C backend: unsupported expression {kind!r}",
                             node)
        return handler(node)

    def gen_int(self, node):
        return f"{node['value']}LL"

    def gen_float(self, node):
        return repr(float(node["value"]))

    def gen_bool(self, node):
        return "true" if node["value"] else "false"

    def gen_unit(self, node):
        return "((int64_t)0)"

    def gen_str(self, node):
        parts = node["parts"]
        if all(k == "lit" for k, _v in parts):
            return _c_str_literal("".join(v for _k, v in parts))
        sb = self.fresh("__sb")
        self.emit(f"    TitanSB {sb}; titan_sb_init(&{sb});")
        for k, v in parts:
            if k == "lit":
                if v:
                    self.emit(f"    titan_sb_app(&{sb}, "
                              f"{_c_str_literal(v)});")
            else:
                e = self._seq_expr(v)
                fmt = self.b._fmt_expr(e, v.get("ty"))
                self.emit(f"    titan_sb_app(&{sb}, {fmt});")
        return f"{sb}.buf"

    def gen_name(self, node):
        resolved = node.get("resolved") or {}
        kind_r = resolved.get("kind")
        if kind_r == "const":
            return f"titan_const_{sanitize(resolved['name'])}"
        if kind_r == "typename":
            raise self.error("type used as a value", node)
        if kind_r == "ctor":
            enum_name = resolved["enum"]
            variant = resolved["variant"]
            cn = sanitize(enum_name)
            self.b.named_needed.add(enum_name)
            return f"{cn}_{variant}()"
        if kind_r == "builtin":
            raise self.error(f"builtin {resolved['name']!r} used as a value "
                             f"(not supported in TITAN 0.1)", node)
        info = self.lookup_var(node["name"])
        if info is not None:
            ty, mode = info
            if mode in ("ref", "mutref"):
                return f"(*v_{node['name']})"
            return f"v_{node['name']}"
        raise self.error(f"unknown variable {node['name']!r}", node)

    def gen_tuple(self, node):
        ty = node["ty"]
        m = mangle(ty)
        fields = ", ".join(
            self.cast(self._seq_expr(e), e.get("ty"), et)
            for e, et in zip(node["elements"], ty[1]))
        return f"((TitanTuple_{m}){{ {fields} }})"

    def gen_list_lit(self, node):
        return self._gen_list_lit(node)

    def gen_list(self, node):
        return self._gen_list_lit(node)

    def _gen_list_lit(self, node):
        ty = node.get("ty") or ("list", node.get("elem_ty") or I64)
        m = mangle(ty)
        t = self.fresh("__lst")
        self.emit(f"    TitanList_{m} *{t} = titan_{m}_new();")
        for e in node["elements"]:
            v = self._seq_expr(e)
            v = self.cast(v, e.get("ty"), ty[1])
            self.emit(f"    titan_{m}_push({t}, {v});")
        return t

    def gen_unary(self, node):
        v = self.gen_expr(node["operand"])
        if node["op"] == "-":
            return f"(-{v})"
        return f"(!{v})"

    def gen_binary(self, node):
        op = node["op"]
        if op in ("&&", "||"):
            left = self.gen_expr(node["left"])
            cond = f"({left} {op} {self.gen_expr(node['right'])})"
            return cond
        lt = node["left"].get("ty")
        rt = node["right"].get("ty")
        left = self.gen_expr(node["left"])
        right = self.gen_expr(node["right"])
        if op == "+" and lt == STR and rt == STR:
            return f"titan_str_concat({left}, {right})"
        if op in ("==", "!=") and lt is not None and lt != I64 \
                and lt != BOOL and lt != F64 and lt != STR:
            eq = self.b._eq_expr(left, right, lt)
            return eq if op == "==" else f"(!{eq})"
        if op in ("<", "<=", ">", ">=") and lt == STR:
            return f"(titan_str_cmp({left}, {right}) {op} 0)"
        return f"({left} {op} {right})"

    def gen_range(self, node):
        raise self.error("a range used as a value (only allowed in "
                         "for loops and slicing)", node)

    def gen_field(self, node):
        resolved = node.get("resolved") or {}
        kind_r = resolved.get("kind")
        if kind_r == "const":
            return f"titan_const_{sanitize(resolved['name'])}"
        if kind_r == "ctor":
            enum_name = resolved["enum"]
            variant = resolved["variant"]
            cn = sanitize(enum_name)
            self.b.named_needed.add(enum_name)
            return f"{cn}_{variant}()"
        if kind_r == "ctorref":
            enum_name = resolved["enum"]
            variant = resolved["variant"]
            cn = sanitize(enum_name)
            return (enum_name, variant, cn)
        if kind_r == "typename":
            raise self.error("type used as a value", node)
        recv = self._seq_expr(node["receiver"])
        rty = node["receiver"].get("ty")
        if rty is not None and rty[0] == "tuple":
            return f"{recv}.a{node['name']}"
        return f"{recv}.{node['name']}"

    def gen_index(self, node):
        cont = self._seq_expr(node["container"])
        cty = node["container"].get("ty")
        idx_node = node["index"]
        if idx_node["kind"] == "range":
            lo = self._range_bound(idx_node.get("start"), cont, cty,
                                   is_end=False, inclusive=False)
            hi = self._range_bound(idx_node.get("end"), cont, cty,
                                   is_end=True,
                                   inclusive=idx_node["inclusive"])
            if cty == STR:
                return f"titan_str_slice({cont}, {lo}, {hi})"
            m = mangle(("list", cty[1]))
            return f"titan_{m}_slice({cont}, {lo}, {hi})"
        idx = self.gen_expr(idx_node)
        if cty == STR:
            return f"titan_str_at({cont}, {idx})"
        self.emit(f"    titan_check_index({idx}, {cont}->len);")
        return f"{cont}->data[{idx}]"

    def _range_bound(self, bound_node, cont, cty, is_end, inclusive):
        if is_end:
            if bound_node is None:
                if cty == STR:
                    return f"titan_str_len({cont})"
                return f"({cont}->len)"
            hi = self.gen_expr(bound_node)
            return f"({hi} + 1)" if inclusive else hi
        if bound_node is None:
            return "0"
        return self.gen_expr(bound_node)

    def gen_block_expr(self, node):
        return self._seq_expr(node)

    def gen_if_expr(self, node):
        return self._seq_expr(node)

    def gen_match_expr(self, node):
        return self._seq_expr(node)

    def gen_match(self, node):
        return self._seq_expr(node)

    def gen_record_ctor(self, node):
        return self.gen_expr(node["lit"])

    def _gen_record_lit(self, node):
        tname = node["type_name"]
        spec = self.b.records[tname]
        provided = dict(node["fields"])
        t = self.fresh("__rec")
        cn = sanitize(tname)
        self.emit(f"    {cn} {t};")
        for f in spec["fields"]:
            if f["name"] in provided:
                expr = provided[f["name"]]
                v = self._seq_expr(expr)
                v = self.cast(v, expr.get("ty"), f["ty"])
                self.emit(f"    {t}.{f['name']} = {v};")
            elif f["default"] is not None:
                self.emit(f"    {t}.{f['name']} = "
                          f"{self.gen_expr(f['default'])};")
            else:
                self.emit(f"    {t}.{f['name']} = {self._zero_value(f['ty'])};")
        return t

    def gen_record_lit(self, node):
        return self._gen_record_lit(node)

    def _gen_ctor_shorthand(self, node):
        resolved = node.get("resolved") or {}
        enum_name = resolved["enum"]
        variant = resolved["variant"]
        cn = sanitize(enum_name)
        args = ", ".join(self._seq_expr(a) for a in node["args"])
        return f"{cn}_{variant}({args})"

    def gen_ctor_shorthand(self, node):
        return self._gen_ctor_shorthand(node)

    def _gen_assign(self, node):
        op = node["op"]
        target = node["target"]
        if op == "=":
            value = self._seq_expr(node["value"])
        else:
            current = self._gen_lvalue(target)
            rhs = self._seq_expr(node["value"])
            base = op[0]
            if base == "/" and target.get("ty") == I64 \
                    and node["value"].get("ty") == I64:
                value = f"({current} / {rhs})"
            elif base == "%" and target.get("ty") == I64 \
                    and node["value"].get("ty") == I64:
                value = f"({current} % {rhs})"
            elif base == "+" and target.get("ty") == STR:
                value = f"titan_str_concat({current}, {rhs})"
            else:
                value = f"({current} {base} {rhs})"
        lval = self._gen_lvalue(target)
        self.emit(f"    {lval} = {value};")
        vty = node["value"].get("ty")
        if vty == I64 or vty == F64 or vty == BOOL or vty == STR:
            return value
        return value

    def _gen_lvalue(self, target):
        kind = target["kind"]
        if kind == "name":
            info = self.lookup_var(target["name"])
            if info is None:
                raise self.error("assignment to unknown variable", target)
            ty, mode = info
            if mode in ("ref", "mutref"):
                return f"(*v_{target['name']})"
            return f"v_{target['name']}"
        if kind == "field":
            recv = self.gen_expr(target["receiver"])
            return f"{recv}.{target['name']}"
        if kind == "index":
            cont = self.gen_expr(target["container"])
            idx = self.gen_expr(target["index"])
            self.emit(f"    titan_check_index({idx}, {cont}->len);")
            return f"{cont}->data[{idx}]"
        raise self.error("invalid assignment target", target)

    def _gen_call(self, node):
        resolved = node.get("resolved") or {}
        kind_r = resolved.get("kind")
        if kind_r == "ctor":
            enum_name = resolved["enum"]
            variant = resolved["variant"]
            cn = sanitize(enum_name)
            self.b.named_needed.add(enum_name)
            args = ", ".join(self._seq_expr(a) for a in node["args"])
            return f"{cn}_{variant}({args})"
        if kind_r == "builtin":
            return self._gen_builtin(node, resolved["name"])
        if kind_r == "fn":
            c_name = self.b.instance_c_name(node)
            decl = self.b.fns[resolved.get("name", "")]
            return self._gen_fn_call(node, c_name, decl)
        func = self.gen_expr(node["func"])
        raise self.error("calling a function value is not supported by "
                         "the C backend in TITAN 0.1", node)

    def _gen_fn_call(self, node, c_name, decl):
        args = node["args"]
        param_tys = node.get("param_tys") or \
            [p["ty"] for p in decl["params"]]
        emitted = []
        for i, (p, a, pty) in enumerate(zip(decl["params"], args, param_tys)):
            if p["mode"] in ("ref", "mutref"):
                if a["kind"] == "name":
                    info = self.lookup_var(a["name"])
                    if info is not None and info[1] in ("ref", "mutref"):
                        emitted.append(f"v_{a['name']}")
                    else:
                        emitted.append(f"&v_{a['name']}")
                else:
                    emitted.append(self._address_temp(a, pty))
            else:
                v = self._seq_expr(a)
                v = self.cast(v, a.get("ty"), pty)
                emitted.append(v)
        # Defaults for missing trailing args: evaluate the declared
        # default expression text (literals/consts in 0.1).
        for j, p in enumerate(decl["params"][len(emitted):], start=len(emitted)):
            if p["default"] is not None:
                dv = self.gen_expr(p["default"])
                dv = self.cast(dv, p["default"].get("ty"),
                               param_tys[j] if j < len(param_tys) else p["ty"])
                emitted.append(dv)
            else:
                emitted.append(self._zero_value(p["ty"] or I64))
        return f"{c_name}({', '.join(emitted)})"

    def _address_temp(self, expr_node, ty):
        t = self.fresh("__tmp")
        v = self._seq_expr(expr_node)
        self.emit(f"    {self.b.c_type(ty)} {t} = {v};")
        return f"&{t}"

    def _gen_builtin(self, node, name):
        args = node["args"]
        if name == "print":
            e = self._seq_expr(args[0])
            fmt = self.b._fmt_expr(e, args[0].get("ty"))
            self.emit(f"    printf(\"%s\\n\", {fmt});")
            return "((int64_t)0)"
        if name == "len":
            a = args[0]
            e = self._seq_expr(a)
            aty = a.get("ty")
            if aty == STR:
                return f"titan_str_len({e})"
            return f"({e}->len)"
        if name == "args":
            t = self.fresh("__args")
            m = mangle(("list", STR))
            self.emit(f"    TitanList_{m} *{t} = titan_{m}_new();")
            self.emit("    for (int64_t __ai = 1; __ai < titan_argc; __ai++)")
            self.emit(f"        titan_{m}_push({t}, titan_argv[__ai]);")
            return t
        if name == "exit":
            e = self._seq_expr(args[0])
            self.emit(f"    exit((int)({e}));")
            return "((int64_t)0)"
        raise self.error(f"unknown builtin {name!r}", node)

    def _gen_method_call(self, node):
        resolved = node.get("resolved") or {}
        if resolved.get("kind") == "ctor":
            enum_name = resolved["enum"]
            variant = resolved["variant"]
            cn = sanitize(enum_name)
            args = ", ".join(self._seq_expr(a) for a in node["args"])
            return f"{cn}_{variant}({args})"
        if resolved.get("kind") == "typename":
            raise self.error("type used as a value", node)
        if resolved.get("kind") == "method" and resolved.get("typename"):
            c_name = self.b.instance_c_name(node)
            decl = self.b.fns[resolved["fn"]]
            return self._gen_fn_call(node, c_name, decl)
        # instance method on a value
        recv_node = node["receiver"]
        recv_ty = recv_node.get("ty")
        name = node["name"]
        args = node["args"]
        if name == "clone" and recv_ty is not None:
            recv = self._seq_expr(recv_node)
            return self.b._clone_expr(recv, recv_ty)
        if recv_ty is not None and recv_ty[0] == "named" \
                and recv_ty[1] in self.b.enums:
            enum_name = recv_ty[1]
            cn = sanitize(enum_name)
            arg_strs = ", ".join(self._seq_expr(a) for a in args)
            return f"{cn}_{name}({arg_strs})"
        if recv_ty is not None and recv_ty[0] == "named" \
                and recv_ty[1] in self.b.records:
            # receiver temp first (address needs a stable lvalue)
            recv = self._seq_expr(recv_node)
            res = node.get("resolved") or {}
            full = f"{recv_ty[1]}.{name}"
            if full in self.b.fns:
                decl = self.b.fns[full]
                c_name = self.b.instance_c_name(node)
                emitted = []
                rty = recv_ty
                self_t = self.fresh("__self")
                self.emit(f"    {self.b.c_type(rty)} {self_t} = {recv};")
                first_mode = decl["params"][0]["mode"] \
                    if decl["params"] else "own"
                if first_mode in ("ref", "mutref"):
                    if recv_node["kind"] == "name":
                        emit_self = f"&v_{recv_node['name']}"
                        emitted.append(emit_self)
                    else:
                        emitted.append(f"&{self_t}")
                else:
                    emitted.append(self_t)
                for a in args:
                    emitted.append(self._seq_expr(a))
                return f"{c_name}({', '.join(emitted)})"
            # builtin methods on records (clone handled below)
        return self._gen_builtin_method(node, recv_node, recv_ty, name, args)

    def _gen_builtin_method(self, node, recv_node, recv_ty, name, args):
        recv = self._seq_expr(recv_node)
        if name == "clone" and recv_ty is not None:
            return self.b._clone_expr(recv, recv_ty)
        if recv_ty == STR:
            if name == "len":
                return f"titan_str_len({recv})"
            if name == "is_empty":
                return f"(titan_str_len({recv}) == 0)"
            if name == "upper":
                return f"titan_str_upper({recv})"
            if name == "lower":
                return f"titan_str_lower({recv})"
            if name == "trim":
                return f"titan_str_trim({recv})"
            if name == "chars":
                t = self.fresh("__chars")
                m = mangle(("list", STR))
                self.emit(f"    TitanList_{m} *{t} = titan_{m}_new();")
                self.emit(f"    for (int64_t __ci = 0; "
                          f"__ci < titan_str_len({recv}); __ci++)")
                self.emit(f"        titan_{m}_push({t}, "
                          f"titan_str_at({recv}, __ci));")
                return t
        if recv_ty is not None and recv_ty[0] == "list":
            m = mangle(recv_ty)
            base = self.b._param_base(recv_ty)
            if name == "len":
                return f"({recv}->len)"
            if name == "is_empty":
                return f"({recv}->len == 0)"
            if name == "push":
                v = self._seq_expr(args[0])
                v = self.cast(v, args[0].get("ty"), recv_ty[1])
                self.emit(f"    titan_{m}_push({recv}, {v});")
                return "((int64_t)0)"
            if name == "pop":
                t = self.fresh("__pop")
                elem_m = mangle(("option", recv_ty[1]))
                self.emit(f"    TitanOption_{elem_m} {t};")
                self.emit(f"    if ({recv}->len == 0) "
                          f"{{ {t} = TitanOption_{elem_m}_None(); }}")
                self.emit(f"    else {{ {t} = TitanOption_{elem_m}_Some("
                          f"{recv}->data[--{recv}->len]); }}")
                return t
            if name == "get":
                i = self._seq_expr(args[0])
                t = self.fresh("__get")
                elem_m = mangle(("option", recv_ty[1]))
                self.emit(f"    TitanOption_{elem_m} {t};")
                self.emit(f"    if ({i} >= 0 && {i} < {recv}->len) "
                          f"{{ {t} = TitanOption_{elem_m}_Some("
                          f"{recv}->data[{i}]); }}")
                self.emit(f"    else {{ {t} = TitanOption_{elem_m}_None(); }}")
                return t
        if recv_ty is not None and recv_ty[0] == "option":
            m = mangle(recv_ty)
            base = self.b._param_base(recv_ty)
            if name == "unwrap_or":
                d = self._seq_expr(args[0])
                d = self.cast(d, args[0].get("ty"), recv_ty[1])
                return f"({recv}.some ? {recv}.val : {d})"
            if name == "is_some":
                return f"({recv}.some)"
            if name == "is_none":
                return f"(!{recv}.some)"
        if recv_ty is not None and recv_ty[0] == "result":
            if name == "unwrap_or":
                d = self._seq_expr(args[0])
                d = self.cast(d, args[0].get("ty"), recv_ty[1])
                return f"({recv}.ok ? {recv}.val : {d})"
            if name == "is_ok":
                return f"({recv}.ok)"
            if name == "is_err":
                return f"(!{recv}.ok)"
        raise self.error(
            f"C backend: unsupported method {name!r} on "
            f"{type_str(recv_ty) if recv_ty else '?'}", node)

    def gen_method(self, node):
        return self._gen_method_call(node)

    def gen_call(self, node):
        return self._gen_call(node)

    def gen_assign(self, node):
        return self._gen_assign(node)


    # -- match ---------------------------------------------------------------
    def _gen_match(self, node):
        ty = node.get("ty") or VOID
        scrut_ty = node.get("scrut_ty") or ty
        scrut = self._seq_expr(node["scrut"])
        t = self.fresh("__m")
        self.emit(f"    {self.b.c_type(scrut_ty)} {t} = {scrut};")
        result_var = None
        if ty != VOID:
            result_var = self.fresh("__mr")
            self.emit(f"    {self.b.c_type(ty)} {result_var} = "
                      f"{self._zero_value(ty)};")
        done_label = self.fresh("__mdone")
        for arm in node["arms"]:
            cond, bindings = self._pattern_condition_and_bindings(
                arm["pattern"], scrut_ty, t)
            next_label = self.fresh("__mnext")
            self.push_scope()
            self.emit(f"    if ({cond}) {{")
            for bname, bty, bexpr in bindings:
                self.declare(bname, bty, "own")
                self.emit(f"    {self.b.c_type(bty)} v_{bname} = {bexpr};")
            if arm.get("guard") is not None:
                g = self._seq_expr(arm["guard"])
                self.emit(f"    if ({g}) {{")
                self._gen_arm_body(arm, ty, result_var)
                self.emit("    } else {")
                self.emit(f"        goto {next_label};")
                self.emit("    }")
            else:
                self._gen_arm_body(arm, ty, result_var)
            self.emit(f"    goto {done_label};")
            self.emit("    }")
            self.emit(f"    {next_label}:;")
            self.pop_scope()
        self.emit('    titan_die("non-exhaustive match");')
        self.emit(f"    {done_label}:;")
        return result_var if result_var is not None else "((int64_t)0)"

    def _gen_arm_body(self, arm, result_ty, result_var):
        body = arm["body"]
        if body["kind"] == "block":
            for stmt in body["body"]:
                self.gen_stmt(stmt)
            return
        bnode = body["value"] if body["kind"] == "exprstmt" else body
        v = self._seq_expr(bnode)
        if result_ty != VOID and result_var is not None:
            v = self.cast(v, bnode.get("ty"), result_ty)
            self.emit(f"    {result_var} = {v};")
        else:
            self.emit(f"    ({v});")

    def _pattern_condition_and_bindings(self, pat, ty, value_expr):
        kind = pat["kind"]
        if kind == "wildcard":
            return "true", []
        if kind == "binding":
            return "true", [(pat["name"], ty or I64, value_expr)]
        if kind in ("int", "float", "str", "bool"):
            val = pat["value"]
            if isinstance(val, bool):
                lit = "true" if val else "false"
            elif isinstance(val, str):
                lit = _c_str_literal(val)
            elif isinstance(val, float):
                lit = repr(val)
            else:
                lit = f"{val}LL"
            if ty == STR:
                cond = f"titan_str_cmp({value_expr}, {lit}) == 0"
            else:
                cond = f"{value_expr} == {lit}"
            return cond, []
        if kind == "tuple":
            elem_tys = ty[1] if ty is not None and ty[0] == "tuple" else None
            conds, binds = [], []
            for i, sub in enumerate(pat["patterns"]):
                et = elem_tys[i] if elem_tys else I64
                c, bs = self._pattern_condition_and_bindings(
                    sub, et, f"{value_expr}.a{i}")
                if c != "true":
                    conds.append(c)
                binds.extend(bs)
            return (" && ".join(conds) if conds else "true"), binds
        if kind == "list":
            pats = pat["patterns"]
            rest = pat.get("rest")
            conds = []
            if rest is None:
                conds.append(f"{value_expr}->len == {len(pats)}")
            else:
                conds.append(f"{value_expr}->len >= {len(pats)}")
            elem_ty = ty[1] if ty is not None and ty[0] == "list" else I64
            binds = []
            for i, sub in enumerate(pats):
                c, bs = self._pattern_condition_and_bindings(
                    sub, elem_ty, f"{value_expr}->data[{i}]")
                if c != "true":
                    conds.append(c)
                binds.extend(bs)
            if rest is not None:
                binds.append((rest, ty, self.b._gen_list_slice_expr(
                    value_expr, ty, len(pats))))
            return " && ".join(conds), binds
        if kind == "record":
            conds, binds = [], []
            spec = self.b.records.get(pat.get("type") or "")
            field_tys = {f["name"]: f["ty"] for f in spec["fields"]} \
                if spec else {}
            for fname, fpat in pat["fields"]:
                c, bs = self._pattern_condition_and_bindings(
                    fpat, field_tys.get(fname) or I64, f"{value_expr}.{fname}")
                if c != "true":
                    conds.append(c)
                binds.extend(bs)
            return (" && ".join(conds) if conds else "true"), binds
        if kind in ("ctor", "enum"):
            variant = pat["variant"]
            payloads = pat.get("patterns") or []
            conds, binds = [], []
            if ty is not None and ty[0] == "option":
                if variant == "Some":
                    conds.append(f"{value_expr}.some")
                    payload_tys = [ty[1]]
                else:
                    conds.append(f"!{value_expr}.some")
                    payload_tys = []
            elif ty is not None and ty[0] == "result":
                if variant == "Ok":
                    conds.append(f"{value_expr}.ok")
                    payload_tys = [ty[1]]
                else:
                    conds.append(f"!{value_expr}.ok")
                    payload_tys = [ty[2]]
                if ty[1] == VOID:
                    payload_tys = []
            elif ty is not None and ty[0] == "named" \
                    and ty[1] in self.b.enums:
                cn = sanitize(ty[1])
                conds.append(f"{value_expr}.tag == TitanTag_{cn}_{variant}")
                payload_tys = self.b.enums[ty[1]]["variants"].get(variant, [])
            else:
                payload_tys = []
            for i, sub in enumerate(payloads):
                pt = payload_tys[i] if i < len(payload_tys) else I64
                if ty is not None and ty[0] == "option":
                    access = f"{value_expr}.val"
                elif ty is not None and ty[0] == "result":
                    access = f"{value_expr}.val" if variant == "Ok" \
                        else f"{value_expr}.err"
                elif ty is not None and ty[0] == "named":
                    access = f"{value_expr}.u.v_{variant}.a{i}"
                else:
                    access = value_expr
                c, bs = self._pattern_condition_and_bindings(sub, pt, access)
                if c != "true":
                    conds.append(c)
                binds.extend(bs)
            return (" && ".join(conds) if conds else "true"), binds
        return "true", []

    # -- defer ---------------------------------------------------------------
    def _gen_defer_stmt(self, node):
        expr = node["value"]
        if expr["kind"] == "call":
            resolved = expr.get("resolved") or {}
            if resolved.get("kind") == "builtin":
                if resolved.get("name") == "print":
                    self._make_defer_print_site(expr)
                    return
                raise self.error("`defer len(...)` / `defer exit(...)` are "
                                 "not supported; defer a call with side "
                                 "effects or a plain function", node)
            fname = self._infer_callee_name(expr)
            decl = self.b.fns.get(fname) if fname else None
            if decl is not None and decl.get("type_params"):
                raise self.error("cannot defer a generic function", node)
            captures = []
            for arg, p in zip(expr["args"], decl["params"] if decl else []):
                if arg["kind"] == "name":
                    info = self.lookup_var(arg["name"])
                    if info is not None:
                        captures.append((arg["name"], info[0], info[1]))
            self._make_defer_site(fname, expr, captures)
        elif expr["kind"] == "method":
            raise self.error("`defer x.m()` is not supported in TITAN 0.1; "
                             "rewrite as a free function", node)
        elif expr["kind"] == "assign":
            raise self.error("`defer x = 1` is not supported in TITAN 0.1",
                             node)
        else:
            # side-effect-free expression: defer is a no-op (still checked)
            return



    def _make_defer_print_site(self, expr):
        """defer print(x): capture every local name used in x by
        pointer; the deferred body evaluates x from the captures
        (literals and plain names only in TITAN 0.1)."""
        arg = expr["args"][0]
        captures = []
        seen = set()

        def walk(n):
            if isinstance(n, dict):
                if n.get("kind") == "name":
                    nm = n["name"]
                    info = self.lookup_var(nm)
                    if info is not None and nm not in seen:
                        seen.add(nm)
                        captures.append((nm, info[0], info[1]))
                for v in n.values():
                    walk(v)
            elif isinstance(n, (list, tuple)):
                for v in n:
                    walk(v)

        walk(arg)
        idx = len(self.b.defer_sites)
        base = self.fresh("__defctx")
        site_name = f"__titan_defer_{idx}_{base}"
        ctx_type = f"TitanDeferCtx_{idx}"
        fields = []
        for cname, cty, _mode in captures:
            fields.append(f"    {self.b.c_type(cty)}* c_{cname};")
        typedef = (f"typedef struct {ctx_type} {ctx_type};\n"
                   f"struct {ctx_type} {{\n" + "\n".join(fields) + "\n};")
        self.defer_count += 1
        self.emit(f"    {ctx_type} *{base} = ({ctx_type} *)titan_alloc("
                  f"sizeof({ctx_type}));")
        for cname, cty, mode in captures:
            addr = f"v_{cname}" if mode in ("ref", "mutref") else f"&v_{cname}"
            self.emit(f"    {base}->c_{cname} = {addr};")
        self.emit(f"    __defers[__ndef] = {site_name};")
        self.emit(f"    __dctxs[__ndef] = {base};")
        self.emit("    __ndef++;")
        body = self._defer_print_body(arg, captures)
        text = (f"static void {site_name}(void *ctx_) {{\n"
                f"    {ctx_type} *ctx = ({ctx_type} *)ctx_;\n"
                + "".join(f"    {ln}\n" for ln in body) +
                "}")
        self.b.defer_sites.append({
            "name": site_name, "typedef": typedef, "text": text,
        })

    def _defer_print_body(self, arg, captures):
        cap_names = {c[0] for c in captures}
        ty = arg.get("ty") or I64

        def cap_text(n):
            if n["kind"] == "name" and n["name"] in cap_names:
                return f"(*ctx->c_{n['name']})"
            if n["kind"] in ("int", "float", "bool", "unit"):
                return self.gen_expr(n)
            raise self.error("`defer print(...)` supports a variable or a "
                             "string interpolating variables/literals in "
                             "TITAN 0.1", n)

        if arg["kind"] == "str":
            lines = ["TitanSB __sb; titan_sb_init(&__sb);"]
            for k, v in arg["parts"]:
                if k == "lit":
                    if v:
                        lines.append(
                            f"titan_sb_app(&__sb, {_c_str_literal(v)});")
                else:
                    lines.append(
                        f"titan_sb_app(&__sb, "
                        f"{self.b._fmt_expr(cap_text(v), v.get('ty') or ty)});")
            lines.append('printf("%s\\n", __sb.buf);')
            return lines
        fmt = self.b._fmt_expr(cap_text(arg), ty)
        return [f'printf("%s\\n", {fmt});']

    def _infer_callee_name(self, node):
        resolved = node.get("resolved") or {}
        if resolved.get("kind") == "fn":
            return resolved.get("name")
        if resolved.get("kind") == "builtin":
            return None
        return None

    def _make_defer_site(self, fname, expr, captures):
        idx = len(self.b.defer_sites)
        base = self.fresh("__defctx")
        site_name = f"__titan_defer_{idx}_{base}"
        ctx_type = f"TitanDeferCtx_{idx}"
        fields = []
        for cname, cty, _mode in captures:
            fields.append(f"    {self.b.c_type(cty)}* c_{cname};")
        typedef = (f"typedef struct {ctx_type} {ctx_type};\n"
                   f"struct {ctx_type} {{\n" + "\n".join(fields) + "\n};")
        # registering code (in current function; captures by pointer)
        self.defer_count += 1
        self.emit(f"    {ctx_type} *{base} = ({ctx_type} *)titan_alloc("
                  f"sizeof({ctx_type}));")
        for cname, cty, mode in captures:
            if mode in ("ref", "mutref"):
                addr = f"v_{cname}"
            else:
                addr = f"&v_{cname}"
            self.emit(f"    {base}->c_{cname} = {addr};")
        self.emit(f"    __defers[__ndef] = {site_name};")
        self.emit(f"    __dctxs[__ndef] = {base};")
        self.emit("    __ndef++;")
        # body: a function calling target with captured pointers.
        handler = getattr(self, f"_defer_target_{fname}", None)
        if handler is None:
            target_decl = self.b.fns.get(fname)
            args_c = []
            if target_decl is not None:
                for arg, p in zip(expr["args"], target_decl["params"]):
                    if arg["kind"] == "name":
                        args_c.append(f"(*ctx->c_{arg['name']})")
                    else:
                        # non-name args evaluated at defer time? TITAN 0.1:
                        # evaluated when deferred code runs; simple text.
                        args_c.append(self._arg_text_now(arg, p))
            call_text = f"{self.b._c_fn_name(fname)}({', '.join(args_c)})"
            text = (f"static void {site_name}(void *ctx_) {{\n"
                    f"    {ctx_type} *ctx = ({ctx_type} *)ctx_;\n"
                    f"    {call_text};\n"
                    f"}}")
            self.b.defer_sites.append({
                "name": site_name, "typedef": typedef, "text": text,
            })

    def _arg_text_now(self, arg, p):
        # Non-name args to deferred calls: generate from current scope
        # (values are looked up in the enclosing function's locals at
        # defer-execution time — as TU-static? No: locals don't exist
        # there. TITAN 0.1 evaluates them by generating code now, which
        # only works for name-free literals/constants — document.)
        if arg["kind"] == "name":
            return f"(*ctx->c_{arg['name']})"
        info = self.lookup_var(arg["name"]) if arg["kind"] == "name" else None
        return self.gen_expr(arg)
