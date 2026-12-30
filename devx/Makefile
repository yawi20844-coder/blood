.PHONY: test demo install check bench clean

test:
	python3 -m unittest discover -s tests -t tests -v

demo:
	./devxc run examples/hello.devx
	./devxc run examples/bank.devx
	./devxc build examples/generics.devx -o /tmp/devx_generics_demo && /tmp/devx_generics_demo

install:
	./install.sh

check:
	@for f in examples/*.devx; do case $$f in *ecosystem.devx|*closures.devx) continue ;; esac; ./devxc check $$f || exit 1; done
	./devxc check examples/project/src/main.devx examples/project/src/util.devx stdlib/mathx.devx
	./devxc check examples/ecosystem.devx stdlib/collections.devx stdlib/strx.devx stdlib/sortx.devx stdlib/stats.devx stdlib/mathx.devx stdlib/fnx.devx stdlib/strb.devx
	./devxc check examples/closures.devx stdlib/fnx.devx

bench:
	python3 bench/bench.py

clean:
	rm -rf src/__pycache__ tests/__pycache__ bench/.tmp
