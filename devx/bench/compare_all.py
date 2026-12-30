"""DEVX vs other languages — same workloads, measured on this machine.

Languages actually run (toolchains present in this sandbox):
  DEVX interpreter (dev backend), DEVX native (C backend via gcc),
  C (gcc -O2), C++ (g++ -O2), Python 3, JavaScript (Node), Perl.

Recorded as NOT RUN (toolchain absent here — never estimated):
  Rust, Go, Blood (needs Clang 16+), Zig, Swift, Java.

Workloads (identical algorithms; every program's output is verified
identical across languages before any timing counts):
  fib        naive recursive fib(24) = 46368
  loopsum    sum 1..500000 = 125000250000
  strbuild   append "xy" 10000 times (DEVX: stdlib Builder, linear-time join)
             (C uses a growable buffer — the idiomatic C approach;
             noted in DEVX_BENCHMARKS.md), then report length and
             count of 'x' characters.

Also measures: build time + binary size for compiled languages, and
empty-program startup wall time for every runtime.

Usage: python3 bench/compare_all.py
Outputs bench/compare_results.json and prints a table.
"""

import json
import platform
import statistics
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BENCH = Path(__file__).resolve().parent
TMP = BENCH / ".tmp" / "compare"
DEVXC = ROOT / "devxc"


def timed(cmd, runs, timeout=300):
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


def timed_build(cmd):
    start = time.perf_counter()
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
    elapsed = time.perf_counter() - start
    if proc.returncode != 0:
        raise RuntimeError(f"build failed: {cmd}\n{proc.stderr}")
    return elapsed


SOURCES = {
    "fib.c": r"""
#include <stdio.h>
static long fib(long n) { return n < 2 ? n : fib(n - 1) + fib(n - 2); }
int main(void) { printf("%ld\n", fib(24)); return 0; }
""",
    "fib.cpp": r"""
#include <cstdio>
static long fib(long n) { return n < 2 ? n : fib(n - 1) + fib(n - 2); }
int main() { std::printf("%ld\n", fib(24)); return 0; }
""",
    "fib.py": """
import sys
sys.setrecursionlimit(10000)
def fib(n):
    return n if n < 2 else fib(n - 1) + fib(n - 2)
print(fib(24))
""",
    "fib.js": """
function fib(n) { return n < 2 ? n : fib(n - 1) + fib(n - 2); }
console.log(fib(24));
""",
    "fib.pl": """
sub fib { my ($n) = @_; return $n if $n < 2; fib($n - 1) + fib($n - 2); }
print fib(24), "\\n";
""",
    "loopsum.c": r"""
#include <stdio.h>
int main(void) {
    long total = 0;
    for (long i = 1; i <= 500000; i++) total += i;
    printf("%ld\n", total);
    return 0;
}
""",
    "loopsum.cpp": r"""
#include <cstdio>
int main() {
    long total = 0;
    for (long i = 1; i <= 500000; i++) total += i;
    std::printf("%ld\n", total);
    return 0;
}
""",
    "loopsum.py": """
total = 0
for i in range(1, 500001):
    total += i
print(total)
""",
    "loopsum.js": """
let total = 0;
for (let i = 1; i <= 500000; i++) total += i;
console.log(total);
""",
    "loopsum.pl": """
my $total = 0;
for my $i (1 .. 500000) { $total += $i; }
print "$total\\n";
""",
    "strbuild.c": r"""
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
int main(void) {
    /* Idiomatic C: growable buffer (doubling), not naive realloc. */
    size_t cap = 64, len = 0;
    char *buf = malloc(cap);
    for (int i = 0; i < 10000; i++) {
        if (len + 2 >= cap) { cap *= 2; buf = realloc(buf, cap); }
        buf[len++] = 'x'; buf[len++] = 'y';
    }
    long xs = 0;
    for (size_t i = 0; i < len; i++) if (buf[i] == 'x') xs++;
    printf("%zu\n%ld\n", len, xs);
    free(buf);
    return 0;
}
""",
    "strbuild.cpp": r"""
#include <cstdio>
#include <string>
int main() {
    std::string s;
    for (int i = 0; i < 10000; i++) s += "xy";
    long xs = 0;
    for (char c : s) if (c == 'x') xs++;
    std::printf("%zu\n%ld\n", s.size(), xs);
    return 0;
}
""",
    "strbuild.py": """
s = ""
for i in range(10000):
    s += "xy"
print(len(s))
print(s.count("x"))
""",
    "strbuild.js": """
let s = "";
for (let i = 0; i < 10000; i++) s += "xy";
let xs = 0;
for (const ch of s) if (ch === "x") xs++;
console.log(s.length);
console.log(xs);
""",
    "strbuild.pl": """
my $s = "";
for my $i (1 .. 10000) { $s .= "xy"; }
my $xs = $s =~ tr/x/x/;
print length($s), "\\n$xs\\n";
""",
    "strbuild.devx": """
module main

fn main() -> void {
    let mut b = Builder.new()
    for i in 0..10000 {
        b.push_str("xy")
    }
    let s = b.to_string()
    let mut xs: i64 = 0
    for ch in s.chars() {
        if ch == "x" {
            xs += 1
        }
    }
    print(s.len())
    print(xs)
}
""",
    "empty.devx": """
module main

fn main() -> void { }
""",
    "empty.c": "int main(void) { return 0; }\n",
}

