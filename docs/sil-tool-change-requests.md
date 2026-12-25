# Changes needed in the -sil tools for the planned test suite

Scope: `qemu-eabivle-sil` (pin bridge CLI), `qemu-system-e200` (machine),
`devkit-mpc5744p-sil` (GUI), `periscope` (debugger GUI).

Source: the work in `tests/sil/harness.py` (plan
`plans/20261224_222741_sil-pytest-suite-and-report.md`). I ran the harness on
`qemu-system-e200` with the DEVKIT example ELFs `Hello_World_FreeRTOS` and
`FreeRTOS_XCP_MPC5744P`.
Each item is marked **[seen]** when I hit it on the real tool, or
**[inferred]** when it comes from `--help` text or from what a planned test
needs.

## Priority 1: blocks tests today

### 1. Levels do not persist after a command exits **[seen]**
Every CLI call opens a bridge session with `on_disconnect release`. A level
driven by `pin set`, `analog set` or `replay` (even with `release_at_end:
false`) is let go as soon as that command exits. `pin set` has no `--hold`.
Only `generate` and `fault` have one.

*Effect:* tests cannot set an input and then read the firmware's response
over XCP. The harness works around this by running a background `replay` with
a long `--tail` (`SilCtl.hold`) and killing it afterwards.

*Change:* add `--hold` to `pin set`, `pin set-many`, `analog set` and `replay`.
Add `pin release --all` so the hold can be ended explicitly.

### 2. One bridge session at a time **[seen]**
While a `replay` or hold session is connected, `pin get` from a second
process fails with `backend: timed out waiting for the harness`.

*Effect:* the suite cannot hold a stimulus and inspect pins at the same
time (GPIO loopback SIL-07, capture SIL-09/10, every input pin test).

*Change:* serve several sessions at once, at least one driving and
any number observing, with per-session ownership of pins. Or add a
long-lived `qemu-eabivle-sil serve` that keeps one bridge session and accepts
JSON-RPC requests (drive / get / capture / release) from many clients.

### 3. No arbitrary timed drives in `generate` **[seen]**
The `generate` help says "timed DRIVEs", but the only subcommands are `pwm`,
`pulse`, `sine`, `ramp` and `noise`. A bit-banged UART byte, a switch bounce
pattern or a CAN bit stream needs a list of `(time, pin, level)` events.

*Effect:* the harness generates a CSV trace and a YAML map per call and goes
through `replay` (`SilCtl._trace`).

*Change:* add `generate drive T:PIN=V ...`, and read the same format from
stdin for long lists.

### 4. Board-to-board wiring (jumpers) between pads **[inferred]**
SIL-07 (GPIO_OUT→GPIO_IN), SIL-09 (PWM→CAP) and SIL-13 (UART_TX→RX) are
loopbacks: the firmware's own output must reach its own input *continuously*.
The harness records OUT and replays it onto IN afterwards. That is correct for
open-loop checks, but cannot catch closed-loop behavior.

*Change:* `wire add <padA> <padB> [--delay T]` / `wire list` / `wire rm`,
either in the netlist or as a bridge feature, so a jumper exists in virtual
time.

### 5. `generate` without `--lockstep` fails with `late` **[seen]**
`generate pwm` on a free-running machine failed with `late (request 2): t … is
before now`.

*Change:* default to scheduling relative to the bridge's current virtual time
on arrival, or make `--lockstep` the default.

## Priority 2: makes results simpler and faster

### 6. Recordings keyed by pad, not by the requested id **[seen]**
`--pins net:PB_SW1` records a column named `PF12`. The harness looks up the
pad for each requested id with `pin get` and maps it back.

*Change:* write the id the caller gave, or add an `id` column next to `pin`.

### 7. J-connector aliases **[seen]**
The inventory has `pad:` and `net:` ids only. `docs/design` and pins.csv
name pins by header (J1-05). Add `J<n>-<m>` aliases from the board's connector
table.

### 8. Machine-readable output everywhere **[seen]**
`pin get` prints JSON. `info`, `pin list` and `measure pin` print text.
Add `--json` to every command so tests do not scrape text. The planned
cross-check of `measure pin` against the harness's own period/duty math
depends on this.

### 9. A documented capture schema **[seen]**
Digital pads are recorded as `signal_type=analog` in µV. Contention shows up
as `value=conflict` in a numeric column. Please:
- document the CSV/JSONL schema,
- record digital pads as `digital` with `0/1` (keep µV as an option),
- report contention in its own column or event type.

### 10. Advance and read virtual time **[inferred]**
There is no command to read the current virtual time or to run N seconds
and return. The harness uses `capture --duration` as "advance".

*Change:* `time` (print `simulation_time_ns`) and `run --for 10s
[--lockstep]`.

### 11. A library binding instead of a process per call **[inferred]**
Each operation is one process launch plus a HELLO handshake. The per-pin
suite makes hundreds of calls, and the SIL-05 sweep alone makes 60+ captures.
A Python (pyo3) or C library exposing the same protocol would cut the
overhead and allow one session per test. That would also cover item 2.

### 12. Built-in UART helper **[inferred]**
`i2c` and `spi` exist. Add `uart send/recv --tx PAD --rx PAD --baud B`
(and `--loopback`) for SIL-13 and the UART_RX pin test.

### 13. Speed control on the CLI **[inferred]**
"All out" vs wall clock is `-icount shift=4,sleep=off|on` on
`qemu-system-e200`, and `max`/`speed` in the devkit-sil TOML. Expose speed
over QMP or the bridge (`speed max|1.0|2.0`) so one machine can be
benchmarked both ways without a restart. Also report wall time vs virtual
time at the end of a run.

### 14. Fault types listed **[inferred]**
`fault inject --type` does not list its accepted types. Add `fault types`,
or list them in `--help`. SIL-10 (stuck input) and SIL-31 (stall) need them.

## Priority 3: GUI evidence (screenshots and videos)

### 15. devkit-mpc5744p-sil attaching to a running machine **[inferred]**
The GUI always starts its own QEMU. For side-by-side evidence it should
attach to the machine the test fixture started: `[sim] attach = "<sil.sock>"`
plus a QMP path. Also give it a stable window title (for example
`devkit-sil: <elf>`) so `xdotool` can tile it.

### 16. periscope attaching from the command line **[inferred]**
`periscope` connects to a running gdb stub only through *Session >
Connect…*. Add `--connect host:port` so the step-through video can attach to
the test's QEMU (`-gdb tcp::<port> -S`) without a click. `--screenshots`
should work in that mode too.

### 17. xcp-client headless reads **[seen]**
Headless `xcp-client` can connect, write by name and record DAQ to MF4. It
cannot GET_STATUS or read by address, so those checks show as `n/a` for
xcp-client in the comparison table. A headless `[[read]]` table and a status
line in the log would fill that column.

## Notes not about the tools

- `sil-strict=on` needs `--map-hash` on every client call. The harness turns
  strict mode on only when `SIL_MAP_HASH` is set.
- With `FreeRTOS_XCP_MPC5744P.elf`, XCP connected during a hold, but
  `counter` and `adc_raw` stayed 0 even when the machine ran free. That looks
  like the demo firmware, not the bridge. I did not investigate further.
