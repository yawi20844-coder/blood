"""Reference implementations for DEVX benchmarks (plain Python)."""

import sys


def loopsum(n):
    total = 0
    for i in range(1, n + 1):
        total = total + i
    print(total)


def fib(n):
    if n < 2:
        return n
    return fib(n - 1) + fib(n - 2)


if __name__ == "__main__":
    which = sys.argv[1]
    if which == "loopsum":
        loopsum(int(sys.argv[2]) if len(sys.argv) > 2 else 500000)
    elif which == "fib":
        print(fib(24))