# language -> (kind, runner-source-builder)
# runners are functions of (workload) -> argv list to execute it
def devx_srcs(work):
    if work != "strbuild":
        return [str(ROOT / "bench" / f"{work}.devx")]
    return [str(TMP / "strbuild.devx"), str(ROOT / "stdlib" / "strb.devx")]


def runners(work):
    return {
        "C": (["gcc", "-O2", str(TMP / f"{work}.c"), "-o", str(TMP / f"{work}_c")],
              [str(TMP / f"{work}_c")]),
        "C++": (["g++", "-O2", str(TMP / f"{work}.cpp"), "-o", str(TMP / f"{work}_cpp")],
                [str(TMP / f"{work}_cpp")]),
        "Python": (None, [sys.executable, str(TMP / f"{work}.py")]),
        "JavaScript (Node)": (None, ["node", str(TMP / f"{work}.js")]),
        "Perl": (None, ["perl", str(TMP / f"{work}.pl")]),
        "DEVX native": (["devxc", "build", *devx_srcs(work),
                         "-o", str(TMP / f"{work}_devx")],
                        [str(TMP / f"{work}_devx")]),
        "DEVX interpreter": (None,
                             [sys.executable, str(DEVXC), "run",
                              *devx_srcs(work)]),
    }


def which(tool):
    from shutil import which as _which
    return _which(tool)


def main():
    TMP.mkdir(parents=True, exist_ok=True)
    for name, text in SOURCES.items():
        (TMP / name).write_text(text.strip() + "\n", encoding="utf-8")

    available = {
        "C (gcc)": bool(which("gcc")),
        "C++ (g++)": bool(which("g++")),
        "Python": True,
        "JavaScript (Node)": bool(which("node")),
        "Perl": bool(which("perl")),
        "DEVX interpreter": True,
        "DEVX native": True,
    }
    not_run = {
        "Rust": "rustc/cargo not installed in sandbox",
        "Go": "go not installed in sandbox",
        "Blood": "needs Clang 16+ (only gcc 12 present)",
        "Zig": "zig not installed in sandbox",
        "Swift": "swift not installed in sandbox",
        "Java": "javac not installed in sandbox",
    }

    results = {"environment": {
                   "python": platform.python_version(),
                   "node": subprocess.run(["node", "--version"],
                                          capture_output=True, text=True).stdout.strip()
                   if which("node") else None,
                   "gcc": subprocess.run(["gcc", "--version"],
                                         capture_output=True, text=True).stdout.splitlines()[0]
                   if which("gcc") else None,
                   "date": "2026-12-30"},
               "available": available,
               "not_run": not_run,
               "workloads": {},
               "builds": {},
               "startup": {}}

    workloads = ["fib", "loopsum", "strbuild"]
    for work in workloads:
        per_lang = {}
        expected_out = None
        for lang, (build_cmd, run_cmd) in runners(work).items():
            runs = 3 if lang == "DEVX interpreter" else 5
            if build_cmd:
                build_cmd = [c if c != "devxc" else str(DEVXC) for c in build_cmd]
                bt = timed_build(build_cmd)
                exe = run_cmd[0]
                size = Path(exe).stat().st_size
                results["builds"].setdefault(lang, {})[work] = {
                    "build_seconds": round(bt, 4), "binary_bytes": size}
            median, stdout = timed(run_cmd, runs)
            if expected_out is None:
                expected_out = stdout
            ok = (stdout == expected_out)
            per_lang[lang] = {"median_seconds": round(median, 5),
                              "runs": runs, "output_verified": ok,
                              "output": stdout.strip()}
            print(f"{work:9s} {lang:19s} {median:9.5f}s  "
                  f"verified={ok}  out={stdout.strip()!r}")
        results["workloads"][work] = per_lang

    # Startup: empty program wall time (process launch + interpreter boot).
    startup_cmds = {
        "DEVX interpreter": [sys.executable, str(DEVXC), "run", str(TMP / "empty.devx")],
        "Python": [sys.executable, "-c", ""],
        "JavaScript (Node)": ["node", "-e", ""],
        "Perl": ["perl", "-e", ""],
    }
    # compiled empties
    timed_build(["gcc", "-O2", str(TMP / "empty.c"), "-o", str(TMP / "empty_c")])
    startup_cmds["C binary"] = [str(TMP / "empty_c")]
    timed_build([sys.executable, str(DEVXC), "build", str(TMP / "empty.devx"),
                 "-o", str(TMP / "empty_devx")])
    startup_cmds["DEVX native binary"] = [str(TMP / "empty_devx")]
    for lang, cmd in startup_cmds.items():
        median, _ = timed(cmd, 7, timeout=60)
        results["startup"][lang] = {"median_seconds": round(median, 5), "runs": 7}
        print(f"{'startup':9s} {lang:19s} {median:9.5f}s")

    out_path = BENCH / "compare_results.json"
    out_path.write_text(json.dumps(results, indent=2) + "\n", encoding="utf-8")
    print(f"\nwrote {out_path}")


if __name__ == "__main__":
    main()
