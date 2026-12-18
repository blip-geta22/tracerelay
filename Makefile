.PHONY: setup test demo bench clean

setup:
	python3 -m tracerelay.collector fixtures/golden
	cmake -S . -B build
	cmake --build build

test:
	python3 -m pytest
	cmake -S . -B build
	cmake --build build
	ctest --test-dir build --output-on-failure

demo:
	python3 -m tracerelay.contracts fixtures/golden
	cmake -S . -B build
	cmake --build build
	./build/tracerelay-replay --input fixtures/golden/events.csv \
		--end-ms 1000 --config fixtures/golden/rules.conf --impl reference

bench:
	@echo "Not measured yet: benchmark harness lands Day 8."

clean:
	rm -rf build
