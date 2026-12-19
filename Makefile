.PHONY: setup test demo bench eval clean
PYTHON ?= python3

setup:
	$(PYTHON) -m tracerelay.collector fixtures/golden
	cmake -S . -B build -DCMAKE_BUILD_TYPE=Release
	cmake --build build

test:
	$(PYTHON) -m pytest -q
	cmake -S . -B build -DCMAKE_BUILD_TYPE=Release
	cmake --build build
	ctest --test-dir build --output-on-failure

demo:
	PYTHON=$(PYTHON) bash scripts/demo.sh

bench:
	cmake -S . -B build -DCMAKE_BUILD_TYPE=Release
	cmake --build build
	$(PYTHON) bench/benchmark.py

eval:
	cmake -S . -B build -DCMAKE_BUILD_TYPE=Release
	cmake --build build
	$(PYTHON) -m tracerelay.evaluate

clean:
	rm -rf build build-asan
