# RequirementsDrivenModelBasedDesign_tests

SIL verification suite for the DEVKIT-MPC5744P design in `docs/design/` and
the requirements in `reqs/` (submodule).

## Run

```bash
uv sync
make test          # everything, then build/report/index.html
```

Other targets: `make fast`, `pins`, `xcp`, `gui`, `benchmark`, `requirements`, `report`.

## Inputs

All build artifacts are read from `build/`: `*.elf`, `*.a2l`, `*.dbc`, `*.map`,
`pins.csv` and the generated sources. A test whose artifact or tool is missing
skips and names it. Paths and IDs live in `tests/sil/config.py`. Any of them can
be overridden with `SIL_*` environment variables (`SIL_ELF`, `SIL_QEMU_SIL`,
`SIL_MAP_HASH`, `SIL_BENCH_SECONDS`, …). A2L names used by each SIL case are in
`tests/data/signals.toml`.

## What runs

| File | Covers |
|---|---|
| `tests/test_sil_*.py` | SIL-01..34 from `docs/design/test_cases.csv` |
| `tests/test_pins.py` | every row of `pins.csv`, plus the design loopback pairs, on qemu-sil |
| `tests/test_sil_xcp.py`, `test_xcp_selfcheck.py` | XCP on xcp_tools (pyo3), pyxcp and xcp-client |
| `tests/test_requirements.py` | one test per requirement UID, verdict from its traced SIL cases |
| `tests/test_benchmark.py` | algorithm tasks, 60 s virtual, all out vs wall clock |
| `tests/test_gui_evidence.py` | Xvfb screenshots (two tools side by side) and 10 s videos |

Each QEMU is a function-scoped fixture; the only shared resource is the
vcan0–9 pool (file locks), so `-n 10` runs ten machines at once.

## Outputs

- `build/report/index.html`: summary, SIL/requirement/pin tables, tool
  comparison tables, screenshots, videos, timing plots, CAN snippets before and
  after each test
- `build/report/pytest.html`: pytest-html
- `build/report/evidence/<test>/`: raw captures, CAN logs, plots

Changes the SIL tools need for full coverage: `docs/sil-tool-change-requests.md`.
