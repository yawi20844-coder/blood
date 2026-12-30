"""DEVX benchmark harness (reproducible, honest).

Measures, on this machine:
  * devxc check / build wall time (bootstrap Python overhead included)
  * interpreter (dev backend) vs native (prod backend) vs Python vs C
    reference runtimes for loopsum and fib workloads
  * native binary size

Outputs bench/results.json and prints a summary table.  Blood is
recorded as BLOCKED (no Clang 16+ in this sandbox; see
DEVX_BENCHMARKS.md) — no numbers are invented for it.

Usage: python3 bench/bench.py
"""

import json
import os
import statistics
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BENCH = Path(__file__).resolve().parent
DEVXC = ROOT / "devxc"


def timed(cmd, runs=3, timeout=300):
    samples = []
    stdout = ""
    for _ in range(runs):
        start = time.perf_counter()
        proc = subprocess.run(cmd, capture_output=True, text=True,
                              timeout=timeout)
        samples.append(time.perf_counter() - start)
        if proc.returncode != 0:
            raise RuntimeError(f"command failed: {cmd}\n{proc.stderr}")
        stdout = proc.stdout
    return statistics.median(samples), stdout


def build_native(src, out):
    proc = subprocess.run(
        [sys.executable, str(DEVXC), "build", str(src), "-o", str(out)],
        capture_output=True, text=True, timeout=300)
    if proc.returncode != 0:
        raise RuntimeError(f"build failed for {src}:\n{proc.stderr}")
    return out


def main():
    results = {"workloads": {}, "compiler": {}, "binary_bytes": {}}
    tmp = BENCH / ".tmp"
    tmp.mkdir(exist_ok=True)

    # --- compiler timings -------------------------------------------
    med, _ = timed([sys.executable, str(DEVXC), "check",
                    str(ROOT / "examples" / "bank.devx")], runs=3)
    results["compiler"]["check_bank_devx_s"] = med
    med, _ = timed([sys.executable, str(DEVXC), "build",
                    str(ROOT / "examples" / "bank.devx"),
                    "-o", str(tmp / "bank_bench")], runs=1)
    results["compiler"]["build_bank_devx_s"] = med

    # --- loopsum ------------------------------------------------------
    n = "500000"
    runs = {}
    med, out = timed([sys.executable, str(DEVXC), "run",
                      str(BENCH / "loopsum.devx"), "--", n], runs=1)
    runs["devx_interpreter_s"] = med
    expected = out.strip()
    exe = build_native(BENCH / "loopsum.devx", tmp / "loopsum_native")
    med, out2 = timed([str(exe), n], runs=3)
    runs["devx_native_s"] = med
    med, out3 = timed([sys.executable, str(BENCH / "bench_ref.py"),
                       "loopsum", n], runs=3)
    runs["python_s"] = med
    assert out2.strip() == expected == out3.strip(), (out2, expected, out3)
    results["binary_bytes"]["loopsum_native"] = exe.stat().st_size
    results["workloads"]["loopsum_500k"] = runs

    # --- fib ------------------------------------------------------------
    runs = {}
    med, out = timed([sys.executable, str(DEVXC), "run",
                      str(BENCH / "fib.devx")], runs=1)
    runs["devx_interpreter_s"] = med
    expected = out.strip()
    exe = build_native(BENCH / "fib.devx", tmp / "fib_native")
    med, out2 = timed([str(exe)], runs=5)
    runs["devx_native_s"] = med
    med, out3 = timed([sys.executable, str(BENCH / "bench_ref.py"), "fib"],
                      runs=1)
    runs["python_s"] = med
    assert out2.strip() == expected == out3.strip(), (out2, expected, out3)
    results["binary_bytes"]["fib_native"] = exe.stat().st_size
    results["workloads"]["fib24"] = runs

    # --- C reference (hand-written, gcc -O2) ----------------------------
    c_src = BENCH / "bench_ref.c"
    c_exe = tmp / "bench_ref_c"
    subprocess.run(["gcc", "-O2", str(c_src), "-o", str(c_exe)],
                   check=True, capture_output=True, timeout=120)
    med, out4 = timed([str(c_exe)], runs=5)
    results["workloads"]["fib24"]["c_reference_s"] = med
    assert out4.strip() == expected
    results["binary_bytes"]["c_reference_fib"] = c_exe.stat().st_size

    results["blood"] = "BLOCKED: no blood binary and no Clang 16+ in sandbox"
    out_path = BENCH / "results.json"
    out_path.write_text(json.dumps(results, indent=2), encoding="utf-8")
    print(json.dumps(results, indent=2))
    print(f"\nwrote {out_path}")


if __name__ == "__main__":
    main()
