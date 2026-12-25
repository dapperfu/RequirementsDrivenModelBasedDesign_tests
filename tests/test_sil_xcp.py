"""SIL-14..19: XCP session, heartbeat, measurement, calibration, DAQ, bandwidth.

Every test marked xcp_backend runs once per binding (xcp_tools, pyxcp,
xcp-client); the report puts the outcomes in a check x tool table.
"""
from __future__ import annotations

import math
import struct
import time

import can
import pytest

from conftest import call_or_na
from sil import timing
from sil.config import CFG
from sil.signals import Signals

pytestmark = pytest.mark.xcp_backend


# ------------------------------------------------------------------ SIL-14
@pytest.mark.sil("SIL-14")
def test_sil14_connect_status_disconnect(xcp, can_rec, evidence):
    evidence.metric("connect", xcp.info)
    status = call_or_na(xcp.status)
    assert isinstance(status, int)
    xcp.disconnect()
    responses = can_rec.ids(CFG.xcp_res_id)
    assert responses, f"no responses on {CFG.xcp_res_id:#x}"
    assert all(m.dlc == 8 for m in responses), "responses not padded to 8"


@pytest.mark.sil("SIL-14")
def test_sil14_unrelated_and_malformed_frames(xcp, can_iface, machine, can_rec):
    n0 = len(can_rec.ids(CFG.xcp_res_id))
    with can.Bus(interface="socketcan", channel=can_iface) as bus:
        bus.send(can.Message(arbitration_id=0x554, data=b"\xff\x00", is_extended_id=False))
        bus.send(can.Message(arbitration_id=CFG.xcp_cmd_id, data=b"", is_extended_id=False))
        bus.send(can.Message(arbitration_id=CFG.xcp_cmd_id, data=b"\x01", is_extended_id=False))
    time.sleep(0.2)
    assert machine.proc.poll() is None, "server crashed on malformed frames"
    assert call_or_na(xcp.status) is not None, "server stopped answering"
    replies = can_rec.ids(CFG.xcp_res_id)[n0:]
    assert all(m.data[0] in (0xFF, 0xFE) for m in replies), "unexpected PID"


# ------------------------------------------------------------------ SIL-15
@pytest.mark.sil("SIL-15")
@pytest.mark.slow
def test_sil15_heartbeat_rollover(machine, can_rec, sig, names, evidence):
    machine.ctl.capture(evidence.dir / "run.csv", pins=[], duration="26s")
    hb = [m for m in can_rec.ids(CFG.heartbeat_id)]
    assert len(hb) >= 260
    assert all(m.dlc == 1 for m in hb)
    seq = [m.data[0] for m in hb]
    assert all((b - a) % 256 == 1 for a, b in zip(seq, seq[1:])), "sequence gap"
    assert any(a == 0xFF and b == 0x00 for a, b in zip(seq, seq[1:])), "no FF->00"
    dt = [b.timestamp - a.timestamp for a, b in zip(hb, hb[1:])]
    fig = timing.series({"heartbeat": ([m.timestamp - hb[0].timestamp for m in hb], seq)},
                        "SIL-15 heartbeat counter on CAN 0x100", "counter")
    evidence.figure(fig, "heartbeat", "Heartbeat counter vs time")
    timing.close(fig)
    evidence.metric("heartbeat_period_mean_s", sum(dt) / len(dt))
    snap = int(sig.read(names["heartbeat"]["counter"]))
    assert (snap - seq[-1]) % 256 <= 2, "XCP snapshot disagrees with CAN"


# ------------------------------------------------------------------ SIL-16
@pytest.mark.sil("SIL-16")
def test_sil16_read_every_measurement(xcp, a2l, evidence):
    rows = []
    for m in a2l.measurements():
        raw = call_or_na(xcp.read, m["address"], m["length"])
        assert len(raw) == m["length"], m["name"]
        rows.append([m["name"], m["datatype"], hex(m["address"]), raw.hex()])
    evidence.table("measurements", ["name", "type", "address", "raw"], rows)


@pytest.mark.sil("SIL-16")
def test_sil16_measurements_reject_writes(xcp, a2l):
    ro = [m for m in a2l.measurements() if not m["writable"]][:10]
    if not ro:
        pytest.skip("A2L has no read-only measurement")
    for m in ro:
        before = call_or_na(xcp.read, m["address"], m["length"])
        try:
            xcp.write(m["address"], bytes(m["length"]))
        except Exception:
            pass  # rejection by error response is acceptable
        after = xcp.read(m["address"], m["length"])
        assert after == before or m["name"].startswith(("rt_", "cnt")), m["name"]


