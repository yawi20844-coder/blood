"""Errors for the Aegis language.

Every failure the interpreter can produce is an AegisError with a
source location.  There are no silent traps, no null dereferences,
and no undefined behaviour: if something goes wrong, the program
stops with a clear message and a non-zero exit code.
"""


class AegisError(Exception):
    """Base class for all Aegis errors. Carries a source location."""

    def __init__(self, message, line=None, col=None):
        super().__init__(message)
        self.message = message
        self.line = line
        self.col = col

    def __str__(self):
        loc = ""
        if self.line is not None:
            loc = f" (line {self.line}"
            if self.col is not None:
                loc += f", col {self.col}"
            loc += ")"
        return f"{self.message}{loc}"


class ParseError(AegisError):
    """Raised when source text cannot be tokenized or parsed."""


class SafeRuntimeError(AegisError):
    """Raised when a runtime safety check fails.

    Examples: division by zero, index out of bounds, assignment to an
    immutable variable, tensor shape mismatch, calling a method on
    the wrong type.  These are always clean, catchable errors.
    """
