"""Every pin in pins.csv, tested for its function on the qemu-sil harness.

One test per pin, dispatched on its kind (PWM, CAP, COMPARE, TRACE, GPIO,
ADC, UART, CAN, GND), plus one per loopback pair the design defines.
Adding a row to build/pins.csv adds a test.
"""
from __future__ import annotations

import time

import pytest

from sil import catalog, timing

PINS = catalog.pins()


def gpio_bit(fn: str) -> int:
    return int(fn[-1])


def settle(ctl, ev, fn, secs=0.02):
    return ctl.capture(ev.dir / f"{fn}.csv", pins=[fn], duration=f"{secs}s")


def check_pin(pin, m, sig, names, ev):
    ctl = m.ctl
    k, fn = pin.kind, pin.function
    if k == "PWM":
        hz = float(pin.default.split()[0])
        period, duty = settle(ctl, ev, fn, 20 / hz).period_duty(fn)
        assert 1 / period == pytest.approx(hz, rel=1e-3)
        ev.metric("measured", {"hz": 1 / period, "duty": duty})
    elif k == "COMPARE":
        hz = float(pin.default.split()[0])
        r = settle(ctl, ev, fn, 10 / hz).rising(fn)
        assert len(r) >= 2 and (r[-1] - r[0]) / (len(r) - 1) == pytest.approx(1 / hz, rel=1e-3)
    elif k == "TRACE":
        sig.write(names["rtos"]["trace_mode"], 1)
        assert len(settle(ctl, ev, fn, 0.3).edges.get(fn, [])) > 2, "trace pin never toggles"
    elif k == "GPIO" and pin.direction == "out":
        for mask in (1 << int(fn[-1]), 0):
            sig.write(names["gpio"]["out_mask"], mask)
            e = settle(ctl, ev, fn).edges.get(fn) or [(0, ctl.get(fn))]
            assert e[-1][1] == (1 if mask else 0)
    elif k == "GPIO":
        bit = int(fn[-1])
        for level in (1, 0):
            with ctl.hold({fn: level}):
                time.sleep(0.2)
                assert (int(sig.read(names["gpio"]["in_mask"])) >> bit) & 1 == level
    elif k == "ADC":
        a = names["adc"]
        ch = a["pins"].index(fn)
        for code in (0, 2048, 4095):
            with ctl.hold({fn: code / 4095 * a["vref"]}, kind="analog"):
                time.sleep(0.2)
                assert int(sig.read(a["raw"][ch])) == pytest.approx(code, abs=1)
    elif k == "CAP":
        ch = int(fn[-1])
        with ctl.background(ctl.square(fn, 1000, 2.0)):  # 1 kHz 50 %
            time.sleep(0.5)
            assert sig.read(names["capture"]["freq"][ch]) == pytest.approx(1000, rel=1e-2)
    elif k == "UART" and pin.direction == "out":
        pytest.skip("UART_TX is exercised by the UART_TX->UART_RX loopback test")
    elif k == "UART":
        n0 = int(sig.read(names["uart"]["rx_count"]))
        bit = 1 / 115200
        bits = [0] + [(0x55 >> i) & 1 for i in range(8)] + [1]
        ctl.drive([(i * bit, fn, v) for i, v in enumerate(bits)], tail="1ms")
        assert int(sig.read(names["uart"]["rx_count"])) == n0 + 1
    elif k == "CAN" and pin.direction == "out":
        assert len(settle(ctl, ev, fn, 0.25).edges.get(fn, [])) > 10, f"{fn} silent (no heartbeat bits)"
    elif k == "CAN":
        bitstream = "".join(c for c in ctl.run("can", "encode", "123#00") if c in "01")
        ctl.drive([(i / 500_000, fn, int(b)) for i, b in enumerate(bitstream)], tail="1ms")
        assert m.proc.poll() is None, "controller crashed on a received frame"
    else:
        pytest.fail(f"no check for pin kind {k} ({fn})")


@pytest.mark.parametrize("pin", PINS, ids=[p.function for p in PINS])
def test_pin_function(pin, machine, sig, names, evidence, request):
    request.node.add_marker(pytest.mark.pin(pin.function))
    evidence.record["markers"]["pin"] = [pin.function]
    evidence.table("pin", ["function", "connector", "pad", "mux", "direction", "default"],
                   [[pin.function, pin.connector, pin.pad, pin.mux, pin.direction, pin.default]])
    if pin.kind == "GND":
        pytest.skip("reference pin: nothing to drive or measure in SIL")
    assert machine.ctl.name(pin.function) in machine.ctl.pins(), \
        f"{pin.function} ({pin.pad}) not in the QEMU pin inventory"
    check_pin(pin, machine, sig, names, evidence)


@pytest.mark.parametrize("out,inp", catalog.LOOPBACKS, ids=[f"{o}->{i}" for o, i in catalog.LOOPBACKS])
def test_pin_loopback(out, inp, machine, evidence):
    """Wire OUT to IN inside the harness and check the edges arrive."""
    ctl = machine.ctl
    src = ctl.capture(evidence.dir / "out.csv", pins=[out], duration="0.05s")
    if len(src.edges.get(out, [])) < 3:
        pytest.skip(f"{out} has no activity to loop back (needs stimulus from the firmware)")
    cap = ctl.replay_capture(src, out, inp, [inp], evidence.dir / "loop.csv")
    fig = timing.digital({out: src.edges.get(out, []), inp: cap.edges.get(inp, [])}, f"{out} -> {inp}")
    evidence.figure(fig, "loop", f"Loopback {out} -> {inp}")
    timing.close(fig)
    # IN reproduces OUT's waveform: same period and duty
    po, do = src.period_duty(out)
    pi, di = cap.period_duty(inp)
    assert pi == pytest.approx(po, rel=1e-3) and di == pytest.approx(do, abs=0.01)
