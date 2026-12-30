"""Lexer for Aegis.

Tokens are simple: numbers, strings (raw contents, interpolation is
handled by the interpreter), identifiers/keywords and operators.
`#` and `//` start line comments.  Files may start with a `#!` shebang
line (it is just a `#` comment).
"""

from dataclasses import dataclass

from errors import ParseError

KEYWORDS = {
    "let", "mut", "move", "fn", "if", "else", "while", "for", "in",
    "loop", "break", "continue", "return", "match", "true", "false",
    "and", "or", "not", "type", "enum",
}

# Longest-first so prefix matching picks '..=' over '..' over '.'.
MULTI_OPS = [
    "**", "=>", "->", "==", "!=", "<=", ">=", "&&", "||",
    "+=", "-=", "*=", "/=", "..=", "..",
]
SINGLE_OPS = set("+-*/%@=<>!,:.()[]{};")


@dataclass
class Token:
    type: str  # INT, FLOAT, STRING, IDENT, OP, EOF
    value: str
    line: int
    col: int

    def describe(self):
        if self.type == "EOF":
            return "end of file"
        return repr(self.value)


def tokenize(source):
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

        # Whitespace.
        if ch in " \t\r\n":
            advance()
            continue

        # Comments: `# ...` (also covers shebang) and `// ...`.
        if ch == "#" or (ch == "/" and i + 1 < n and source[i + 1] == "/"):
            while i < n and source[i] != "\n":
                advance()
            continue

        tok_line, tok_col = line, col

        # Numbers (int or float). `1..5` must stay int, '..', int.
        if ch.isdigit():
            start = i
            while i < n and (source[i].isdigit() or source[i] == "_"):
                advance()
            is_float = False
            if (
                i < n and source[i] == "."
                and i + 1 < n and source[i + 1].isdigit()
            ):
                is_float = True
                advance()  # consume '.'
                while i < n and (source[i].isdigit() or source[i] == "_"):
                    advance()
            text = source[start:i].replace("_", "")
            tokens.append(Token("FLOAT" if is_float else "INT", text, tok_line, tok_col))
            continue

        # Strings: keep the raw contents (escapes and ${...} intact).
        if ch == '"':
            advance()  # opening quote
            raw = []
            closed = False
            while i < n:
                c = source[i]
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
                raw.append(c)
                advance()
            if not closed:
                raise ParseError("unterminated string", tok_line, tok_col)
            tokens.append(Token("STRING", "".join(raw), tok_line, tok_col))
            continue

        # Identifiers / keywords.
        if ch.isalpha() or ch == "_":
            start = i
            while i < n and (source[i].isalnum() or source[i] == "_"):
                advance()
            tokens.append(Token("IDENT", source[start:i], tok_line, tok_col))
            continue

        # Operators (longest match first).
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

        raise ParseError(f"unexpected character {ch!r}", tok_line, tok_col)

    tokens.append(Token("EOF", "", line, col))
    return tokens