@pytest.mark.sil("SIL-16")
def test_sil16_big_endian_wire(a2l):
    assert a2l.big_endian, "e200 target must declare MSB_FIRST"


# ------------------------------------------------------------------ SIL-17
@pytest.mark.sil("SIL-17")
def test_sil17_calibration_boundaries(xcp, a2l, evidence):
    sig = Signals(a2l, xcp)
    rows = []
    for c in a2l.characteristics():
        if c["dims"] or not c["writable"]:
            continue
        lo, hi = c["lower"], c["upper"]
        orig = call_or_na(xcp.read, c["address"], c["length"])
        for value, ok in ((lo, True), (hi, True), ((lo + hi) / 2, True)):
            sig.write(c["name"], value)
            got = sig.read(c["name"])
            assert got == pytest.approx(value, rel=1e-6, abs=1), (c["name"], value)
            rows.append([c["name"], value, got])
        if c["datatype"].startswith("FLOAT"):
            for bad in (math.nan, math.inf):
                before = xcp.read(c["address"], c["length"])
                sig.write(c["name"], bad)
                assert xcp.read(c["address"], c["length"]) == before, f"{c['name']} took {bad}"
        xcp.write(c["address"], orig)
    evidence.table("calibration round trip", ["name", "set", "read back"], rows)


@pytest.mark.sil("SIL-17")
def test_sil17_invalid_address_rejected(xcp):
    with pytest.raises(Exception):
        call_or_na(xcp.read, 0x0, 4)


# ------------------------------------------------------------------ SIL-18
@pytest.mark.sil("SIL-18")
def test_sil18_daq_events(xcp, a2l, names, evidence):
    events = {e["cycle"]: e["channel"] for e in a2l.events()}
    hb = a2l.get(names["heartbeat"]["counter"]) if names["heartbeat"]["counter"] in a2l else None
    if not hb:
        pytest.skip("A2L has no heartbeat counter")
    rows, series = [], {}
    for cycle_ms in (1, 10, 100, 1000):
        if cycle_ms not in events:
            rows.append([cycle_ms, "no event", "", ""])
            continue
        secs = max(2.0, 5 * cycle_ms / 1000)
        samples = call_or_na(xcp.daq, [(hb["address"], hb["length"], events[cycle_ms])], secs)
        expected = secs * 1000 / cycle_ms
        rows.append([cycle_ms, len(samples), round(expected), f"{len(samples)/expected:.2%}"])
        assert len(samples) == pytest.approx(expected, rel=0.1), cycle_ms
        ts = [s[1] for s in samples if s[1] is not None]
        if ts:
            series[f"{cycle_ms} ms"] = (ts, [s[2][0] for s in samples if s[1] is not None])
    evidence.table("DAQ sample counts", ["event ms", "samples", "expected", "ratio"], rows)
    if series:
        fig = timing.series(series, "SIL-18 DAQ samples per event channel", "raw")
        evidence.figure(fig, f"daq_{xcp.name}", f"DAQ over {xcp.name}")
        timing.close(fig)


# ------------------------------------------------------------------ SIL-19
@pytest.mark.sil("SIL-19")
def test_sil19_bandwidth_budget(xcp, a2l, can_rec, evidence):
    meas = [m for m in a2l.measurements() if m["length"] <= 4][:40]
    ev1 = min(a2l.events(), key=lambda e: e["cycle"])
    try:
        call_or_na(xcp.daq, [(m["address"], m["length"], ev1["channel"]) for m in meas], 3.0)
    except Exception as e:  # rejecting excess DAQ is an accepted policy
        evidence.note(f"DAQ request rejected: {e}")
    frames = [m for m in can_rec.frames if m.timestamp >= can_rec.frames[-1].timestamp - 3.0]
    bits = sum(47 + 8 * m.dlc + (8 * m.dlc + 34) // 5 for m in frames)  # CAN 2.0A + stuffing
    load = bits / 3.0 / 500_000
    evidence.metric("bus_load", load)
    assert load <= 0.70, f"bus load {load:.0%} over 70 % budget"
    hb = [m.timestamp for m in can_rec.ids(CFG.heartbeat_id) if m.timestamp >= frames[0].timestamp]
    assert all(b - a < 0.15 for a, b in zip(hb, hb[1:])), "heartbeat starved"
