"""Parser for Aegis.

Produces a plain-dict AST.  Statements and expressions share one
grammar (blocks, `if`, `match`, `loop` are expressions), which keeps
the language small: there is exactly one way to write control flow.

Grammar sketch (lowest precedence first):

    assignment   := range (('=' | '+=' | ...) assignment)?
    range        := or_expr (('..' | '..=') or_expr)?
    or_expr      := and_expr (('or' | '||') and_expr)*
    and_expr     := cmp_expr (('and' | '&&') cmp_expr)*
    cmp_expr     := add_expr (('=='|'!='|'<='|'>='|'<'|'>') add_expr)*
    add_expr     := mul_expr (('+'|'-') mul_expr)*
    mul_expr     := pow_expr (('*'|'/'|'%'|'@') pow_expr)*
    pow_expr     := unary ('**' pow_expr)?
    unary        := ('!'|'-'|'not') unary | postfix
    postfix      := primary ( '(' args ')' | '[' expr ']' | '.' name (args)? )*
    primary      := literal | name | '(' expr ')' | '[' elems ']'
                  | '{' block '}' | 'if' ... | 'match' ... | 'loop' block
                  | 'fn' '(' params ')' ...
"""

from errors import ParseError
from lexer import tokenize

ASSIGN_OPS = ("=", "+=", "-=", "*=", "/=")


