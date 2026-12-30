#!/usr/bin/env python3
"""TITAN micro-benchmarks (0.1 bootstrap).

Measures interpreter vs native (C/gcc -O2) medians on identical
programs. Usage: python3 benchmarks/bench.py [--runs N]
Numbers are written to stdout; see BENCHMARKS.md for the recorded
run with hardware/compiler versions.
"""

import os
import statistics
import subprocess
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TITAN = os.path.join(ROOT, "titan")

PROGRAMS = {
    "fib24": '''module bench
fun fib(n: i64) -> i64 {
    if n < 2 { return n }
    fib(n - 1) + fib(n - 2)
}
fun main() -> void { print(fib(24)) }
''',
    "loopsum": '''module bench
fun main() -> void {
    let mut total: i64 = 0
    let mut i: i64 = 0
    while i < 2000000 {
        total += i % 7
        i += 1
    }
    print(total)
}
''',
    "strbuild": '''module bench
fun main() -> void {
    let mut s = ""
    let mut i: i64 = 0
    while i < 2000 {
        s += "x"
        i += 1
    }
    print(len(s))
}
''',
    "listpush": '''module bench
fun main() -> void {
    let mut xs: [i64] = []
    let mut i: i64 = 0
    while i < 200000 {
        xs.push(i)
        i += 1
    }
    print(len(xs))
}
''',
}


def time_median(fn, runs):
    samples = []
    for _ in range(runs):
        t0 = time.perf_counter()
        fn()
        samples.append(time.perf_counter() - t0)
    return statistics.median(samples)


def main():
    runs = 3
    if "--runs" in sys.argv:
        runs = int(sys.argv[sys.argv.index("--runs") + 1])
    print(f"TITAN benchmarks (median of {runs}):")
    print(f"{'program':<10} {'interp (s)':>12} {'native (s)':>12} "
          f"{'speedup':>8}  output")
    with tempfile.TemporaryDirectory() as td:
        for name, src in PROGRAMS.items():
            path = os.path.join(td, name + ".titan")
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(src)
            exe = os.path.join(td, name)
            build = subprocess.run([TITAN, "build", path, "-o", exe],
                                   capture_output=True, text=True)
            if build.returncode != 0:
                print(f"{name}: build failed\n{build.stderr}")
                continue
            out_i = subprocess.run([TITAN, "run", path],
                                   capture_output=True, text=True)
            out_n = subprocess.run([exe], capture_output=True,
                                   text=True)
            if out_i.stdout != out_n.stdout:
                print(f"{name}: MISMATCH interp={out_i.stdout!r} "
                      f"native={out_n.stdout!r}")
                continue
            t_interp = time_median(
                lambda: subprocess.run([TITAN, "run", path],
                                       capture_output=True, text=True),
                runs)
            t_native = time_median(
                lambda: subprocess.run([exe], capture_output=True,
                                       text=True),
                runs)
            speedup = t_interp / t_native if t_native > 0 else float("inf")
            print(f"{name:<10} {t_interp:>12.5f} {t_native:>12.5f} "
                  f"{speedup:>7.1f}x  {out_n.stdout.strip()}")


if __name__ == "__main__":
    main()
