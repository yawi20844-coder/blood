"""TITAN lexer.

Token kinds: IDENT (keywords are IDENTs matched by value), INT,
FLOAT, STR (value = list of parts: ('lit', str) | ('expr', source)),
operators/punctuation by literal value, EOF.
Every token carries 1-based line/col and the source filename.
"""

from diag import TitanError


class Token:
    __slots__ = ("type", "value", "line", "col")

    def __init__(self, type_, value, line, col):
        self.type = type_
        self.value = value
        self.line = line
        self.col = col

    def describe(self):
        if self.type == "EOF":
            return "end of file"
        if self.type == "STR":
            return "a string literal"
        return repr(self.value)

    def __repr__(self):
        return f"<{self.type} {self.value!r} @{self.line}:{self.col}>"


_MULTI = ("==", "!=", "<=", ">=", "&&", "||", "+=", "-=", "*=", "/=", "%=",
          "=>", "->", "..=", "..")
_SINGLE = set("+-*/%<>=!.,;:()[]{}")


def tokenize(source, filename):
    toks = []
    i = 0
    line = 1
    col = 1
    n = len(source)

    def err(msg, ln=None, cl=None):
        raise TitanError(msg, ln or line, cl or col, filename)

    def advance(k=1):
        nonlocal i, line, col
        for _ in range(k):
            if i < n and source[i] == "\n":
                line += 1
                col = 1
            else:
                col += 1
            i += 1

    while i < n:
        ch = source[i]
        if ch in " \t\r":
            advance()
            continue
        if ch == "\n":
            advance()
            continue
        start_line, start_col = line, col
        # comments
        if source.startswith("//", i):
            while i < n and source[i] != "\n":
                advance()
            continue
        if source.startswith("/*", i):
            advance(2)
            while i < n and not source.startswith("*/", i):
                advance()
            if i >= n:
                err("unterminated block comment", start_line, start_col)
            advance(2)
            continue
        # identifiers / keywords
        if ch.isalpha() or ch == "_":
            j = i
            while j < n and (source[j].isalnum() or source[j] == "_"):
                j += 1
            word = source[i:j]
            advance(j - i)
            toks.append(Token("IDENT", word, start_line, start_col))
            continue
        # numbers
        if ch.isdigit():
            j = i
            while j < n and (source[j].isdigit() or source[j] == "_"):
                j += 1
            is_float = False
            if (j < n and source[j] == "." and j + 1 < n
                    and source[j + 1].isdigit()):
                is_float = True
                j += 1
                while j < n and (source[j].isdigit() or source[j] == "_"):
                    j += 1
            text = source[i:j].replace("_", "")
            advance(j - i)
            toks.append(Token("FLOAT" if is_float else "INT",
                              float(text) if is_float else int(text),
                              start_line, start_col))
            continue
        # strings with ${...} interpolation
        if ch == '"':
            advance()
            parts = []
            buf = []
            closed = False
            while i < n:
                c = source[i]
                if c == '"':
                    advance()
                    closed = True
                    break
                if c == "\n":
                    err("unterminated string literal", start_line, start_col)
                if c == "\\":
                    if i + 1 >= n:
                        err("unterminated string literal", start_line, start_col)
                    esc = source[i + 1]
                    mapping = {"n": "\n", "t": "\t", "r": "\r",
                               "\\": "\\", '"': '"', "$": "$"}
                    if esc not in mapping:
                        err(f"unknown escape `\\{esc}` in string literal")
                    buf.append(mapping[esc])
                    advance(2)
                    continue
                if c == "$" and i + 1 < n and source[i + 1] == "{":
                    if buf:
                        parts.append(("lit", "".join(buf)))
                        buf = []
                    advance(2)
                    depth = 1
                    expr_start = i
                    while i < n and depth:
                        c2 = source[i]
                        if c2 == "{":
                            depth += 1
                        elif c2 == "}":
                            depth -= 1
                            if depth == 0:
                                break
                        elif c2 == '"':
                            # skip nested string (no interpolation nesting)
                            advance()
                            while i < n and source[i] != '"':
                                if source[i] == "\\":
                                    advance()
                                if i < n:
                                    advance()
                        if i < n:
                            advance()
                    if depth:
                        err("unterminated `${...}` interpolation",
                            start_line, start_col)
                    parts.append(("expr", source[expr_start:i]))
                    advance()  # closing brace
                    continue
                buf.append(c)
                advance()
            if not closed:
                err("unterminated string literal", start_line, start_col)
            if buf or not parts:
                parts.append(("lit", "".join(buf)))
            toks.append(Token("STR", parts, start_line, start_col))
            continue
        # operators / punctuation (longest match)
        matched = None
        for op in _MULTI:
            if source.startswith(op, i):
                matched = op
                break
        if matched:
            advance(len(matched))
            toks.append(Token(matched, matched, start_line, start_col))
            continue
        if ch in _SINGLE:
            advance()
            toks.append(Token(ch, ch, start_line, start_col))
            continue
        err(f"unexpected character {ch!r}")
    toks.append(Token("EOF", "", line, col))
    return toks
