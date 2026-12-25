"""SIL-04..13: pins, PWM, GPIO, ADC, capture, compare, CAN1, UART.

Procedures and acceptance come from docs/design/test_cases.csv. Stimulus
goes in through the qemu-sil pin bridge; outputs are checked both from the
pin capture (independent oracle) and over XCP.
"""
from __future__ import annotations

import collections
import time

import can
import pytest

from sil import catalog, timing
from sil.config import CFG

TICK_S = 1 / 80e6 * 2  # one virtual timer tick, eTimer/FlexPWM at 40 MHz


def advance(m, ev, name, seconds, pins):
    cap = m.ctl.capture(ev.dir / f"{name}.csv", pins=pins, duration=f"{seconds}s")
    return cap


# ------------------------------------------------------------------ SIL-04
@pytest.mark.sil("SIL-04")
def test_sil04_pin_allocation(evidence):
    pins = catalog.pins()
    evidence.table("pins.csv", ["function", "connector", "pad", "mux", "direction"],
                   [[p.function, p.connector, p.pad, p.mux, p.direction] for p in pins])
    exclusive = [p for p in pins if p.direction != "reference"]
    pads = collections.Counter(p.pad for p in exclusive)
    conns = collections.Counter(p.connector for p in exclusive)
    assert not [k for k, n in pads.items() if n > 1], "duplicate pads"
    assert not [k for k, n in conns.items() if n > 1], "duplicate connector pins"
    assert all(p.connector.startswith("J") for p in pins), "logical channel without J pin"
    assert {p.direction for p in pins} <= {"in", "out", "reference"}
    for p in pins:
        if p.kind == "PWM":
            assert p.mux.startswith("FlexPWM") and p.direction == "out", p
        if p.kind == "CAP":
            assert p.mux.startswith("eTimer") and p.direction == "in", p
        if p.kind == "ADC":
            assert p.mux.startswith("ADC") and p.direction == "in", p


# ------------------------------------------------------------------ SIL-05
@pytest.mark.sil("SIL-05")
@pytest.mark.parametrize("ch", range(4))
def test_sil05_pwm_defaults_and_independence(ch, machine, sig, names, evidence):
    n = names["pwm"]
    others = [p for i, p in enumerate(n["pins"]) if i != ch]
    cap = advance(machine, evidence, "defaults", 0.05, n["pins"])
    for i, pin in enumerate(n["pins"]):
        period, _ = cap.period_duty(pin)
        assert abs(1 / period - n["default_hz"][i]) <= n["default_hz"][i] * 1e-3, pin
    rows = []
    for hz in (1, 1000, 20000):
        for pm in (0, 1, 500, 999, 1000):
            sig.write(n["freq"][ch], hz)
            sig.write(n["duty"][ch], pm)
            win = max(3 / hz, 0.01)
            cap = advance(machine, evidence, f"pwm{ch}_{hz}_{pm}", win, n["pins"])
            pin = n["pins"][ch]
            if pm in (0, 1000):
                levels = {v for _, v in cap.edges.get(pin, [])}
                assert len(levels) <= 1, f"{pin} toggles at {pm}‰"
                rows.append([hz, pm, "const", "const"])
                continue
            period, duty = cap.period_duty(pin)
            assert abs(period - 1 / hz) <= TICK_S, (hz, pm, period)
            assert abs(duty * period - pm / 1000 / hz) <= TICK_S, (hz, pm, duty)
            for o in others:  # independence
                op, _ = cap.period_duty(o)
                oi = n["pins"].index(o)
                assert abs(1 / op - n["default_hz"][oi]) <= n["default_hz"][oi] * 1e-3, o
            rows.append([hz, pm, f"{1/period:.3f}", f"{duty*1000:.2f}"])
    evidence.table(f"PWM{ch} sweep", ["set Hz", "set ‰", "meas Hz", "meas ‰"], rows)
    fig = timing.digital({p: cap.edges.get(p, []) for p in n["pins"]}, f"PWM{ch} last sweep point")
    evidence.figure(fig, f"pwm{ch}", "PWM channels, last sweep point")
    timing.close(fig)


