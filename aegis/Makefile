.PHONY: test demo install check clean

test:
	python3 -m unittest discover -s tests -v

demo:
	./aegis run examples/hello.aegis
	./aegis run examples/safe_bank.aegis
	./aegis run examples/neural_linreg.aegis
	./aegis run examples/softmax_classifier.aegis

install:
	./install.sh

check:
	@for f in examples/*.aegis; do ./aegis check $$f || exit 1; done

clean:
	rm -rf src/__pycache__ tests/__pycache__
