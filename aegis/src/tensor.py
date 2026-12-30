"""Tensors for Aegis.

A Tensor is an immutable, shape-checked block of floating point
numbers.  Every operation validates shapes and raises a clean
SafeRuntimeError on mismatch — no silent corruption, no out-of-bounds
reads, no undefined behaviour.  Operations return new tensors;
to "update" a tensor you rebind a `let mut` variable.

Only 1-D and 2-D tensors are created directly by users, but the
internals support scalars and broadcasting along trailing axes.
"""

import math
import random

from errors import SafeRuntimeError


def _shape_of(data, line=None, col=None):
    """Validate that nested lists are rectangular; return the shape."""
    if not isinstance(data, list):
        return ()
    if len(data) == 0:
        return (0,)
    first = _shape_of(data[0], line, col)
    for item in data[1:]:
        if _shape_of(item, line, col) != first:
            raise SafeRuntimeError(
                "tensor data must be rectangular (ragged rows are not allowed)",
                line, col,
            )
    return (len(data),) + first


def _flatten(data):
    if isinstance(data, list):
        out = []
        for item in data:
            out.extend(_flatten(item))
        return out
    return [data]


def _broadcast_shape(a, b, line=None, col=None):
    """Broadcast two shapes following trailing-axis rules (like NumPy)."""
    result = []
    la, lb = len(a), len(b)
    for i in range(1, max(la, lb) + 1):
        da = a[-i] if i <= la else 1
        db = b[-i] if i <= lb else 1
        if da == db:
            result.append(da)
        elif da == 1:
            result.append(db)
        elif db == 1:
            result.append(da)
        else:
            raise SafeRuntimeError(
                f"tensor shapes {list(a)} and {list(b)} cannot be broadcast together",
                line, col,
            )
    return tuple(reversed(result))


