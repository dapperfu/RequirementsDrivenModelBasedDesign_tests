"""Every pin in pins.csv, tested for its function on the qemu-sil harness.

One test per pin, dispatched on its kind (PWM, CAP, COMPARE, TRACE, GPIO,
ADC, UART, CAN, GND), plus one per loopback pair the design defines.
Adding a row to build/pins.csv adds a test.
"""
from __future__ import annotations

import pytest

from sil import catalog, timing

PINS = catalog.pins()


def gpio_bit(fn: str) -> int:
    return int(fn[-1])


def check_pin(pin, m, sig, names, ev):
    ctl = m.ctl
    k, fn = pin.kind, pin.function
    cap = lambda secs, pins=(fn,): ctl.capture(ev.dir / f"{fn}.csv", pins=list(pins), duration=f"{secs}s")
    if k == "GND":
        assert float(ctl.get(fn)) == 0.0
    elif k == "PWM":
        hz = float(pin.default.split()[0])
        period, duty = cap(20 / hz).period_duty(fn)
        assert 1 / period == pytest.approx(hz, rel=1e-3)
        ev.metric("measured", {"hz": 1 / period, "duty": duty})
    elif k == "COMPARE":
        hz = float(pin.default.split()[0])
        r = cap(10 / hz).rising(fn)
        assert len(r) >= 2 and (r[-1] - r[0]) / (len(r) - 1) == pytest.approx(1 / hz, rel=1e-3)
    elif k == "TRACE":
        sig.write(names["rtos"]["trace_mode"], 1)
        assert len(cap(0.3).edges.get(fn, [])) > 2, "trace pin never toggles"
    elif k == "GPIO" and pin.direction == "out":
        bit = gpio_bit(fn)
        for mask in (1 << bit, 0):
            sig.write(names["gpio"]["out_mask"], mask)
            cap(0.02)
            assert int(float(ctl.get(fn))) == (1 if mask else 0)
    elif k == "GPIO" and pin.direction == "in":
        bit = gpio_bit(fn)
        for level in (1, 0):
            ctl.set(fn, level)
            cap(0.02)
            assert (int(sig.read(names["gpio"]["in_mask"])) >> bit) & 1 == level
        ctl.release(fn)
    elif k == "ADC":
        a = names["adc"]
        ch = a["pins"].index(fn)
        for code in (0, 2048, 4095):
            ctl.analog(fn, code / 4095 * a["vref"])
            cap(0.02)
            assert int(sig.read(a["raw"][ch])) == pytest.approx(code, abs=1)
    elif k == "CAP":
        ch = int(fn[-1])
        ctl.release(fn)
        ctl.pwm(fn, 1000, 50, "0.05s")
        assert sig.read(names["capture"]["freq"][ch]) == pytest.approx(1000, rel=1e-2)
    elif k == "UART" and pin.direction == "out":
        pytest.skip("UART_TX is exercised by the UART_TX->UART_RX loopback test")
    elif k == "UART":
        n0 = int(sig.read(names["uart"]["rx_count"]))
        bit = 1 / 115200
        bits = [0] + [(0x55 >> i) & 1 for i in range(8)] + [1]
        ctl.drive([(i * bit, fn, v) for i, v in enumerate(bits)], tail="1ms")
        cap(0.01)
        assert int(sig.read(names["uart"]["rx_count"])) == n0 + 1
    elif k == "CAN" and pin.direction == "out":
        assert len(cap(0.25).edges.get(fn, [])) > 10, f"{fn} silent (no heartbeat bits)"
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
    inventory = machine.ctl.pins()
    name = pin.function if pin.function in inventory else pin.pad
    assert name in inventory, f"{pin.function}/{pin.pad} not in the QEMU pin inventory"
    check_pin(pin, machine, sig, names, evidence)


@pytest.mark.parametrize("out,inp", catalog.LOOPBACKS, ids=[f"{o}->{i}" for o, i in catalog.LOOPBACKS])
def test_pin_loopback(out, inp, machine, evidence):
    """Wire OUT to IN inside the harness and check the edges arrive."""
    ctl = machine.ctl
    src = ctl.capture(evidence.dir / "out.csv", pins=[out], duration="0.05s")
    if len(src.edges.get(out, [])) < 3:
        pytest.skip(f"{out} has no activity to loop back (needs stimulus from the firmware)")
    ctl.replay_capture(src, out, inp)
    cap = ctl.capture(evidence.dir / "loop.csv", pins=[out, inp], duration="0.05s")
    fig = timing.digital({out: cap.edges.get(out, []), inp: cap.edges.get(inp, [])}, f"{out} -> {inp}")
    evidence.figure(fig, "loop", f"Loopback {out} -> {inp}")
    timing.close(fig)
    # IN reproduces OUT's waveform: same period and duty
    po, do = src.period_duty(out)
    pi, di = cap.period_duty(inp)
    assert pi == pytest.approx(po, rel=1e-3) and di == pytest.approx(do, abs=0.01)
