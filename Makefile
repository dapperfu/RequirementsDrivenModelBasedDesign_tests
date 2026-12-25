# SIL verification suite. Artifacts are read from build/ (ELF, A2L, DBC,
# pins.csv); see tests/sil/config.py for the SIL_* overrides.
PY      ?= .venv/bin/python
REPORT  ?= build/report
PYTEST  = $(PY) -m pytest -p no:cacheprovider
HTML    = --html=$(REPORT)/pytest.html --self-contained-html

.PHONY: all venv test fast pins xcp gui benchmark requirements report clean
all: test

venv:
	uv sync

test:                ## full suite, parallel, then requirement verdicts and report
	$(PYTEST) -n 10 --no-sil-report -m "not benchmark" --ignore=tests/test_requirements.py $(HTML) tests || true
	$(PYTEST) tests/test_requirements.py tests/test_catalog.py --no-sil-report || true
	$(PY) tools/report.py

fast:                ## skip slow (26 s / 60 s virtual) cases
	$(PYTEST) -n 10 -m "not slow and not benchmark" $(HTML) tests

pins:
	$(PYTEST) -n 10 $(HTML) tests/test_pins.py

xcp:                 ## XCP cases and binding self-check, every binding
	$(PYTEST) -n 10 $(HTML) -m xcp_backend tests

gui:                 ## screenshots and 10 s videos (Xvfb)
	$(PYTEST) $(HTML) -m gui tests

benchmark:           ## 60 s virtual all out vs wall clock (SIL_BENCH_SECONDS)
	$(PYTEST) $(HTML) -m benchmark tests

requirements:        ## requirement verdicts from existing evidence
	$(PYTEST) tests/test_requirements.py

report:
	$(PY) tools/report.py

clean:
	rm -rf $(REPORT)
