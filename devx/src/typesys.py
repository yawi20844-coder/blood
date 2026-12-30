"""Type representation for DEVX.

Types are immutable tuples so they can be dictionary keys (needed
for generic instantiation memoization):

    ('void',) ('bool',) ('i64',) ('f64',) ('str',)
    ('list', elem)
    ('tuple', (elem, ...))         tuple of fixed arity (>= 1 via `(T,)`)
    ('option', elem)
    ('result', ok, err)
    ('named', 'Point')            struct or enum type
    ('var', 'T')                  generic type variable
    ('fn', (params...), ret)      function type (named fns only in v0.1)
    ('range',)                    internal: only valid as for/index operand
    ('enumctor', 'Shape', 'Circle') internal: variant constructor value
    ('json',)                     internal: interpreter-only JSON values

`Copy` types (cheap to copy, never moved): bool, i64, f64.
Everything else is move-by-default unless borrowed (`ref` params).
"""

VOID = ("void",)
BOOL = ("bool",)
I64 = ("i64",)
F64 = ("f64",)
STR = ("str",)
RANGE = ("range",)
JSON = ("json",)

BASIC_NAMES = {"void": VOID, "bool": BOOL, "i64": I64, "f64": F64, "str": STR}


def list_of(elem):
    return ("list", elem)


def option_of(elem):
    return ("option", elem)


def result_of(ok, err):
    return ("result", ok, err)


def named(name):
    return ("named", name)


def is_copy(ty):
    if ty is not None and ty[0] == "tuple":
        return all(is_copy(e) for e in ty[1])
    return ty in (BOOL, I64, F64)


def is_numeric(ty):
    return ty in (I64, F64)


def type_str(ty):
    if ty is None:
        return "<unknown>"
    kind = ty[0]
    if kind in ("void", "bool", "i64", "f64", "str", "range", "json"):
        return kind
    if kind == "list":
        return f"[{type_str(ty[1])}]"
    if kind == "option":
        return f"Option<{type_str(ty[1])}>"
    if kind == "result":
        return f"Result<{type_str(ty[1])}, {type_str(ty[2])}>"
    if kind == "tuple":
        inner = ", ".join(type_str(e) for e in ty[1])
        if len(ty[1]) == 1:
            inner += ","
        return f"({inner})"
    if kind == "named":
        return ty[1]
    if kind == "var":
        return ty[1]
    if kind == "fn":
        params = ", ".join(type_str(p) for p in ty[1])
        return f"fn({params}) -> {type_str(ty[2])}"
    if kind == "enumctor":
        return f"{ty[1]}.{ty[2]}"
    return repr(ty)


def substitute(ty, subst):
    """Replace type variables using subst {name: type}."""
    if ty is None:
        return None
    kind = ty[0]
    if kind == "var":
        return subst.get(ty[1], ty)
    if kind in ("list", "option"):
        return (kind, substitute(ty[1], subst))
    if kind == "result":
        return ("result", substitute(ty[1], subst), substitute(ty[2], subst))
    if kind == "tuple":
        return ("tuple", tuple(substitute(e, subst) for e in ty[1]))
    if kind == "fn":
        return ("fn", tuple(substitute(p, subst) for p in ty[1]),
                substitute(ty[2], subst))
    return ty


def contains_var(ty, name=None):
    if ty is None:
        return False
    kind = ty[0]
    if kind == "var":
        return name is None or ty[1] == name
    if kind in ("list", "option"):
        return contains_var(ty[1], name)
    if kind == "result":
        return contains_var(ty[1], name) or contains_var(ty[2], name)
    if kind == "tuple":
        return any(contains_var(e, name) for e in ty[1])
    if kind == "fn":
        return (any(contains_var(p, name) for p in ty[1])
                or contains_var(ty[2], name))
    return False


def unify(pattern, actual, subst):
    """Match `pattern` (may contain vars) against concrete `actual`.

    Binds variables in `subst` (name -> type).  Returns True on
    success.  Numeric widening: an i64 actual matches an f64 pattern.
    """
    if pattern == actual:
        return True
    pk, ak = pattern[0], actual[0]
    if pk == "var":
        name = pattern[1]
        bound = subst.get(name)
        if bound is None:
            subst[name] = actual
            return True
        return bound == actual
    if pk == "f64" and ak == "i64":
        return True
    if pk != ak:
        return False
    if pk in ("list", "option"):
        return unify(pattern[1], actual[1], subst)
    if pk == "result":
        return (unify(pattern[1], actual[1], subst)
                and unify(pattern[2], actual[2], subst))
    if pk == "tuple":
        if len(pattern[1]) != len(actual[1]):
            return False
        return all(unify(p, a, subst) for p, a in zip(pattern[1], actual[1]))
    if pk == "named":
        return pattern[1] == actual[1]
    if pk == "fn":
        if len(pattern[1]) != len(actual[1]):
            return False
        for p, a in zip(pattern[1], actual[1]):
            if not unify(p, a, subst):
                return False
        return unify(pattern[2], actual[2], subst)
    return False


def promote(a, b):
    """Common numeric type of a and b, or None if not combinable."""
    if a == b:
        return a
    if a in (I64, F64) and b in (I64, F64):
        return F64
    return None


def sanitize(name):
    """Map a (possibly module-qualified) DEVX name to a C identifier."""
    return name.replace(".", "_")


def mangle(ty):
    """A C-identifier-safe encoding of a type (for backend symbol names)."""
    kind = ty[0]
    if kind == "void":
        return "void"
    if kind == "bool":
        return "bool"
    if kind == "i64":
        return "i64"
    if kind == "f64":
        return "f64"
    if kind == "str":
        return "str"
    if kind == "list":
        return f"list_{mangle(ty[1])}"
    if kind == "option":
        return f"option_{mangle(ty[1])}"
    if kind == "result":
        return f"result_{mangle(ty[1])}_{mangle(ty[2])}"
    if kind == "tuple":
        return "tuple_" + "_".join(mangle(e) for e in ty[1])
    if kind == "named":
        return sanitize(ty[1])
    if kind == "var":
        return ty[1]
    if kind == "fn":
        inner = "_".join(mangle(p) for p in ty[1])
        return f"fn_{inner}_{mangle(ty[2])}"
    return kind
