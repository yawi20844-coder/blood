"""TITAN diagnostics: source spans, error type, warning collection."""


class TitanError(Exception):
    def __init__(self, message, line=None, col=None, file=None):
        super().__init__(message)
        self.message = message
        self.line = line
        self.col = col
        self.file = file

    def __str__(self):
        loc = ""
        if self.file and self.line:
            loc = f" ({self.file}:{self.line}, col {self.col})"
        elif self.line:
            loc = f" (line {self.line}, col {self.col})"
        return f"titan: error: {self.message}{loc}"


def err(message, node=None):
    if isinstance(node, dict):
        return TitanError(message, node.get("line"), node.get("col"),
                          node.get("file"))
    return TitanError(message)


class Diag:
    """Collects non-fatal warnings (unused bindings, shadowing)."""

    def __init__(self):
        self.warnings = []  # (message, line, col, file)

    def warn(self, message, node=None):
        if isinstance(node, dict):
            self.warnings.append((message, node.get("line"),
                                  node.get("col"), node.get("file")))
        else:
            self.warnings.append((message, None, None, None))

    def render_warnings(self):
        out = []
        for msg, line, col, file in self.warnings:
            loc = f" ({file}:{line}, col {col})" if file and line else ""
            out.append(f"warning: {msg}{loc}\n")
        return "".join(out)