class Tensor:
    __slots__ = ("data", "shape")

    def __init__(self, data, shape=None, line=None, col=None):
        # data: nested lists of floats, or a single float for a scalar.
        if isinstance(data, (int, float)) and not isinstance(data, bool):
            self.data = float(data)
            self.shape = ()
            return
        if not isinstance(data, list):
            raise SafeRuntimeError("tensor data must be a number or a nested list of numbers", line, col)
        shape = _shape_of(data, line, col)
        if len(shape) > 3:
            raise SafeRuntimeError("tensors support at most 3 dimensions", line, col)
        self.data = self._to_floats(data, line, col)
        self.shape = shape

    def _to_floats(self, data, line, col):
        if isinstance(data, list):
            return [self._to_floats(v, line, col) for v in data]
        if isinstance(data, bool) or not isinstance(data, (int, float)):
            raise SafeRuntimeError("tensor elements must be numbers", line, col)
        return float(data)

    # -- constructors -------------------------------------------------
    @classmethod
    def from_nested(cls, data, line=None, col=None):
        return cls(data, line=line, col=col)

    @classmethod
    def filled(cls, shape, value, line=None, col=None):
        if isinstance(shape, int):
            shape = [shape]
        if (
            not isinstance(shape, list)
            or any(isinstance(d, bool) or not isinstance(d, int) or d < 0 for d in shape)
            or not (1 <= len(shape) <= 3)
        ):
            raise SafeRuntimeError("shape must be a list of 1 to 3 non-negative integers", line, col)

        def build(dims):
            if not dims:
                return float(value)
            return [build(dims[1:]) for _ in range(dims[0])]

        t = cls.__new__(cls)
        t.data = build(list(shape))
        t.shape = tuple(shape)
        return t

    @classmethod
    def random_normal(cls, shape, seed, line=None, col=None):
        shape_list = shape
        rng = random.Random(seed)

        def build(dims):
            if not dims:
                return rng.gauss(0.0, 1.0)
            return [build(dims[1:]) for _ in range(dims[0])]

        if isinstance(shape_list, int):
            shape_list = [shape_list]
        if not isinstance(shape_list, list) or any(
            isinstance(d, bool) or not isinstance(d, int) or d < 0 for d in shape_list
        ):
            raise SafeRuntimeError("shape must be a list of integers", line, col)
        t = cls.__new__(cls)
        t.data = build(list(shape_list))
        t.shape = tuple(shape_list)
        return t

    @classmethod
    def eye(cls, n, line=None, col=None):
        if isinstance(n, bool) or not isinstance(n, int) or n < 0:
            raise SafeRuntimeError("eye() expects a non-negative integer size", line, col)
        t = cls.__new__(cls)
        t.data = [[1.0 if i == j else 0.0 for j in range(n)] for i in range(n)]
        t.shape = (n, n)
        return t

    # -- basic accessors ----------------------------------------------
    def flat(self):
        return _flatten(self.data)

    def size(self):
        total = 1
        for d in self.shape:
            total *= d
        return total if self.shape else 1

    def clone(self):
        def copy(data):
            if isinstance(data, list):
                return [copy(v) for v in data]
            return data
        t = Tensor.__new__(Tensor)
        t.data = copy(self.data)
        t.shape = self.shape
        return t

    def tolist(self):
        def copy(data):
            if isinstance(data, list):
                return [copy(v) for v in data]
            return data
        return copy(self.data)

    def __repr__(self):
        return f"tensor({self.data!r})"

    # -- elementwise ops with broadcasting ----------------------------
    def _elementwise(self, other, fn, line=None, col=None):
        """Apply fn elementwise against a Tensor or scalar number."""
        if isinstance(other, (int, float)) and not isinstance(other, bool):
            def rec(data):
                if isinstance(data, list):
                    return [rec(v) for v in data]
                return fn(data, float(other))
            t = Tensor.__new__(Tensor)
            t.data = rec(self.data)
            t.shape = self.shape
            return t
        if not isinstance(other, Tensor):
            raise SafeRuntimeError("expected a tensor or a number", line, col)
        target = _broadcast_shape(self.shape, other.shape, line, col)

        def pick(data, shape, coords, target_shape):
            # Map target coords back into this tensor's coordinates.
            offset = len(target_shape) - len(shape)
            idx = []
            for j, dim in enumerate(shape):
                c = coords[offset + j]
                idx.append(0 if dim == 1 else c)
            value = data
            for k in idx:
                value = value[k]
            return value

        def build(dims_left, prefix):
            if dims_left == 0:
                a = pick(self.data, self.shape, prefix, target)
                b = pick(other.data, other.shape, prefix, target)
                return fn(a, b)
            return [
                build(dims_left - 1, prefix + [i])
                for i in range(target[len(target) - dims_left])
            ]

        t = Tensor.__new__(Tensor)
        t.data = build(len(target), [])
        t.shape = target
        return t

    def add(self, other, line=None, col=None):
        return self._elementwise(other, lambda a, b: a + b, line, col)

    def sub(self, other, line=None, col=None):
        return self._elementwise(other, lambda a, b: a - b, line, col)

    def mul(self, other, line=None, col=None):
        return self._elementwise(other, lambda a, b: a * b, line, col)

    def div(self, other, line=None, col=None):
        def safe_div(a, b):
            if b == 0.0:
                raise SafeRuntimeError("division by zero in tensor operation", line, col)
            return a / b
        return self._elementwise(other, safe_div, line, col)

    def negated(self):
        return self._elementwise(-1.0, lambda a, b: a * b)

    # -- matrix ops -----------------------------------------------------
    def matmul(self, other, line=None, col=None):
        if not isinstance(other, Tensor):
            raise SafeRuntimeError("@ (matmul) expects two tensors", line, col)
        a, b = self.shape, other.shape
        if len(a) == 2 and len(b) == 2:
            if a[1] != b[0]:
                raise SafeRuntimeError(
                    f"matmul shape mismatch: {list(a)} @ {list(b)} "
                    f"(inner dimensions {a[1]} and {b[0]} differ)",
                    line, col,
                )
            rows, inner, cols = a[0], a[1], b[1]
            data = [
                [
                    sum(self.data[i][k] * other.data[k][j] for k in range(inner))
                    for j in range(cols)
                ]
                for i in range(rows)
            ]
            t = Tensor.__new__(Tensor)
            t.data = data
            t.shape = (rows, cols)
            return t
        if len(a) == 1 and len(b) == 1:
            if a[0] != b[0]:
                raise SafeRuntimeError(
                    f"dot product shape mismatch: {list(a)} and {list(b)}", line, col,
                )
            total = sum(x * y for x, y in zip(self.data, other.data))
            t = Tensor.__new__(Tensor)
            t.data = float(total)
            t.shape = ()
            return t
        if len(a) == 2 and len(b) == 1:
            if a[1] != b[0]:
                raise SafeRuntimeError(
                    f"matmul shape mismatch: {list(a)} @ {list(b)}", line, col,
                )
            data = [[sum(self.data[i][k] * other.data[k] for k in range(a[1]))] for i in range(a[0])]
            t = Tensor.__new__(Tensor)
            t.data = data
            t.shape = (a[0], 1)
            return t
        if len(a) == 1 and len(b) == 2:
            if a[0] != b[0]:
                raise SafeRuntimeError(
                    f"matmul shape mismatch: {list(a)} @ {list(b)}", line, col,
                )
            data = [[sum(self.data[k] * other.data[k][j] for k in range(a[0])) for j in range(b[1])]]
            t = Tensor.__new__(Tensor)
            t.data = data
            t.shape = (1, b[1])
            return t
        raise SafeRuntimeError(
            f"matmul is not defined for shapes {list(a)} and {list(b)}", line, col,
        )

    def transpose(self, line=None, col=None):
        if len(self.shape) != 2:
            raise SafeRuntimeError(
                f"transpose() expects a 2-D tensor, got shape {list(self.shape)}", line, col,
            )
        rows, cols = self.shape
        data = [[self.data[i][j] for i in range(rows)] for j in range(cols)]
        t = Tensor.__new__(Tensor)
        t.data = data
        t.shape = (cols, rows)
        return t

    # -- activations / reductions --------------------------------------
    def _map(self, fn):
        def rec(data):
            if isinstance(data, list):
                return [rec(v) for v in data]
            return fn(data)
        t = Tensor.__new__(Tensor)
        t.data = rec(self.data)
        t.shape = self.shape
        return t

    def relu(self):
        return self._map(lambda x: x if x > 0.0 else 0.0)

    def sigmoid(self):
        def sig(x):
            if x >= 0:
                return 1.0 / (1.0 + math.exp(-x))
            e = math.exp(x)
            return e / (1.0 + e)
        return self._map(sig)

    def tanh(self):
        return self._map(math.tanh)

    def softmax(self, line=None, col=None):
        """Softmax over the last axis (stable implementation)."""
        if len(self.shape) == 1:
            m = max(self.data) if self.data else 0.0
            exps = [math.exp(x - m) for x in self.data]
            total = sum(exps)
            if total == 0.0:
                raise SafeRuntimeError("softmax over an empty tensor", line, col)
            t = Tensor.__new__(Tensor)
            t.data = [e / total for e in exps]
            t.shape = self.shape
            return t
        if len(self.shape) == 2:
            rows = []
            for row in self.data:
                m = max(row) if row else 0.0
                exps = [math.exp(x - m) for x in row]
                total = sum(exps)
                if total == 0.0:
                    raise SafeRuntimeError("softmax over an empty row", line, col)
                rows.append([e / total for e in exps])
            t = Tensor.__new__(Tensor)
            t.data = rows
            t.shape = self.shape
            return t
        raise SafeRuntimeError("softmax() expects a 1-D or 2-D tensor", line, col)

    def sum_all(self):
        return float(sum(self.flat()))

    def mean_all(self, line=None, col=None):
        values = self.flat()
        if not values:
            raise SafeRuntimeError("mean of an empty tensor", line, col)
        return sum(values) / len(values)

    def max_all(self, line=None, col=None):
        values = self.flat()
        if not values:
            raise SafeRuntimeError("max of an empty tensor", line, col)
        return float(max(values))

    def min_all(self, line=None, col=None):
        values = self.flat()
        if not values:
            raise SafeRuntimeError("min of an empty tensor", line, col)
        return float(min(values))

    # -- indexing --------------------------------------------------------
    def index(self, idx, line=None, col=None):
        """Return the sub-tensor / scalar at one index along axis 0."""
        if isinstance(idx, bool) or not isinstance(idx, int):
            raise SafeRuntimeError("tensor indices must be integers", line, col)
        if len(self.shape) == 0:
            raise SafeRuntimeError("cannot index a scalar tensor", line, col)
        dim = self.shape[0]
        if idx < 0 or idx >= dim:
            raise SafeRuntimeError(
                f"tensor index {idx} out of bounds for axis with size {dim}", line, col,
            )
        part = self.data[idx]
        t = Tensor.__new__(Tensor)
        t.data = part
        t.shape = self.shape[1:]
        return t

    def equals(self, other):
        if not isinstance(other, Tensor):
            return False
        if self.shape != other.shape:
            return False
        return all(a == b for a, b in zip(self.flat(), other.flat()))
