.PHONY: test check bench clean

test:
	python3 -m unittest discover -s tests -t tests

check:
	sh scripts/check.sh

bench:
	python3 benchmarks/bench.py

clean:
	rm -f fib hello match_demo
