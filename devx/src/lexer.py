"""Lexer for DEVX.

Produces tokens with (line, col) spans.  String literals keep their
raw contents; `${...}` interpolation segments are split here so the
parser can parse embedded expressions properly.

Comments: `//` to end of line.  A `.devx` file may start with a
`#!...` shebang line (treated as a comment).
"""

from dataclasses import dataclass

from diag import DevxError

KEYWORDS = {
    "module", "const", "type", "enum", "fn", "let", "mut", "move", "ref",
    "if", "else", "while", "for", "in", "loop", "break", "continue",
    "return", "match", "true", "false", "and", "or", "not",
}

# Longest-first for correct prefix matching (`..=` before `..` before `.`).
MULTI_OPS = [
    "**", "=>", "->", "==", "!=", "<=", ">=", "&&", "||",
    "+=", "-=", "*=", "/=", "..=", "..",
]
SINGLE_OPS = set("+-*/%<>=!:,.()[]{};|")


@dataclass
class Token:
    type: str  # INT FLOAT STRING IDENT OP EOF
    value: str
    line: int
    col: int

    def describe(self):
        if self.type == "EOF":
            return "end of file"
        return repr(self.value)


def tokenize(source, filename=None):
    tokens = []
    i = 0
    line = 1
    col = 1
    n = len(source)

    def advance(count=1):
        nonlocal i, line, col
        for _ in range(count):
            if i < n and source[i] == "\n":
                line += 1
                col = 1
            else:
                col += 1
            i += 1

    while i < n:
        ch = source[i]

        if ch in " \t\r\n":
            advance()
            continue

        # Shebang (first line only) and // comments.
        if ch == "#" and line == 1 and col == 1:
            while i < n and source[i] != "\n":
                advance()
            continue
        if ch == "/" and i + 1 < n and source[i + 1] == "/":
            while i < n and source[i] != "\n":
                advance()
            continue

        tok_line, tok_col = line, col

        # Numbers.
        if ch.isdigit():
            start = i
            while i < n and (source[i].isdigit() or source[i] == "_"):
                advance()
            is_float = False
            # After a `.` (field access) digits are a tuple index, not a
            # float: `t.1.0` must lex as INT OP INT, not FLOAT 1.0.
            prev_is_dot = (tokens and tokens[-1].type == "OP"
                           and tokens[-1].value == ".")
            if not prev_is_dot and i < n and source[i] == "." \
                    and i + 1 < n and source[i + 1].isdigit():
                is_float = True
                advance()
                while i < n and (source[i].isdigit() or source[i] == "_"):
                    advance()
            text = source[start:i].replace("_", "")
            tokens.append(Token("FLOAT" if is_float else "INT", text, tok_line, tok_col))
            continue

        # Strings: emit STRING token whose value is the raw inner text.
        # Inside ${...} interpolation, nested strings and braces are
        # tracked so `"${"inner"}"` scans correctly.
        if ch == '"':
            advance()
            raw = []
            closed = False
            depth = 0
            in_inner_str = False
            while i < n:
                c = source[i]
                if depth == 0:
                    if c == '"':
                        advance()
                        closed = True
                        break
                    if c == "\n":
                        break
                    if c == "\\":
                        if i + 1 >= n:
                            break
                        raw.append(source[i:i + 2])
                        advance(2)
                        continue
                    if c == "$" and i + 1 < n and source[i + 1] == "{":
                        raw.append("${")
                        advance(2)
                        depth = 1
                        continue
                    raw.append(c)
                    advance()
                    continue
                # depth >= 1: inside interpolation
                if in_inner_str:
                    if c == "\\" and i + 1 < n:
                        raw.append(source[i:i + 2])
                        advance(2)
                        continue
                    if c == '"':
                        in_inner_str = False
                    raw.append(c)
                    advance()
                    continue
                if c == '"':
                    in_inner_str = True
                elif c == "{":
                    depth += 1
                elif c == "}":
                    depth -= 1
                raw.append(c)
                advance()
            if not closed:
                raise DevxError("unterminated string literal", tok_line, tok_col, filename)
            tokens.append(Token("STRING", "".join(raw), tok_line, tok_col))
            continue

        # Identifiers / keywords.
        if ch.isalpha() or ch == "_":
            start = i
            while i < n and (source[i].isalnum() or source[i] == "_"):
                advance()
            tokens.append(Token("IDENT", source[start:i], tok_line, tok_col))
            continue

        matched = None
        for op in MULTI_OPS:
            if source.startswith(op, i):
                matched = op
                break
        if matched is not None:
            tokens.append(Token("OP", matched, tok_line, tok_col))
            advance(len(matched))
            continue
        if ch in SINGLE_OPS:
            tokens.append(Token("OP", ch, tok_line, tok_col))
            advance()
            continue

        raise DevxError(f"unexpected character {ch!r}", tok_line, tok_col, filename)

    tokens.append(Token("EOF", "", line, col))
    return tokens


ESCAPES = {"n": "\n", "t": "\t", "r": "\r", "0": "\0", '"': '"', "\\": "\\"}


def unescape(raw, line=None, col=None, filename=None):
    out = []
    i = 0
    while i < len(raw):
        ch = raw[i]
        if ch == "\\" and i + 1 < len(raw):
            nxt = raw[i + 1]
            if nxt == "$":
                out.append("$")
            elif nxt in ESCAPES:
                out.append(ESCAPES[nxt])
            else:
                raise DevxError(f"unknown escape sequence \\{nxt}", line, col, filename)
            i += 2
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def split_interpolation(raw, line=None, col=None, filename=None):
    """Split raw string contents into [('lit', text) | ('expr', source)]."""
    parts = []
    buf = []
    i = 0
    n = len(raw)
    while i < n:
        ch = raw[i]
        if ch == "\\" and i + 1 < n:
            buf.append(raw[i:i + 2])
            i += 2
            continue
        if ch == "$" and i + 1 < n and raw[i + 1] == "{":
            if buf:
                parts.append(("lit", unescape("".join(buf), line, col, filename)))
                buf = []
            depth = 1
            j = i + 2
            in_str = False
            esc = False
            while j < n and depth > 0:
                c = raw[j]
                if in_str:
                    if esc:
                        esc = False
                    elif c == "\\":
                        esc = True
                    elif c == '"':
                        in_str = False
                else:
                    if c == '"':
                        in_str = True
                    elif c == "{":
                        depth += 1
                    elif c == "}":
                        depth -= 1
                        if depth == 0:
                            break
                j += 1
            if depth != 0:
                raise DevxError("unterminated '${' in string interpolation",
                                line, col, filename)
            parts.append(("expr", raw[i + 2:j]))
            i = j + 1
            continue
        buf.append(ch)
        i += 1
    if buf:
        parts.append(("lit", unescape("".join(buf), line, col, filename)))
    return parts