# ------------------------------------------------------------------ SIL-06
@pytest.mark.sil("SIL-06")
@pytest.mark.parametrize("field,value", [("freq", 0), ("freq", 20001), ("duty", 1001)])
def test_sil06_pwm_invalid_calibration(field, value, machine, sig, names, evidence):
    n = names["pwm"]
    name = n[field][0]
    before = sig.read(name)
    cap0 = advance(machine, evidence, "before", 0.02, ["PWM0"])
    sig.write(name, value)
    cap1 = advance(machine, evidence, "after", 0.02, ["PWM0"])
    assert sig.read(name) == before, f"{name}={value} was accepted"
    assert cap1.period_duty("PWM0")[0] == pytest.approx(cap0.period_duty("PWM0")[0], abs=TICK_S)
    assert machine.proc.poll() is None, "machine died (divide by zero?)"


@pytest.mark.sil("SIL-06")
def test_sil06_partial_write_rejected(machine, sig, names, master):
    name = names["pwm"]["freq"][0]
    o = sig.obj(name)
    before = sig.read_raw(name)
    if o["length"] < 2:
        pytest.skip("object is a single byte; no partial write possible")
    master.write(o["address"], b"\xff")  # one byte of a multi-byte object
    assert sig.read_raw(name) == before


# ------------------------------------------------------------------ SIL-07
@pytest.mark.sil("SIL-07")
def test_sil07_gpio_loopback(machine, sig, names, evidence):
    n = names["gpio"]
    outs = [f"GPIO_OUT{i}" for i in range(4)]
    ins = [f"GPIO_IN{i}" for i in range(4)]
    rows = []
    for mask in range(16):
        sig.write(n["out_mask"], mask)
        advance(machine, evidence, "settle", 0.02, outs)
        levels = {ins[i]: machine.ctl.get(outs[i]) for i in range(4)}
        with machine.ctl.hold(levels):  # loop outputs back onto inputs
            time.sleep(0.2)
            got = int(sig.read(n["in_mask"]))
        rows.append([f"{mask:04b}", f"{got:04b}"])
        assert got == mask
    evidence.table("GPIO loopback", ["out mask", "gpio_in"], rows)


# ------------------------------------------------------------------ SIL-08
@pytest.mark.sil("SIL-08")
@pytest.mark.parametrize("ch", range(2))
@pytest.mark.parametrize("code", [0, 1, 2047, 2048, 4094, 4095])
def test_sil08_external_adc(ch, code, machine, sig, names, evidence):
    n = names["adc"]
    full = (1 << n["bits"]) - 1
    other = 1 - ch
    levels = {n["pins"][other]: n["vref"] / 2, n["pins"][ch]: code / full * n["vref"]}
    with machine.ctl.hold(levels, kind="analog"):
        time.sleep(0.2)
        assert int(sig.read(n["raw"][ch])) == code
        assert abs(int(sig.read(n["raw"][other])) - 2048) <= 1, "channels not independent"
        if ch == 0:
            assert sig.read(n["pot"]) == pytest.approx(code / full, abs=1e-6)


# ------------------------------------------------------------------ SIL-09
@pytest.mark.sil("SIL-09")
@pytest.mark.parametrize("hz", [100, 1000, 20000])
@pytest.mark.parametrize("pct", [10, 50, 90])
def test_sil09_capture_loopback(hz, pct, machine, sig, names, evidence):
    p, c = names["pwm"], names["capture"]
    for ch in range(2):
        sig.write(p["freq"][ch], hz)
        sig.write(p["duty"][ch], pct * 10)
    out = advance(machine, evidence, "pwm", max(5 / hz, 0.02), ["PWM0", "PWM1"])
    events = []
    for ch in range(2):  # harness loopback PWMn -> CAPn, repeated for 2 s
        e = out.edges.get(f"PWM{ch}", [])
        if len(e) < 3:
            pytest.fail(f"PWM{ch} has no edges at {hz} Hz")
        span = e[-1][0] - e[0][0]
        reps = int(2.0 / span) + 1
        events += [(t - e[0][0] + r * span, f"CAP{ch}", v) for r in range(reps) for t, v in e[:-1]]
    with machine.ctl.background(events):
        time.sleep(0.5)
        got = [(sig.read(c["freq"][ch]), sig.read(c["duty"][ch])) for ch in range(2)]
    cap = out
    for ch in range(2):
        ref_period, ref_duty = cap.period_duty(f"PWM{ch}")
        assert got[ch][0] == pytest.approx(1 / ref_period, rel=1e-3, abs=1)
        assert got[ch][1] == pytest.approx(ref_duty * 1000, abs=1)


# ------------------------------------------------------------------ SIL-10
@pytest.mark.sil("SIL-10")
@pytest.mark.parametrize("level", [0, 1])
def test_sil10_capture_missing_edges(level, machine, sig, names, evidence):
    c = names["capture"]
    with machine.ctl.hold({"CAP0": level}):  # constant input: no edges
        time.sleep(1.0)
        assert int(sig.read(c["valid"][0])) == 0, "stale valid capture after timeout"
    assert machine.proc.poll() is None


