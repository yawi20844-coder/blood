"""TITAN type representation.

Types are immutable tuples:
  ('i64',) ('f64',) ('bool',) ('str',) ('void',)
  ('named', full_name)                  user record/enum
  ('list', elem) ('option', elem) ('result', ok, err)
  ('tuple', (elem, ...))
  ('var', 'T')                          generic parameter
  ('typename', name)                    a type used as a value (checker-only)
  ('enumctor', enum_full, variant)      payload constructor as value
  ('builtin', name)                     builtin function name
UNKNOWN is the error-recovery type.
"""

I64 = ("i64",)
F64 = ("f64",)
BOOL = ("bool",)
STR = ("str",)
VOID = ("void",)
UNKNOWN = ("unknown",)


def named(name):
    return ("named", name)


def is_copy(ty):
    if ty in (I64, F64, BOOL):
        return True
    if ty and ty[0] == "tuple":
        return all(is_copy(e) for e in ty[1])
    return False


def type_str(ty):
    if ty == UNKNOWN:
        return "<error>"
    kind = ty[0]
    if kind in ("i64", "f64", "bool", "str", "void"):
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
    return kind


def contains_var(ty):
    if not ty:
        return False
    kind = ty[0]
    if kind == "var":
        return True
    if kind in ("list", "option"):
        return contains_var(ty[1])
    if kind == "result":
        return contains_var(ty[1]) or contains_var(ty[2])
    if kind == "tuple":
        return any(contains_var(e) for e in ty[1])
    return False


def substitute(ty, subst):
    if not subst or ty == UNKNOWN:
        return ty
    kind = ty[0]
    if kind == "var":
        return subst.get(ty[1], ty)
    if kind in ("list", "option"):
        return (kind, substitute(ty[1], subst))
    if kind == "result":
        return ("result", substitute(ty[1], subst), substitute(ty[2], subst))
    if kind == "tuple":
        return ("tuple", tuple(substitute(e, subst) for e in ty[1]))
    return ty


def unify(expected, actual, subst):
    """Unify `actual` into `expected` given type-var substitution `subst`
    (mutated). Returns True on success."""
    if expected == UNKNOWN or actual == UNKNOWN:
        return True
    if expected == actual:
        return True
    if expected and expected[0] == "var":
        name = expected[1]
        if name in subst:
            return unify(subst[name], actual, subst)
        subst[name] = actual
        return True
    if actual and actual[0] == "var":
        return unify(actual, expected, subst)
    if expected == F64 and actual == I64:
        return True
    if not expected or not actual or expected[0] != actual[0]:
        return False
    kind = expected[0]
    if kind in ("list", "option"):
        return unify(expected[1], actual[1], subst)
    if kind == "result":
        return (unify(expected[1], actual[1], subst)
                and unify(expected[2], actual[2], subst))
    if kind == "tuple":
        if len(expected[1]) != len(actual[1]):
            return False
        return all(unify(e, a, subst) for e, a in zip(expected[1], actual[1]))
    return expected == actual


def promote(a, b):
    if a == b:
        return a
    if a in (I64, F64) and b in (I64, F64):
        return F64
    return None


def sanitize(name):
    """Map a (possibly module-qualified) TITAN name to a C identifier."""
    return name.replace(".", "_")


def mangle(ty):
    """A C-identifier-safe encoding of a type (backend symbol names)."""
    kind = ty[0]
    if kind in ("void", "bool", "i64", "f64", "str"):
        return kind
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
    return kind
