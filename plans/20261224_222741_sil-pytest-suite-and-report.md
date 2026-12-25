# SIL pytest suite and evidence report

Pytest suite for the SIL cases in `docs/design/test_cases.csv` and every
requirement UID in `reqs/**/*.sdoc`, plus an evidence report.

## Decisions (from planning questions)

1. Firmware: write the tests only. All artifacts (ELF, A2L, DBC, pins.csv) come from `build/`. A test whose artifact is missing skips and names the file.
2. Tools: install pyxcp. periscope is `/projects/lldb-gui-rs/target/release/periscope`. qemu-sil is `/opt/e200_toolchain/bin/qemu-eabivle-sil`. A tool that is missing or fails to build skips and is recorded in the report.
3. CAN: each test gets its own vcanN (vcan0-9). Frames are captured before and after the test.
4. Screenshots: Xvfb, with two tools side by side where possible. 10 s videos of key transitions and of stepping through code in the debugger.
5. Report: one static HTML page in `build/report/`, next to pytest-html.
6. Pins: probe every pin through qemu-sil, plus loopback pairs where the design defines them.
7. Benchmarks: only the algorithm cases (IIR/PID, FFT, matrix solver). Each runs 60 s virtual time twice: once all out (`max`) and once at wall-clock speed (`speed=1`).
8. Tool build failures: skip the test and record the failure.
9. Requirements: one test per requirement UID. Its result comes from the SIL cases that trace to it.
10. Python env: a uv project in this repo.
11. XCP: run every check on pyxcp, xcp-client (headless) and xcp_tools (pyo3). The report shows the results as a matrix.

## TODO

- [x] Save this plan to `plans/`
- [x] pyproject.toml (uv) with dependencies
- [x] tests/sil/config.py: central paths, environment overrides
- [x] tests/sil helpers: harness, can, xcp backends, capture, evidence
- [x] tests/conftest.py fixtures
- [x] SIL-01..34 test modules
- [x] Per-pin tests from pins.csv
- [x] Requirement tests from sdoc
- [x] Benchmarks (max vs wall clock)
- [x] Report generator (tools/report.py)
- [x] Makefile entry point and README
