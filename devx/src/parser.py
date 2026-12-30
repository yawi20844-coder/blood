"""Recursive-descent parser for DEVX.

AST nodes are dicts: {"kind", "line", "col", "file", ...}.

Top-level declarations:
    module a.b.c
    const NAME: type = literal
    type Name { field: Type, other: Type = default }
    enum Name { Variant, Variant(Type, Type) }
    fn [Type.]name[<T, ...>](params) [-> Type] { body }   (or => expr)

Statements and expressions share one grammar (if/match/loop/block
are expressions), mirroring the language spec.
"""

from diag import DevxError
from lexer import split_interpolation, tokenize
from typesys import BOOL, F64, I64, STR, VOID, list_of, named, option_of, result_of

ASSIGN_OPS = ("=", "+=", "-=", "*=", "/=")


class Parser:
    def __init__(self, tokens, filename=None):
        self.tokens = tokens
        self.pos = 0
        self.filename = filename

    # -- helpers ---------------------------------------------------------
    def peek(self, ahead=0):
        idx = min(self.pos + ahead, len(self.tokens) - 1)
        return self.tokens[idx]

    def advance(self):
        tok = self.tokens[self.pos]
        if tok.type != "EOF":
            self.pos += 1
        return tok

    def at(self, value):
        tok = self.peek()
        return tok.value == value and tok.type in ("OP", "IDENT")

    def match(self, value):
        if self.at(value):
            self.advance()
            return True
        return False

    def expect(self, value):
        tok = self.peek()
        if not self.at(value):
            self.error(f"expected {value!r} but found {tok.describe()}", tok)
        return self.advance()

    def expect_ident(self, what="name"):
        tok = self.peek()
        if tok.type != "IDENT":
            self.error(f"expected a {what} but found {tok.describe()}", tok)
        return self.advance()

    def error(self, message, tok=None):
        tok = tok or self.peek()
        raise DevxError(message, tok.line, tok.col, self.filename)

    def skip_semis(self):
        while self.at(";"):
            self.advance()

    def _node(self, kind, tok, **fields):
        node = {"kind": kind, "line": tok.line, "col": tok.col, "file": self.filename}
        node.update(fields)
        return node

    # -- program -----------------------------------------------------------
    def parse_program(self):
        decls = []
        module = None
        self.skip_semis()
        if self.at("module"):
            tok = self.advance()
            parts = [self.expect_ident("module name").value]
            while self.match("."):
                parts.append(self.expect_ident("module name").value)
            module = ".".join(parts)
            self.skip_semis()
        imports = []
        while self.peek().type != "EOF":
            if self.at("import"):
                self.advance()
                iparts = [self.expect_ident("module name").value]
                while self.match("."):
                    iparts.append(self.expect_ident("module name").value)
                imports.append(".".join(iparts))
                self.skip_semis()
                continue
            decls.append(self.parse_top_level())
            self.skip_semis()
        return {"kind": "program", "module": module, "decls": decls,
                "imports": imports, "file": self.filename}

    def parse_top_level(self):
        tok = self.peek()
        value = tok.value if tok.type == "IDENT" else ""
        pub = False
        if value == "pub":
            self.advance()
            pub = True
            tok = self.peek()
            value = tok.value if tok.type == "IDENT" else ""
        if value == "const":
            return self.parse_const(pub)
        if value == "type":
            return self.parse_struct_decl(pub)
        if value == "enum":
            return self.parse_enum_decl(pub)
        if value == "fn":
            return self.parse_fn_decl(pub)
        if value == "module":
            self.error("'module' must be the first declaration in a file", tok)
        self.error(
            f"expected a top-level declaration (const, type, enum, fn) but found {tok.describe()}",
            tok)

    def parse_const(self, pub=False):
        tok = self.advance()
        name = self.expect_ident("constant name")
        self.expect(":")
        ty = self.parse_type()
        self.expect("=")
        value = self.parse_expr()
        return self._node("const_decl", tok, name=name.value, ty=ty,
                          value=value, pub=pub)

    def parse_struct_decl(self, pub=False):
        tok = self.advance()  # 'type'
        name = self.expect_ident("type name")
        if self.at("<"):
            self.error("generic structs arrive in Phase 2", self.peek())
        self.expect("{")
        fields = []
        seen = set()
        while not self.at("}"):
            fname = self.expect_ident("field name")
            if fname.value in seen:
                self.error(f"duplicate field {fname.value!r}", fname)
            seen.add(fname.value)
            self.expect(":")
            fty = self.parse_type()
            default = None
            if self.match("="):
                default = self.parse_expr()
            fields.append({"name": fname.value, "ty": fty, "default": default})
            if not self.match(","):
                break
        self.expect("}")
        return self._node("struct_decl", tok, name=name.value, fields=fields,
                          pub=pub)

    def parse_enum_decl(self, pub=False):
        tok = self.advance()  # 'enum'
        name = self.expect_ident("type name")
        if self.at("<"):
            self.error("generic enums arrive in Phase 2", self.peek())
        self.expect("{")
        variants = []
        seen = set()
        while not self.at("}"):
            vname = self.expect_ident("variant name")
            if vname.value in seen:
                self.error(f"duplicate variant {vname.value!r}", vname)
            seen.add(vname.value)
            payload = []
            if self.match("("):
                while not self.at(")"):
                    payload.append(self.parse_type())
                    if not self.match(","):
                        break
                self.expect(")")
            variants.append({"name": vname.value, "payload": payload})
            if not self.match(","):
                break
        self.expect("}")
        return self._node("enum_decl", tok, name=name.value, variants=variants,
                          pub=pub)

    def parse_fn_decl(self, pub=False):
        tok = self.advance()  # 'fn'
        parts = [self.expect_ident("function name").value]
        while self.match("."):
            parts.append(self.expect_ident("method name").value)
        if len(parts) > 2:
            self.error("function names may have at most one qualifier (Type.method)", tok)
        type_params = []
        if self.match("<"):
            while not self.at(">"):
                tp = self.expect_ident("type parameter")
                type_params.append(tp.value)
                if not self.match(","):
                    break
            self.expect(">")
        params = self.parse_params()
        return_type = None
        if self.match("->"):
            return_type = self.parse_type()
        if self.match("=>"):
            expr = self.parse_expr()
            return self._node("fn_decl", tok, name=".".join(parts),
                              type_params=type_params, params=params,
                              return_type=return_type, body=expr,
                              body_is_expr=True, pub=pub)
        body = self.parse_block()
        return self._node("fn_decl", tok, name=".".join(parts),
                          type_params=type_params, params=params,
                          return_type=return_type, body=body,
                          body_is_expr=False, pub=pub)

    def parse_params(self):
        self.expect("(")
        params = []
        seen = set()
        while not self.at(")"):
            mutable = False
            mode = "own"
            while self.peek().value in ("mut", "ref", "move"):
                kw = self.advance().value
                if kw == "mut":
                    mutable = True
                elif kw == "ref":
                    mode = "mutref" if mutable else "ref"
                elif kw == "move":
                    mode = "own"
            pname = self.expect_ident("parameter name")
            if pname.value in seen:
                self.error(f"duplicate parameter {pname.value!r}", pname)
            seen.add(pname.value)
            self.expect(":")
            pty = self.parse_type()
            default = None
            if self.match("="):
                default = self.parse_expr()
            params.append({"name": pname.value, "ty": pty, "mode": mode,
                           "mutable": mutable, "default": default})
            if not self.match(","):
                break
        self.expect(")")
        return params

    def parse_lambda(self, tok):
        """Anonymous function expression: `fn(x: T) -> R => expr` or
        `fn(x: T) -> R { stmts }`. Parameter types may be omitted when an
        expected fn type supplies them (e.g. as a call argument)."""
        self.advance()  # consume `fn`
        self.expect("(")
        params = []
        seen = set()
        while not self.at(")"):
            mutable = False
            if self.at("mut"):
                self.advance()
                mutable = True
            if self.peek().value in ("ref", "move"):
                self.error("lambda parameters cannot use `ref`/`move` in v0.1 "
                           "(capture the variable instead)", self.peek())
            pname = self.expect_ident("parameter name")
            if pname.value in seen:
                self.error(f"duplicate parameter {pname.value!r}", pname)
            seen.add(pname.value)
            pty = None
            if self.match(":"):
                pty = self.parse_type()
            if self.at("="):
                self.error("lambda parameters cannot have defaults in v0.1",
                           self.peek())
            params.append({"name": pname.value, "ty": pty, "mode": "own",
                           "mutable": mutable, "default": None})
            if not self.match(","):
                break
        self.expect(")")
        return_type = None
        if self.match("->"):
            return_type = self.parse_type()
        if self.match("=>"):
            body = self.parse_expr()
            return self._node("lambda", tok, params=params,
                              return_type=return_type, body=body,
                              body_is_expr=True)
        body = self.parse_block()
        return self._node("lambda", tok, params=params,
                          return_type=return_type, body=body,
                          body_is_expr=False)

    def parse_type(self):
        tok = self.peek()
        if tok.type == "OP" and tok.value == "[":
            self.advance()
            elem = self.parse_type()
            self.expect("]")
            return list_of(elem)
        if tok.type == "IDENT" and tok.value == "fn":
            self.advance()
            self.expect("(")
            params = []
            while not self.at(")"):
                params.append(self.parse_type())
                if not self.match(","):
                    break
            self.expect(")")
            self.expect("->")
            ret = self.parse_type()
            return ("fn", tuple(params), ret)
        if tok.type == "OP" and tok.value == "(":
            self.advance()
            elems = [self.parse_type()]
            had_comma = False
            while self.match(","):
                had_comma = True
                if self.at(")"):
                    break
                elems.append(self.parse_type())
            self.expect(")")
            if not had_comma:
                return elems[0]
            return ("tuple", tuple(elems))
        if tok.type == "IDENT":
            name = self.advance().value
            if name == "Option":
                self.expect("<")
                elem = self.parse_type()
                self.expect(">")
                return option_of(elem)
            if name == "Result":
                self.expect("<")
                ok = self.parse_type()
                self.expect(",")
                err = self.parse_type()
                self.expect(">")
                return result_of(ok, err)
            if name == "void":
                return VOID
            if name == "bool":
                return BOOL
            if name == "i64":
                return I64
            if name == "f64":
                return F64
            if name == "str":
                return STR
            parts = [name]
            while self.match("."):
                parts.append(self.expect_ident("type name").value)
            if len(parts) > 1:
                return named(".".join(parts))
            return ("var", name) if name.isupper() else named(name)
        self.error(f"expected a type but found {tok.describe()}", tok)

    def parse_block(self):
        tok = self.expect("{")
        body = []
        self.skip_semis()
        while not self.at("}"):
            if self.peek().type == "EOF":
                self.error("unterminated block (missing '}')", tok)
            body.append(self.parse_statement())
            self.skip_semis()
        self.expect("}")
        return self._node("block", tok, body=body)

    # -- statements ----------------------------------------------------------
    def parse_statement(self):
        tok = self.peek()
        value = tok.value if tok.type == "IDENT" else "" 

        if value == "arena" and self.peek(1).value == "{":
            self.advance()
            body = self.parse_block()
            return self._node("arena", tok, body=body)

        if value == "let":
            self.advance()
            mutable = self.match("mut")
            names = None
            if self.at("("):
                self.advance()
                got = []
                had_comma = False
                while not self.at(")"):
                    got.append(self.expect_ident("variable name").value)
                    if not self.match(","):
                        break
                    had_comma = True
                self.expect(")")
                if not got:
                    self.error("expected a variable name after `let`", tok)
                if had_comma:
                    names = got
                name = got[0]
            else:
                name = self.expect_ident("variable name").value
            ty = None
            if self.match(":"):
                ty = self.parse_type()
            self.expect("=")
            init = self.parse_expr()
            return self._node("let", tok, name=name, mutable=mutable,
                              ann_ty=ty, init=init, names=names)

        if value == "return":
            self.advance()
            expr = self.parse_expr() if self._can_start_expr(self.peek()) else None
            return self._node("return", tok, value=expr)

        if value == "break":
            self.advance()
            expr = self.parse_expr() if self._can_start_expr(self.peek()) else None
            return self._node("break", tok, value=expr)

        if value == "continue":
            self.advance()
            return self._node("continue", tok)

        if value == "while":
            self.advance()
            cond = self.parse_expr()
            body = self.parse_block()
            return self._node("while", tok, cond=cond, body=body)

        if value == "for":
            self.advance()
            mutable = self.match("mut")
            var = self.expect_ident("loop variable")
            self.expect("in")
            iterable = self.parse_expr()
            body = self.parse_block()
            return self._node("for", tok, var=var.value, mutable=mutable,
                              iterable=iterable, body=body)

        if value == "fn" and self.peek(1).value == "(":
            pass  # lambda expression statement, not a declaration
        elif value in ("fn", "type", "enum", "const", "module"):
            self.error(f"'{value}' declarations are only allowed at the top level "
                       f"of a file (v0.1)", tok)

        expr = self.parse_expr()
        return self._node("exprstmt", tok, value=expr)

    def _can_start_expr(self, tok):
        if tok.type in ("INT", "FLOAT", "STRING"):
            return True
        if tok.value in ("-", "!", "(", "[", "{", "if", "match", "loop", "not", "."):
            return True
        if tok.type == "IDENT" and tok.value not in (
                "let", "else", "in", "while", "for", "return", "break", "continue"):
            return True
        return False

    # -- expressions -----------------------------------------------------------
    def parse_expr(self):
        return self.parse_assign()

    def parse_assign(self):
        left = self.parse_range()
        if self.peek().type == "OP" and self.peek().value in ASSIGN_OPS:
            tok = self.peek()
            if left["kind"] not in ("name", "index", "field"):
                self.error("invalid assignment target (only a variable, index, "
                           "or field can be assigned)", tok)
            op = self.advance().value
            right = self.parse_assign()
            return self._node("assign", tok, op=op, target=left, value=right)
        return left

    def parse_range(self):
        left = self.parse_or()
        if self.peek().type == "OP" and self.peek().value in ("..", "..="):
            tok = self.advance()
            right = self.parse_or()
            return self._node("range", tok, start=left, end=right,
                              inclusive=(tok.value == "..="))
        return left

    def _binary_level(self, next_fn, ops):
        left = next_fn()
        while self.peek().type in ("OP", "IDENT") and self.peek().value in ops:
            tok = self.advance()
            right = next_fn()
            left = self._node("binop", tok, op=tok.value, left=left, right=right)
        return left

    def parse_or(self):
        return self._binary_level(self.parse_and, ("or", "||"))

    def parse_and(self):
        return self._binary_level(self.parse_cmp, ("and", "&&"))

    def parse_cmp(self):
        return self._binary_level(self.parse_add, ("==", "!=", "<=", ">=", "<", ">"))

    def parse_add(self):
        return self._binary_level(self.parse_mul, ("+", "-"))

    def parse_mul(self):
        return self._binary_level(self.parse_pow, ("*", "/", "%"))

    def parse_pow(self):
        base = self.parse_unary()
        if self.at("**"):
            tok = self.advance()
            exponent = self.parse_pow()
            return self._node("binop", tok, op="**", left=base, right=exponent)
        return base

    def parse_unary(self):
        tok = self.peek()
        if tok.type in ("OP", "IDENT") and tok.value in ("!", "-", "not"):
            self.advance()
            operand = self.parse_unary()
            op = "!" if tok.value in ("!", "not") else "-"
            return self._node("unary", tok, op=op, operand=operand)
        return self.parse_postfix()

    def parse_postfix(self):
        node = self.parse_primary()
        while True:
            tok = self.peek()
            if tok.type != "OP":
                break
            if tok.value == "(":
                args = self.parse_args()
                node = self._node("call", tok, func=node, args=args)
            elif tok.value == "[":
                self.advance()
                index = self.parse_expr()
                self.expect("]")
                node = self._node("index", tok, container=node, index=index)
            elif tok.value == "." and self.peek(1).type in ("IDENT", "INT"):
                self.advance()
                name = self.advance()  # IDENT (field/method) or INT (tuple index)
                if self.at("("):
                    args = self.parse_args()
                    node = self._node("method", tok, receiver=node,
                                      name=name.value, args=args)
                else:
                    node = self._node("field", tok, receiver=node, name=name.value)
            else:
                break
        return node

    def parse_args(self):
        self.expect("(")
        args = []
        while not self.at(")"):
            args.append(self.parse_expr())
            if not self.match(","):
                break
        self.expect(")")
        return args

    def parse_primary(self):
        tok = self.peek()

        if tok.type == "INT":
            self.advance()
            return self._node("int", tok, value=int(tok.value))
        if tok.type == "FLOAT":
            self.advance()
            return self._node("float", tok, value=float(tok.value))
        if tok.type == "STRING":
            self.advance()
            parts = []
            for kind, chunk in split_interpolation(tok.value, tok.line, tok.col,
                                                   self.filename):
                if kind == "lit":
                    parts.append({"kind": "lit", "text": chunk})
                else:
                    sub = parse_expression_text(chunk, self.filename)
                    _restamp(sub, tok.line, tok.col)
                    parts.append({"kind": "expr", "node": sub})
            return self._node("string", tok, parts=parts)

        value = tok.value

        if value in ("true", "false"):
            self.advance()
            return self._node("bool", tok, value=(value == "true"))

        if value == "if":
            return self.parse_if()
        if value == "match":
            return self.parse_match()
        if value == "loop":
            self.advance()
            body = self.parse_block()
            return self._node("loop", tok, body=body)
        if value == "fn":
            return self.parse_lambda(tok)

        if value == "(":
            self.advance()
            if self.match(")"):
                return self._node("unit", tok)
            first = self.parse_expr()
            if not self.at(","):
                self.expect(")")
                return first
            elems = [first]
            while self.match(","):
                if self.at(")"):
                    break
                elems.append(self.parse_expr())
            self.expect(")")
            return self._node("tuple", tok, elements=elems)

        if value == "[":
            self.advance()
            elems = []
            while not self.at("]"):
                elems.append(self.parse_expr())
                if not self.match(","):
                    break
            self.expect("]")
            return self._node("list", tok, elements=elems)

        if value == "{":
            return self.parse_block()

        if value == ".":
            self.advance()
            name = self.expect_ident("variant name")
            args = []
            if self.at("("):
                args = self.parse_args()
            return self._node("ctor_shorthand", tok, name=name.value, args=args)

        if tok.type == "IDENT":
            # Qualified struct literal: `util.Point { x: 1 }`
            _idx = 1
            _segs = 1
            while (self.peek(_idx).value == "."
                   and self.peek(_idx + 1).type == "IDENT"):
                _segs += 1
                _idx += 2
            if _segs > 1 and self.peek(_idx).value == "{" \
                    and (self.peek(_idx + 1).value == "}"
                         or (self.peek(_idx + 1).type == "IDENT"
                             and self.peek(_idx + 2).value == ":")):
                return self.parse_struct_literal()
            if (self.peek(1).value == "{"
                    and (self.peek(2).type == "IDENT" or self.peek(2).value == "}")
                    and (self.peek(2).value == "}"
                         or self.peek(3).value == ":")):
                return self.parse_struct_literal()
            self.advance()
            return self._node("name", tok, name=value)

        self.error(f"unexpected {tok.describe()}", tok)

    def parse_struct_literal(self):
        tok = self.advance()  # type name
        _parts = [tok.value]
        while self.match("."):
            _parts.append(self.expect_ident("type name").value)
        self.expect("{")
        fields = []
        seen = set()
        while not self.at("}"):
            fname = self.expect_ident("field name")
            if fname.value in seen:
                self.error(f"duplicate field {fname.value!r} in {tok.value} literal", fname)
            seen.add(fname.value)
            self.expect(":")
            fvalue = self.parse_expr()
            fields.append((fname.value, fvalue))
            if not self.match(","):
                break
        self.expect("}")
        return self._node("struct_lit", tok, type_name=".".join(_parts),
                          fields=fields)

    def parse_if(self):
        tok = self.advance()  # 'if'
        cond = self.parse_expr()
        then_branch = self.parse_block()
        else_branch = None
        if self.match("else"):
            if self.at("if"):
                else_branch = self.parse_if()
            else:
                else_branch = self.parse_block()
        return self._node("if", tok, cond=cond, then=then_branch,
                          otherwise=else_branch)

    def parse_match(self):
        tok = self.advance()  # 'match'
        scrutinee = self.parse_expr()
        self.expect("{")
        arms = []
        while not self.at("}"):
            pattern = self.parse_pattern()
            guard = None
            if self.match("if"):
                guard = self.parse_expr()
            self.expect("=>")
            value = self.parse_expr()
            arms.append({"pattern": pattern, "guard": guard, "value": value})
            self.match(",")
            self.skip_semis()
        self.expect("}")
        return self._node("match", tok, scrutinee=scrutinee, arms=arms)

    def parse_pattern(self):
        tok = self.peek()
        if tok.value == "(":
            self.advance()
            subs = []
            saw_comma = False
            while not self.at(")"):
                subs.append(self.parse_pattern())
                if self.match(","):
                    saw_comma = True
                    continue
                break
            self.expect(")")
            if len(subs) == 1 and not saw_comma:
                return subs[0]  # parenthesized pattern, not a 1-tuple
            return {"kind": "tuple", "patterns": subs,
                    "line": tok.line, "col": tok.col, "file": self.filename}
        if tok.value == "[":
            self.advance()
            elems = []
            rest = None
            while not self.at("]"):
                if self.at(".."):
                    self.advance()
                    if self.peek().value == "_":
                        rt = self.advance()
                        rest = {"kind": "wildcard",
                                "line": rt.line, "col": rt.col}
                    elif not self.at("]"):
                        rt = self.expect_ident("rest binding name")
                        rest = {"kind": "binding", "name": rt.value,
                                "line": rt.line, "col": rt.col,
                                "file": self.filename}
                    else:
                        rest = {"kind": "wildcard",
                                "line": tok.line, "col": tok.col}
                    break
                elems.append(self.parse_pattern())
                if not self.match(","):
                    break
            self.expect("]")
            return {"kind": "list", "patterns": elems, "rest": rest,
                    "line": tok.line, "col": tok.col, "file": self.filename}
        if tok.value == "_":
            self.advance()
            return {"kind": "wildcard", "line": tok.line, "col": tok.col}
        if tok.value == "-" and self.peek(1).type in ("INT", "FLOAT"):
            self.advance()
            num = self.advance()
            val = int(num.value) if num.type == "INT" else float(num.value)
            return {"kind": "literal", "value": -val, "line": tok.line, "col": tok.col}
        if tok.type == "INT":
            self.advance()
            return {"kind": "literal", "value": int(tok.value),
                    "line": tok.line, "col": tok.col}
        if tok.type == "FLOAT":
            self.advance()
            return {"kind": "literal", "value": float(tok.value),
                    "line": tok.line, "col": tok.col}
        if tok.type == "STRING":
            self.advance()
            parts = split_interpolation(tok.value, tok.line, tok.col, self.filename)
            text = "".join(c if k == "lit" else "" for k, c in parts)
            if any(k == "expr" for k, _ in parts):
                self.error("interpolation is not allowed in patterns", tok)
            return {"kind": "literal", "value": text, "line": tok.line, "col": tok.col}
        if tok.value in ("true", "false"):
            self.advance()
            return {"kind": "literal", "value": tok.value == "true",
                    "line": tok.line, "col": tok.col}
        if tok.type == "IDENT":
            self.advance()
            parts = [tok.value]
            while self.match("."):
                parts.append(self.expect_ident("variant name").value)
            subs = None
            if self.match("("):
                subs = []
                while not self.at(")"):
                    subs.append(self.parse_pattern())
                    if not self.match(","):
                        break
                self.expect(")")
            if len(parts) == 1:
                if subs is not None:
                    return {"kind": "ctor", "name": parts[0],
                            "variant": parts[0], "patterns": subs,
                            "line": tok.line, "col": tok.col,
                            "file": self.filename}
                return {"kind": "binding", "name": parts[0],
                        "line": tok.line, "col": tok.col, "file": self.filename}
            if len(parts) == 2:
                return {"kind": "enum", "type": parts[0],
                        "variant": parts[1], "patterns": subs,
                        "line": tok.line, "col": tok.col,
                        "file": self.filename}
            if len(parts) >= 3:
                return {"kind": "enum", "module": ".".join(parts[:-2]),
                        "type": parts[-2], "variant": parts[-1],
                        "patterns": subs, "line": tok.line,
                        "col": tok.col, "file": self.filename}
        self.error(f"unexpected {tok.describe()} in pattern", tok)


def _restamp(node, line, col):
    """Give sub-expression nodes the enclosing string's span."""
    if isinstance(node, dict):
        node["line"] = line
        node["col"] = col
        for v in node.values():
            _restamp(v, line, col)
    elif isinstance(node, list):
        for v in node:
            _restamp(v, line, col)
    elif isinstance(node, tuple):
        for v in node:
            _restamp(v, line, col)


def parse_expression_text(source, filename=None):
    tokens = tokenize(source, filename)
    parser = Parser(tokens, filename)
    expr = parser.parse_expr()
    if parser.peek().type != "EOF":
        tok = parser.peek()
        raise DevxError(f"unexpected {tok.describe()} in interpolation",
                        tok.line, tok.col, filename)
    return expr


def parse_source(source, filename=None):
    tokens = tokenize(source, filename)
    parser = Parser(tokens, filename)
    return parser.parse_program()
