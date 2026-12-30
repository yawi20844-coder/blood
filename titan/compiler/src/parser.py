"""TITAN parser: tokens -> dict AST.

Grammar (v0.1, see specification/TITAN_SPEC.md):
  program   := ('module' dotted)? (import | decl)*
  decl      := 'pub'? (const | record | enum | fun)
  fun       := 'fun' name ('<' T (',' T)* '>')? '(' params ')' ('->' type)?
               (block | '=>' expr)
  record    := 'record' Name '{' (field ':' type ('=' expr)?),* '}'
  enum      := 'enum' Name '{' (Variant ('(' types ')')?),* '}'
  stmt      := let | if | while | for | return | break | continue
               | defer | block | ';' | expr
  expr      := assign (right-assoc, also += -= *= /= %=)
  patterns  := literal | binding | '_' | Type.Variant '(' pats ')'
               | '.Variant' '(' pats ')' | '(' pats ')' | '[' pats ']'
               | RecordName '{' (field (':' pattern)?),* '}'
               | module.Type.Variant ...
"""

from diag import TitanError
from lexer import tokenize
from typesys import BOOL, F64, I64, STR, VOID, named


def parse_source(source, filename="<stdin>"):
    parser = Parser(tokenize(source, filename), filename)
    return parser.parse_program()


def parse_expression_text(text, filename, line, col):
    parser = Parser(tokenize(text, filename), filename)
    node = parser.parse_expr()
    if parser.peek().type != "EOF":
        parser.error("unexpected trailing tokens in interpolation", parser.peek())
    _restamp(node, line, col)
    return node


def _restamp(node, line, col):
    if isinstance(node, dict):
        node["line"] = line
        node["col"] = col
        for v in node.values():
            _restamp(v, line, col)
    elif isinstance(node, list):
        for v in node:
            _restamp(v, line, col)