class Parser:
    def __init__(self, tokens):
        self.tokens = tokens
        self.pos = 0

    # -- token helpers -------------------------------------------------
    def peek(self, ahead=0):
        idx = min(self.pos + ahead, len(self.tokens) - 1)
        return self.tokens[idx]

    def advance(self):
        tok = self.tokens[self.pos]
        if tok.type != "EOF":
            self.pos += 1
        return tok

    def at(self, value):
        return self.peek().value == value

    def match(self, value):
        if self.peek().value == value and self.peek().type != "EOF":
            self.advance()
            return True
        return False

    def expect(self, value):
        tok = self.peek()
        if tok.value != value:
            self.error(f"expected {value!r} but found {tok.describe()}", tok)
        return self.advance()

    def expect_ident(self, what="name"):
        tok = self.peek()
        if tok.type != "IDENT":
            self.error(f"expected a {what} but found {tok.describe()}", tok)
        return self.advance()

    def error(self, message, tok=None):
        tok = tok or self.peek()
        raise ParseError(message, tok.line, tok.col)

    def skip_semis(self):
        while self.at(";"):
            self.advance()

    # -- entry point ----------------------------------------------------
    def parse_program(self):
        body = []
        self.skip_semis()
        while self.peek().type != "EOF":
            body.append(self.parse_statement())
            self.skip_semis()
        return {"kind": "program", "body": body}

    # -- statements ------------------------------------------------------
    def parse_statement(self):
        tok = self.peek()
        value = tok.value

        if value == "let":
            self.advance()
            mutable = self.match("mut")
            name = self.expect_ident("variable name")
            type_name = None
            if self.match(":"):
                type_name = self.parse_type()
            self.expect("=")
            init = self.parse_expr()
            return self._node("let", tok, name=name.value, mutable=mutable,
                              type=type_name, init=init)

        if value == "fn" and self.peek(1).type == "IDENT":
            return self.parse_fn_decl()

        if value == "type":
            self.advance()
            name = self.expect_ident("type name")
            self.expect("{")
            fields = []
            while not self.at("}"):
                fname = self.expect_ident("field name")
                self.expect(":")
                ftype = self.parse_type()
                default = None
                if self.match("="):
                    default = self.parse_expr()
                fields.append({"name": fname.value, "type": ftype, "default": default})
                if not self.match(","):
                    break
            self.expect("}")
            return self._node("struct_decl", tok, name=name.value, fields=fields)

        if value == "enum":
            self.advance()
            name = self.expect_ident("type name")
            self.expect("{")
            variants = []
            while not self.at("}"):
                vname = self.expect_ident("variant name")
                payload = []
                if self.match("("):
                    while not self.at(")"):
                        # Payloads may be `int` or named `balance: int`.
                        if self.peek().type == "IDENT" and self.peek(1).value == ":":
                            self.advance()  # field name (documentary)
                            self.advance()  # ':'
                        payload.append(self.parse_type())
                        if not self.match(","):
                            break
                    self.expect(")")
                variants.append({"name": vname.value, "payload": payload})
                if not self.match(","):
                    break
            self.expect("}")
            return self._node("enum_decl", tok, name=name.value, variants=variants)

        if value == "return":
            self.advance()
            expr = None
            if self._can_start_expr(self.peek()):
                expr = self.parse_expr()
            return self._node("return", tok, value=expr)

        if value == "break":
            self.advance()
            expr = None
            if self._can_start_expr(self.peek()):
                expr = self.parse_expr()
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

        expr = self.parse_expr()
        return self._node("exprstmt", tok, value=expr)

    def _can_start_expr(self, tok):
        if tok.type in ("INT", "FLOAT", "STRING"):
            return True
        if tok.value in ("-", "!", "(", "[", "fn", "if", "match", "loop", "not"):
            return True
        if tok.type == "IDENT" and tok.value not in (
            "let", "type", "enum", "else", "in", "while", "for",
        ):
            return True
        if tok.value == "{":
            return True
        return False

    def parse_fn_decl(self):
        tok = self.advance()  # 'fn'
        parts = [self.expect_ident("function name").value]
        while self.match("."):
            parts.append(self.expect_ident("method name").value)
        params = self.parse_params()
        return_type = None
        if self.match("->"):
            return_type = self.parse_type()
        if self.match("=>"):
            expr = self.parse_expr()
            return self._node("fn_decl", tok, name=".".join(parts), params=params,
                              return_type=return_type, body=expr, body_is_expr=True)
        body = self.parse_block()
        return self._node("fn_decl", tok, name=".".join(parts), params=params,
                          return_type=return_type, body=body, body_is_expr=False)

    def parse_params(self):
        self.expect("(")
        params = []
        while not self.at(")"):
            mutable = self.match("mut")
            move = False
            if self.match("move"):
                move = True
            pname = self.expect_ident("parameter name")
            ptype = None
            if self.match(":"):
                ptype = self.parse_type()
            default = None
            if self.match("="):
                default = self.parse_expr()
            params.append({
                "name": pname.value, "type": ptype, "mutable": mutable,
                "move": move, "default": default,
            })
            if not self.match(","):
                break
        self.expect(")")
        return params

    def parse_type(self):
        """Consume a type spelling and return it as a string."""
        tok = self.peek()
        parts = []
        if tok.value == "[":
            parts.append(self._consume_balanced("[", "]"))
        elif tok.type == "IDENT":
            parts.append(self.advance().value)
        elif tok.value == "(":
            parts.append(self._consume_balanced("(", ")"))
        else:
            self.error(f"expected a type but found {tok.describe()}", tok)
        # Generics like Vec<f64> or nested brackets.
        while self.peek().value in ("<", "["):
            opener = self.peek().value
            closer = ">" if opener == "<" else "]"
            parts.append(self._consume_balanced(opener, closer))
        return "".join(parts)

    def _consume_balanced(self, opener, closer):
        start = self.peek()
        if start.value != opener:
            self.error(f"expected {opener!r}", start)
        out = []
        depth = 0
        while True:
            tok = self.advance()
            out.append(tok.value)
            if tok.value == opener:
                depth += 1
            elif tok.value == closer:
                depth -= 1
                if depth == 0:
                    break
            if tok.type == "EOF":
                self.error(f"unterminated {opener!r} in type", start)
        return "".join(out)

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

    # -- expressions ------------------------------------------------------
    def parse_expr(self):
        return self.parse_assign()

    def parse_assign(self):
        left = self.parse_range()
        if self.peek().value in ASSIGN_OPS:
            tok = self.peek()
            if left["kind"] not in ("name", "index", "field"):
                self.error(
                    "invalid assignment target (can only assign to a variable, "
                    "index, or field)", tok)
            op = self.advance().value
            right = self.parse_assign()
            return self._node("assign", tok, op=op, target=left, value=right)
        return left

    def parse_range(self):
        left = self.parse_or()
        if self.peek().value in ("..", "..="):
            tok = self.advance()
            right = self.parse_or()
            return self._node("range", tok, start=left, end=right,
                              inclusive=(tok.value == "..="))
        return left

    def _binary_level(self, next_fn, ops):
        left = next_fn()
        while self.peek().value in ops:
            tok = self.advance()
            right = next_fn()
            left = self._node("binop", tok, op=tok.value, left=left, right=right)
        return left

    def parse_or(self):
        return self._binary_level(self.parse_and, ("or", "||"))

    def parse_and(self):
        return self._binary_level(self.parse_cmp, ("and", "&&"))

    def parse_cmp(self):
        return self._binary_level(
            self.parse_add, ("==", "!=", "<=", ">=", "<", ">"))

    def parse_add(self):
        return self._binary_level(self.parse_mul, ("+", "-"))

    def parse_mul(self):
        return self._binary_level(self.parse_pow, ("*", "/", "%", "@"))

    def parse_pow(self):
        base = self.parse_unary()
        if self.at("**"):
            tok = self.advance()
            exponent = self.parse_pow()
            return self._node("binop", tok, op="**", left=base, right=exponent)
        return base

    def parse_unary(self):
        tok = self.peek()
        if tok.value in ("!", "-", "not"):
            self.advance()
            operand = self.parse_unary()
            op = "!" if tok.value in ("!", "not") else "-"
            return self._node("unary", tok, op=op, operand=operand)
        return self.parse_postfix()

    def parse_postfix(self):
        node = self.parse_primary()
        while True:
            tok = self.peek()
            if tok.value == "(":
                args = self.parse_args()
                node = self._node("call", tok, func=node, args=args)
            elif tok.value == "[":
                self.advance()
                index = self.parse_expr()
                self.expect("]")
                node = self._node("index", tok, container=node, index=index)
            elif tok.value == ".":
                self.advance()
                name = self.expect_ident("field or method name")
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
            return self._node("string", tok, value=tok.value)

        value = tok.value

        if value == "true" or value == "false":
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
            return self.parse_lambda()

        if value == "(":
            self.advance()
            if self.match(")"):
                return self._node("unit", tok)
            first = self.parse_expr()
            if self.match(","):
                elems = [first]
                while not self.at(")"):
                    elems.append(self.parse_expr())
                    if not self.match(","):
                        break
                self.expect(")")
                return self._node("list", tok, elements=elems)
            self.expect(")")
            return first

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
            # Shorthand enum variant like `.Some(x)` — parsed, then the
            # interpreter rejects it with guidance (types must be explicit).
            self.advance()
            name = self.expect_ident("variant name")
            args = []
            if self.at("("):
                args = self.parse_args()
            return self._node("variant_shorthand", tok, name=name.value, args=args)

        if tok.type == "IDENT":
            # Struct literal look-ahead: Name '{' ident ':' ...
            if (
                self.peek(1).value == "{"
                and self.peek(2).type == "IDENT"
                and self.peek(2).value not in ("let", "fn", "return", "break", "continue")
                and self.peek(3).value == ":"
            ):
                return self.parse_struct_literal()
            self.advance()
            return self._node("name", tok, name=value)

        self.error(f"unexpected {tok.describe()}", tok)

    def parse_struct_literal(self):
        tok = self.advance()  # type name
        self.expect("{")
        fields = []
        while not self.at("}"):
            fname = self.expect_ident("field name")
            self.expect(":")
            fvalue = self.parse_expr()
            fields.append((fname.value, fvalue))
            if not self.match(","):
                break
        self.expect("}")
        return self._node("struct_lit", tok, type_name=tok.value, fields=fields)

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
        return self._node("if", tok, cond=cond, then=then_branch, otherwise=else_branch)

    def parse_match(self):
        tok = self.advance()  # 'match'
        scrutinee = self.parse_expr()
        self.expect("{")
        arms = []
        while not self.at("}"):
            pattern = self.parse_pattern()
            self.expect("=>")
            value = self.parse_expr()
            arms.append({"pattern": pattern, "value": value})
            self.match(",")
            self.skip_semis()
        self.expect("}")
        return self._node("match", tok, scrutinee=scrutinee, arms=arms)

    def parse_pattern(self):
        tok = self.peek()
        if tok.value == "_":
            self.advance()
            return {"kind": "wildcard"}
        if tok.value == "-" and self.peek(1).type in ("INT", "FLOAT"):
            self.advance()
            num = self.advance()
            val = int(num.value) if num.type == "INT" else float(num.value)
            return {"kind": "literal", "value": -val, "line": tok.line, "col": tok.col}
        if tok.type == "INT":
            self.advance()
            return {"kind": "literal", "value": int(tok.value), "line": tok.line, "col": tok.col}
        if tok.type == "FLOAT":
            self.advance()
            return {"kind": "literal", "value": float(tok.value), "line": tok.line, "col": tok.col}
        if tok.type == "STRING":
            self.advance()
            return {"kind": "literal", "value": tok.value, "line": tok.line, "col": tok.col}
        if tok.value in ("true", "false"):
            self.advance()
            return {"kind": "literal", "value": tok.value == "true", "line": tok.line, "col": tok.col}
        if tok.value == "[":
            self.advance()
            subs = []
            while not self.at("]"):
                subs.append(self.parse_pattern())
                if not self.match(","):
                    break
            self.expect("]")
            return {"kind": "listpat", "patterns": subs, "line": tok.line, "col": tok.col}
        if tok.type == "IDENT":
            self.advance()
            type_name = None
            variant = tok.value
            if self.match("."):
                type_name = tok.value
                variant = self.expect_ident("variant name").value
            subs = None
            if self.match("("):
                subs = []
                while not self.at(")"):
                    subs.append(self.parse_pattern())
                    if not self.match(","):
                        break
                self.expect(")")
            if type_name is not None:
                return {"kind": "enum", "type": type_name, "variant": variant,
                        "patterns": subs, "line": tok.line, "col": tok.col}
            if subs is not None:
                return {"kind": "ctor", "name": variant, "patterns": subs,
                        "line": tok.line, "col": tok.col}
            return {"kind": "binding", "name": variant, "line": tok.line, "col": tok.col}
        self.error(f"unexpected {tok.describe()} in pattern", tok)

    def parse_lambda(self):
        tok = self.advance()  # 'fn'
        params = self.parse_params()
        return_type = None
        if self.match("->"):
            return_type = self.parse_type()
        if self.match("=>"):
            expr = self.parse_expr()
            return self._node("lambda", tok, params=params, return_type=return_type,
                              body=expr, body_is_expr=True)
        body = self.parse_block()
        return self._node("lambda", tok, params=params, return_type=return_type,
                          body=body, body_is_expr=False)

    @staticmethod
    def _node(kind, tok, **fields):
        node = {"kind": kind, "line": tok.line, "col": tok.col}
        node.update(fields)
        return node


def parse(source):
    tokens = tokenize(source)
    parser = Parser(tokens)
    return parser.parse_program()


def parse_expression(source):
    """Parse a standalone expression (used for string interpolation)."""
    tokens = tokenize(source)
    parser = Parser(tokens)
    expr = parser.parse_expr()
    if parser.peek().type != "EOF":
        tok = parser.peek()
        raise ParseError(f"unexpected {tok.describe()} in interpolation", tok.line, tok.col)
    return expr
