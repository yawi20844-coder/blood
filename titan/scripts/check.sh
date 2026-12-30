#!/bin/sh
# Full TITAN check: unit suite + example smoke (interp and native).
set -e
cd "$(dirname "$0")/.."
python3 -m unittest discover -s tests -t tests
./titan run examples/hello.titan >/dev/null
./titan run examples/fib.titan >/dev/null
./titan run examples/match.titan >/dev/null
./titan run examples/project/src/main.titan >/dev/null
echo "check OK"