class Parser:
    def __init__(self, tokens, filename):
        self.toks = tokens
        self.pos = 0
        self.filename = filename

    # -- token helpers ------------------------------------------------------
    def peek(self, ahead=0):
        idx = min(self.pos + ahead, len(self.toks) - 1)
        return self.toks[idx]

    def advance(self):
        tok = self.peek()
        if tok.type != "EOF":
            self.pos += 1
        return tok

    def at(self, value):
        tok = self.peek()
        return tok.value == value and tok.type in ("IDENT", value)

    def at_op(self, value):
        return self.peek().type == value

    def match(self, value):
        if self.at_op(value) or self.at(value):
            self.advance()
            return True
        return False

    def expect(self, value):
        tok = self.peek()
        if tok.type == value or tok.value == value:
            return self.advance()
        self.error(f"expected {value!r} but found {tok.describe()}", tok)

    def expect_ident(self, what="identifier"):
        tok = self.peek()
        if tok.type != "IDENT":
            self.error(f"expected {what} but found {tok.describe()}", tok)
        return self.advance()

    def skip_semis(self):
        while self.peek().type == ";":
            self.advance()

    def error(self, message, tok=None):
        tok = tok or self.peek()
        raise TitanError(message, tok.line, tok.col, self.filename)

    def _node(self, kind, tok, **fields):
        node = {"kind": kind, "line": tok.line, "col": tok.col,
                "file": self.filename}
        node.update(fields)
        return node

    # -- program ------------------------------------------------------------
    def parse_program(self):
        decls = []
        imports = []
        module = None
        self.skip_semis()
        if self.at("module"):
            self.advance()
            parts = [self.expect_ident("module name").value]
            while self.match("."):
                parts.append(self.expect_ident("module name").value)
            module = ".".join(parts)
        self.skip_semis()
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
        if value == "record":
            return self.parse_record_decl(pub)
        if value == "enum":
            return self.parse_enum_decl(pub)
        if value == "fun":
            return self.parse_fun_decl(pub)
        self.error("expected a declaration (`const`, `record`, `enum`, "
                   "`fun`) at top level", tok)

    def parse_const(self, pub=False):
        tok = self.advance()  # const
        name = self.expect_ident("constant name")
        self.expect(":")
        ty = self.parse_type()
        self.expect("=")
        value = self.parse_expr()
        return self._node("const_decl", tok, name=name.value, ty=ty,
                          value=value, pub=pub)

    def parse_record_decl(self, pub=False):
        tok = self.advance()  # record
        name = self.expect_ident("record name")
        fields = []
        self.expect("{")
        self.skip_semis()
        while not self.at_op("}") and self.peek().type != "EOF":
            fname = self.expect_ident("field name")
            self.expect(":")
            fty = self.parse_type()
            default = None
            if self.match("="):
                default = self.parse_expr()
            fields.append({"name": fname.value, "ty": fty, "default": default})
            if not self.match(","):
                self.skip_semis()
                break
            self.skip_semis()
        self.expect("}")
        return self._node("record_decl", tok, name=name.value, fields=fields,
                          pub=pub)

    def parse_enum_decl(self, pub=False):
        tok = self.advance()  # enum
        name = self.expect_ident("enum name")
        variants = []
        self.expect("{")
        self.skip_semis()
        while not self.at_op("}") and self.peek().type != "EOF":
            vname = self.expect_ident("variant name")
            payload = []
            if self.match("("):
                while not self.at_op(")"):
                    payload.append(self.parse_type())
                    if not self.match(","):
                        break
                self.expect(")")
            variants.append({"name": vname.value, "payload": payload})
            if not self.match(","):
                self.skip_semis()
                break
            self.skip_semis()
        self.expect("}")
        return self._node("enum_decl", tok, name=name.value, variants=variants,
                          pub=pub)

    def parse_fun_decl(self, pub=False):
        tok = self.advance()  # fun
        first = self.expect_ident("function name")
        parts = [first.value]
        while self.match("."):
            parts.append(self.expect_ident("function name").value)
        if len(parts) > 2:
            self.error("function names have at most two parts "
                       "(Type.method for methods)", first)
        type_params = []
        if self.match("<"):
            while not self.at_op(">"):
                type_params.append(self.expect_ident("type parameter").value)
                if not self.match(","):
                    break
            self.expect(">")
        self.expect("(")
        params = []
        if not self.at_op(")"):
            while True:
                params.append(self.parse_param())
                if not self.match(","):
                    break
        self.expect(")")
        return_type = None
        if self.match("->"):
            return_type = self.parse_type()
        if self.match("=>"):
            expr = self.parse_expr()
            return self._node("fun_decl", tok, name=".".join(parts),
                              type_params=type_params, params=params,
                              return_type=return_type, body=expr,
                              body_is_expr=True, pub=pub)
        body = self.parse_block()
        return self._node("fun_decl", tok, name=".".join(parts),
                          type_params=type_params, params=params,
                          return_type=return_type, body=body,
                          body_is_expr=False, pub=pub)

    def parse_param(self):
        mode = "own"
        if self.at("own"):
            self.advance()
        elif self.at("ref"):
            self.advance()
            mode = "ref"
        elif self.at("mut"):
            self.advance()
            self.expect("ref")
            mode = "mutref"
        name = self.expect_ident("parameter name")
        self.expect(":")
        ty = self.parse_type()
        default = None
        if self.match("="):
            default = self.parse_expr()
        return {"name": name.value, "ty": ty, "mode": mode,
                "mutable": mode == "mutref", "default": default,
                "line": name.line, "col": name.col}

    # -- types --------------------------------------------------------------
    def parse_type(self):
        tok = self.peek()
        if tok.type == "[":
            self.advance()
            inner = self.parse_type()
            self.expect("]")
            return ("list", inner)
        if tok.type == "(":
            self.advance()
            elems = []
            if not self.at_op(")"):
                elems.append(self.parse_type())
                while self.match(","):
                    if self.at_op(")"):
                        break
                    elems.append(self.parse_type())
            self.expect(")")
            if len(elems) == 1:
                # parenthesized type unless trailing comma made a 1-tuple;
                # a bare (T) is grouping
                return elems[0]
            return ("tuple", tuple(elems))
        if tok.type == "IDENT":
            name = self.advance().value
            if name in ("i64", "f64", "bool", "str", "void") \
                    and self.peek().value != ".":
                return {"i64": I64, "f64": F64, "bool": BOOL,
                        "str": STR, "void": VOID}[name]
            if name == "Option" and self.peek().type == "<":
                self.advance()
                inner = self.parse_type()
                self.expect(">")
                return ("option", inner)
            if name == "Result" and self.peek().type == "<":
                self.advance()
                ok = self.parse_type()
                self.expect(",")
                err_ty = self.parse_type()
                self.expect(">")
                return ("result", ok, err_ty)
            parts = [name]
            while self.match("."):
                parts.append(self.expect_ident("type name").value)
            if len(parts) > 1:
                return named(".".join(parts))
            return named(name)
        self.error(f"expected a type but found {tok.describe()}", tok)

    # -- statements ---------------------------------------------------------
    def parse_block(self):
        tok = self.expect("{")
        body = []
        self.skip_semis()
        while not self.at_op("}") and self.peek().type != "EOF":
            body.append(self.parse_statement())
            self.skip_semis()
        self.expect("}")
        return self._node("block", tok, body=body)

    def parse_statement(self):
        tok = self.peek()
        value = tok.value if tok.type == "IDENT" else ""
        if value == "let":
            return self.parse_let()
        if value == "return":
            self.advance()
            if self.at_op("}") or self.at_op(";") or self.peek().type == "EOF":
                return self._node("return", tok, value=None)
            expr = self.parse_expr()
            return self._node("return", tok, value=expr)
        if value == "break":
            self.advance()
            return self._node("break", tok)
        if value == "continue":
            self.advance()
            return self._node("continue", tok)
        if value == "defer":
            self.advance()
            expr = self.parse_expr()
            return self._node("defer", tok, value=expr)
        if value == "if":
            return self.parse_if()
        if value == "while":
            self.advance()
            cond = self.parse_expr()
            body = self.parse_block()
            return self._node("while", tok, cond=cond, body=body)
        if value == "for":
            self.advance()
            var = self.expect_ident("loop variable")
            if not self.at("in"):
                self.error("expected `in` in for statement", self.peek())
            self.advance()
            iterable = self.parse_expr()
            body = self.parse_block()
            return self._node("for", tok, var=var.value, iter=iterable,
                              body=body)
        if tok.type == "{":
            return self.parse_block()
        expr = self.parse_expr()
        return {"kind": "exprstmt", "value": expr, "line": expr["line"],
                "col": expr["col"], "file": expr["file"]}

    def parse_let(self):
        tok = self.advance()  # let
        mutable = False
        if self.at("mut"):
            self.advance()
            mutable = True
        names = None
        if self.at_op("("):
            self.advance()
            names = []
            while not self.at_op(")"):
                names.append(self.expect_ident("binding name").value)
                if not self.match(","):
                    break
            self.expect(")")
            name = None
        else:
            name_tok = self.expect_ident("variable name")
            name = name_tok.value
        ann_ty = None
        if self.match(":"):
            ann_ty = self.parse_type()
        self.expect("=")
        init = self.parse_expr()
        return self._node("let", tok, name=name, names=names, mutable=mutable,
                          ann_ty=ann_ty, init=init)

    def parse_if(self):
        tok = self.advance()  # if
        cond = self.parse_expr()
        then = self.parse_block()
        otherwise = None
        if self.at("else"):
            self.advance()
            if self.at("if"):
                otherwise = self.parse_if()
            else:
                otherwise = self.parse_block()
        return self._node("if", tok, cond=cond, then=then, otherwise=otherwise)

    # -- expressions --------------------------------------------------------
    def parse_expr(self):
        return self.parse_assign()

    def parse_assign(self):
        left = self.parse_range()
        tok = self.peek()
        if tok.type in ("=", "+=", "-=", "*=", "/=", "%="):
            self.advance()
            value = self.parse_assign()
            return self._node("assign", tok, target=left, op=tok.type,
                              value=value)
        return left

    def parse_range(self):
        left = self.parse_or()
        tok = self.peek()
        if tok.type == "..":
            self.advance()
            right = self.parse_or()
            return self._node("range", tok, start=left, end=right,
                              inclusive=False)
        if tok.type == "..=":
            self.advance()
            right = self.parse_or()
            return self._node("range", tok, start=left, end=right,
                              inclusive=True)
        return left

    def _binary_level(self, next_fn, ops):
        left = next_fn()
        while True:
            tok = self.peek()
            if tok.type in ops:
                self.advance()
                right = next_fn()
                left = self._node("binary", tok, op=tok.type, left=left,
                                  right=right)
            else:
                return left

    def parse_or(self):
        return self._binary_level(self.parse_and, ("||",))

    def parse_and(self):
        return self._binary_level(self.parse_cmp, ("&&",))

    def parse_cmp(self):
        return self._binary_level(self.parse_add,
                                  ("==", "!=", "<=", ">=", "<", ">"))

    def parse_add(self):
        return self._binary_level(self.parse_mul, ("+", "-"))

    def parse_mul(self):
        return self._binary_level(self.parse_unary, ("*", "/", "%"))

    def parse_unary(self):
        tok = self.peek()
        if tok.type in ("-", "!"):
            self.advance()
            operand = self.parse_unary()
            return self._node("unary", tok, op=tok.type, operand=operand)
        return self.parse_postfix()

    def parse_postfix(self):
        node = self.parse_primary()
        while True:
            tok = self.peek()
            if tok.type == "." and self.peek(1).type == "INT":
                self.advance()
                idx = self.advance()
                node = self._node("field", tok, receiver=node,
                                  name=idx.value)
                continue
            if tok.type == "." and self.peek(1).type == "IDENT" \
                    and self.peek(2).type == "(":
                self.advance()
                mname = self.advance()
                args = self.parse_args()
                node = self._node("method", tok, receiver=node,
                                  name=mname.value, args=args)
                continue
            if tok.type == "." and self.peek(1).type == "IDENT":
                self.advance()
                fname = self.advance()
                node = self._node("field", tok, receiver=node,
                                  name=fname.value)
                continue
            if tok.type == "(":
                args = self.parse_args()
                node = self._node("call", tok, func=node, args=args)
                continue
            if tok.type == "[":
                self.advance()
                index = self.parse_index_body()
                self.expect("]")
                node = self._node("index", tok, container=node, index=index)
                continue
            return node

    def parse_args(self):
        self.expect("(")
        args = []
        if not self.at_op(")"):
            while True:
                args.append(self.parse_expr())
                if not self.match(","):
                    break
        self.expect(")")
        return args

    def parse_index_body(self):
        # range slice: a..b, a..=b, ..b, a.., .. (parse_expr handles a..b;
        # leading/trailing forms handled here)
        if self.peek().type in ("..", "..="):
            tok = self.advance()
            inclusive = tok.type == "..="
            if self.at_op("]"):
                return self._node("range", tok, start=None, end=None,
                                  inclusive=inclusive)
            end = self.parse_expr()
            return self._node("range", tok, start=None, end=end,
                              inclusive=inclusive)
        first = self.parse_expr()
        if first["kind"] == "range" and first.get("start") is not None:
            return first
        return first

    def parse_primary(self):
        tok = self.peek()
        if tok.type == "INT":
            self.advance()
            return self._node("int", tok, value=tok.value)
        if tok.type == "FLOAT":
            self.advance()
            return self._node("float", tok, value=tok.value)
        if tok.type == "STR":
            self.advance()
            parts = []
            for kind, val in tok.value:
                if kind == "lit":
                    parts.append(("lit", val))
                else:
                    parts.append(("expr", parse_expression_text(
                        val, self.filename, tok.line, tok.col)))
            return self._node("str", tok, parts=parts)
        if tok.type == "(":
            self.advance()
            if self.at_op(")"):
                self.advance()
                return self._node("unit", tok)
            first = self.parse_expr()
            if self.match(","):
                elems = [first]
                while not self.at_op(")"):
                    elems.append(self.parse_expr())
                    if not self.match(","):
                        break
                self.expect(")")
                return self._node("tuple", tok, elements=elems)
            self.expect(")")
            return first
        if tok.type == "[":
            self.advance()
            elems = []
            if not self.at_op("]"):
                while True:
                    elems.append(self.parse_expr())
                    if not self.match(","):
                        break
            self.expect("]")
            return self._node("list", tok, elements=elems)
        if tok.type == "{":
            return self.parse_block()
        if tok.type == "." and self.peek(1).type == "IDENT" \
                and self.peek(2).type == "(":
            # ctor shorthand .Variant(args)
            self.advance()
            vname = self.advance()
            args = self.parse_args()
            return self._node("ctor_shorthand", tok, name=vname.value, args=args)
        if tok.type == "." and self.peek(1).type == "IDENT":
            # bare ctor shorthand .Variant (nullary variant)
            self.advance()
            vname = self.advance()
            return self._node("ctor_shorthand", tok, name=vname.value, args=[])
        if tok.type == "IDENT":
            value = tok.value
            if value == "true" or value == "false":
                self.advance()
                return self._node("bool", tok, value=(value == "true"))
            if value == "if":
                return self.parse_if()
            if value == "match":
                return self.parse_match()
            # Qualified record literal: a.b.Point { x: 1 }
            idx = 1
            segs = 1
            while self.peek(idx).value == "." \
                    and self.peek(idx + 1).type == "IDENT":
                segs += 1
                idx += 2
            if segs > 1 and self.peek(idx).value == "{" \
                    and (self.peek(idx + 1).value == "}"
                         or (self.peek(idx + 1).type == "IDENT"
                             and self.peek(idx + 2).value == ":")):
                return self.parse_record_literal()
            if self.peek(1).value == "{" \
                    and (self.peek(2).type == "IDENT"
                         or self.peek(2).value == "}") \
                    and (self.peek(2).value == "}"
                         or self.peek(3).value == ":"):
                return self.parse_record_literal()
            self.advance()
            return self._node("name", tok, name=value)
        self.error(f"unexpected {tok.describe()}", tok)

    def parse_record_literal(self):
        tok = self.advance()
        parts = [tok.value]
        while self.match("."):
            parts.append(self.expect_ident("record name").value)
        self.expect("{")
        fields = []
        self.skip_semis()
        while not self.at_op("}") and self.peek().type != "EOF":
            fname = self.expect_ident("field name")
            self.expect(":")
            fexpr = self.parse_expr()
            fields.append((fname.value, fexpr))
            if not self.match(","):
                break
            self.skip_semis()
        self.expect("}")
        return self._node("record_lit", tok, type_name=".".join(parts),
                          fields=fields)

    # -- match --------------------------------------------------------------
    def parse_match(self):
        tok = self.advance()  # match
        scrut = self.parse_expr()
        self.expect("{")
        arms = []
        self.skip_semis()
        while not self.at_op("}") and self.peek().type != "EOF":
            pattern = self.parse_pattern()
            guard = None
            if self.at("if"):
                self.advance()
                guard = self.parse_expr()
            self.expect("=>")
            if self.at_op("{"):
                body = self.parse_block()
            else:
                body = self.parse_expr()
            arms.append({"pattern": pattern, "guard": guard, "body": body})
            self.match(",")
            self.skip_semis()
        self.expect("}")
        return self._node("match", tok, scrut=scrut, arms=arms)

    def parse_pattern(self):
        tok = self.peek()
        if tok.type == "(":
            self.advance()
            if self.at_op(")"):
                self.advance()
                return {"kind": "tuple", "patterns": [],
                        "line": tok.line, "col": tok.col, "file": self.filename}
            subs = [self.parse_pattern()]
            is_tuple = False
            while self.match(","):
                is_tuple = True
                if self.at_op(")"):
                    break
                subs.append(self.parse_pattern())
            self.expect(")")
            if is_tuple or len(subs) != 1:
                return {"kind": "tuple", "patterns": subs,
                        "line": tok.line, "col": tok.col, "file": self.filename}
            return subs[0]
        if tok.type == "[":
            self.advance()
            subs = []
            rest = None
            if not self.at_op("]"):
                while True:
                    if self.peek().type == "..":
                        self.advance()
                        if self.peek().type == "IDENT":
                            rest = self.advance().value
                        break
                    subs.append(self.parse_pattern())
                    if not self.match(","):
                        break
            self.expect("]")
            return {"kind": "list", "patterns": subs, "rest": rest,
                    "line": tok.line, "col": tok.col, "file": self.filename}
        if tok.type == "INT":
            self.advance()
            return {"kind": "int", "value": tok.value,
                    "line": tok.line, "col": tok.col, "file": self.filename}
        if tok.type == "FLOAT":
            self.advance()
            return {"kind": "float", "value": tok.value,
                    "line": tok.line, "col": tok.col, "file": self.filename}
        if tok.type == "STR":
            self.advance()
            text = "".join(v for k, v in tok.value if k == "lit") \
                if all(k == "lit" for k, _ in tok.value) else None
            if text is None:
                self.error("interpolated strings cannot be patterns", tok)
            return {"kind": "str", "value": text,
                    "line": tok.line, "col": tok.col, "file": self.filename}
        if tok.type == "." and self.peek(1).type == "IDENT":
            # shorthand variant pattern .Variant / .Variant(...)
            self.advance()
            vname = self.advance()
            subs = None
            if self.at_op("("):
                subs = self._pattern_args()
            return {"kind": "ctor", "name": vname.value,
                    "variant": vname.value, "shorthand": True,
                    "patterns": subs, "line": tok.line, "col": tok.col,
                    "file": self.filename}
        if tok.type == "IDENT":
            self.advance()
            if tok.value == "_":
                return {"kind": "wildcard", "line": tok.line, "col": tok.col,
                        "file": self.filename}
            if tok.value in ("true", "false"):
                return {"kind": "bool", "value": tok.value == "true",
                        "line": tok.line, "col": tok.col, "file": self.filename}
            parts = [tok.value]
            while self.match("."):
                parts.append(self.expect_ident("variant name").value)
            # record pattern: Name { f, g: pat }
            if self.peek().value == "{" and (
                    self.peek(1).type == "IDENT" or self.peek(1).value == "}"
                    or self.peek(1).type == ".."):
                self.advance()  # {
                fields = []
                self.skip_semis()
                while not self.at_op("}") and self.peek().type != "EOF":
                    if self.peek().type == "..":
                        self.advance()
                        # rest marker: trailing '..' — unmentioned fields
                        # are ignored either way in TITAN v0.1
                        break
                    fname = self.expect_ident("field name")
                    if self.match(":"):
                        fpat = self.parse_pattern()
                    else:
                        fpat = {"kind": "binding", "name": fname.value,
                                "line": fname.line, "col": fname.col,
                                "file": self.filename}
                    fields.append((fname.value, fpat))
                    if not self.match(","):
                        break
                    self.skip_semis()
                self.expect("}")
                return {"kind": "record", "type": ".".join(parts),
                        "fields": fields, "line": tok.line, "col": tok.col,
                        "file": self.filename}
            subs = None
            if self.at_op("("):
                subs = self._pattern_args()
            if len(parts) == 1:
                if subs is not None:
                    return {"kind": "ctor", "name": parts[0],
                            "variant": parts[0], "patterns": subs,
                            "line": tok.line, "col": tok.col,
                            "file": self.filename}
                return {"kind": "binding", "name": parts[0],
                        "line": tok.line, "col": tok.col, "file": self.filename}
            if len(parts) == 2:
                return {"kind": "enum", "type": parts[0], "variant": parts[1],
                        "patterns": subs, "line": tok.line, "col": tok.col,
                        "file": self.filename}
            return {"kind": "enum", "module": ".".join(parts[:-2]),
                    "type": parts[-2], "variant": parts[-1],
                    "patterns": subs, "line": tok.line, "col": tok.col,
                    "file": self.filename}
        self.error(f"unexpected {tok.describe()} in pattern", tok)

    def _pattern_args(self):
        self.expect("(")
        subs = []
        while not self.at_op(")"):
            subs.append(self.parse_pattern())
            if not self.match(","):
                break
        self.expect(")")
        return subs
