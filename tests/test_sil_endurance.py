"""SIL-34: 60 s end-to-end endurance with mixed stimulus."""
from __future__ import annotations

import threading
import time

import can
import pytest

from sil import timing
from sil.config import CFG


@pytest.mark.sil("SIL-34")
@pytest.mark.slow
def test_sil34_endurance(machine, sig, names, can_iface, can_rec, evidence):
    stop = threading.Event()

    def traffic():
        with can.Bus(interface="socketcan", channel=can_iface) as bus:
            i = 0
            while not stop.is_set():
                bus.send(can.Message(arbitration_id=0x210, data=i.to_bytes(4, "big"), is_extended_id=False))
                i += 1
                time.sleep(0.01)

    thr = threading.Thread(target=traffic, daemon=True)
    thr.start()
    machine.ctl.run("generate", "ramp", "--from", "0V", "--to", "3.3V", "--duration", "10s",
                    machine.ctl.name("ADC_EXT0"), timeout=900)
    cap = machine.ctl.capture(evidence.dir / "60s.csv",
                              pins=["PWM0", "CAP0", "TRACE_ADC", "TRACE_SLOW"], duration="60s")
    stop.set()
    thr.join(2)
    assert machine.proc.poll() is None, "machine died"
    seq = [m.data[0] for m in can_rec.ids(CFG.heartbeat_id)]
    assert len(seq) >= 590
    assert all((b - a) % 256 == 1 for a, b in zip(seq, seq[1:])), "heartbeat gap"
    assert int(sig.read(names["safety"]["reset_cause"])) == 0, "unexpected reset"
    fig = timing.digital({p: [e for e in cap.edges.get(p, []) if 30 <= e[0] < 30.05] for p in cap.edges},
                         "SIL-34 window at t = 30 s")
    evidence.figure(fig, "t30", "Signals 50 ms around t = 30 s")
    timing.close(fig)