# ------------------------------------------------------------------ SIL-11
@pytest.mark.sil("SIL-11")
def test_sil11_compare_outputs(machine, sig, names, evidence):
    n = names["compare"]
    cap = advance(machine, evidence, "defaults", 0.05, n["pins"])
    for i, pin in enumerate(n["pins"]):
        rises = cap.rising(pin)
        assert len(rises) >= 2
        assert (rises[-1] - rises[0]) / (len(rises) - 1) == pytest.approx(1 / n["default_hz"][i], abs=TICK_S)
    for hz in (1, 20000):
        sig.write(n["freq"][0], hz)
        cap = advance(machine, evidence, f"cmp{hz}", max(3 / hz, 0.02), n["pins"])
        r = cap.rising(n["pins"][0])
        assert (r[-1] - r[0]) / (len(r) - 1) == pytest.approx(1 / hz, abs=TICK_S)
        r1 = cap.rising(n["pins"][1])
        assert (r1[-1] - r1[0]) / (len(r1) - 1) == pytest.approx(1 / n["default_hz"][1], abs=TICK_S)
    before = sig.read(n["freq"][0])
    sig.write(n["freq"][0], 0)
    assert sig.read(n["freq"][0]) == before, "invalid compare frequency accepted"


# ------------------------------------------------------------------ SIL-12
@pytest.mark.sil("SIL-12")
def test_sil12_can1_tx_rx(machine, sig, names, can_iface, can_rec, evidence):
    n = names["can1"]
    rx0 = int(sig.read(n["rx_count"]))
    with can.Bus(interface="socketcan", channel=can_iface) as bus:
        # Purpose: Send the frames FlexCAN_1 is configured to receive.
        # Rationale: The AgenticMBD Can1Rx block accepts only 0x301 (mask 0x7FF); other IDs are filtered.
        # Reference: Req: IRS005
        frames = [can.Message(arbitration_id=0x301, data=bytes(range(dlc)), is_extended_id=False)
                  for dlc in (0, 1, 8)]
        # Purpose: Give each frame its own 20 ms receive job.
        # Rationale: Can1Rx reads one mailbox per job, so back-to-back frames overwrite each other.
        for f in frames:
            bus.send(f)
            time.sleep(0.1)
        time.sleep(0.2)
        assert int(sig.read(n["rx_count"])) - rx0 == len(frames)
        # Purpose: Check that one XCP request sends exactly one CAN1 frame.
        # Rationale: The periodic 0x300 count rises every 20 ms; the one-shot 0x302 has its own counter.
        # Assumptions: A frame is sent on each change of tx_request to a nonzero value.
        # Reference: Req: IRS005
        tx0 = int(sig.read(n["tx_oneshot_count"]))
        sig.write(n["tx_request"], (int(sig.read(n["tx_request"])) % 255) + 1)
        time.sleep(0.2)
        assert int(sig.read(n["tx_oneshot_count"])) == tx0 + 1
        for i in range(512):  # saturate the RX queue
            bus.send(can.Message(arbitration_id=0x301, data=i.to_bytes(2, "big"), is_extended_id=False))
        time.sleep(0.5)
    assert int(sig.read(n["overflow"])) > 0, "overflow not reported"
    assert machine.proc.poll() is None


# ------------------------------------------------------------------ SIL-13
@pytest.mark.sil("SIL-13")
def test_sil13_uart(machine, sig, names, evidence, tmp_path):
    n = names["uart"]
    rx0 = int(sig.read(n["rx_count"]))
    out = tmp_path / "uart.csv"
    # 115200 8N1 bit-bang onto UART_RX through the bridge, then the 256-byte ramp
    payload = bytes([0x00, 0x55, 0xAA, 0xFF]) + bytes(range(256))
    bit = 1 / 115200
    drives = []
    t = 0.0
    for byte in payload:
        for v in [0] + [(byte >> i) & 1 for i in range(8)] + [1]:
            drives.append((t, "UART_RX", v))
            t += bit
    machine.ctl.drive(drives, tail="2ms")
    cap = machine.ctl.capture(out, pins=["UART_TX"], duration="0.05s")
    assert int(sig.read(n["rx_count"])) - rx0 == len(payload)
    assert not cap.edges.get("UART_TX") or len(cap.edges["UART_TX"]) <= 1, "RX echoed on TX"
