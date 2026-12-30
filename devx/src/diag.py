"""Diagnostics for the DEVX compiler.

Every error carries a source span (file, line, column).  The checker
collects warnings (currently: unreachable match arms) separately so
they never suppress real errors.
"""


class DevxError(Exception):
    """A user-facing compiler/interpreter error with a location."""

    def __init__(self, message, line=None, col=None, filename=None):
        super().__init__(message)
        self.message = message
        self.line = line
        self.col = col
        self.filename = filename

    def __str__(self):
        loc = ""
        if self.line is not None:
            where = f"line {self.line}"
            if self.col is not None:
                where += f", col {self.col}"
            if self.filename:
                where = f"{self.filename}:{where}"
            loc = f" ({where})"
        return f"{self.message}{loc}"


def span_of(node):
    if isinstance(node, dict):
        return node.get("line"), node.get("col")
    return None, None


class Diagnostics:
    """Collects warnings emitted during checking."""

    def __init__(self):
        self.warnings = []

    def warn(self, message, node=None, filename=None):
        line, col = span_of(node)
        self.warnings.append(DevxError(message, line, col, filename))

    def render_warnings(self):
        return "".join(f"warning: {w}\n" for w in self.warnings)
