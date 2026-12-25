"""XCP binding self-check against the xcp-tools demo server (xcp_demo_c).

Needs no firmware: it proves each binding (xcp_tools, pyxcp, xcp-client)
works on this machine before the SIL XCP cases rely on it, and fills the
binding comparison table with real results.
"""
from __future__ import annotations

import fcntl
import os
import shutil
import subprocess
import time
from pathlib import Path

import pytest

from conftest import call_or_na
from sil import canbus, timing, xcp_backends
from sil.signals import Signals

pytestmark = pytest.mark.xcp_backend
DEMO_A2L = Path("/opt/xcp-tools/share/a2l/xcp_demo_c.a2l")
CMD, RES = 0x7E0, 0x7E1


@pytest.fixture
def demo(can_iface, can_rec):
    exe = shutil.which("xcp_demo_c") or "/opt/xcp-tools/bin/xcp_demo_c"
    if not Path(exe).is_file() or not DEMO_A2L.is_file():
        pytest.skip("missing tool xcp_demo_c or its A2L")
    # xcp_demo_c also binds TCP/UDP 5555, so one instance per host at a time
    canbus.LOCK_DIR.mkdir(parents=True, exist_ok=True)
    lock = os.open(canbus.LOCK_DIR / "xcp_demo.lock", os.O_CREAT | os.O_RDWR, 0o644)
    fcntl.flock(lock, fcntl.LOCK_EX)
    p = subprocess.Popen([exe, can_iface, hex(CMD), hex(RES)], stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL)
    time.sleep(0.3)
    can_rec.mark("demo server started")
    try:
        yield can_iface
    finally:
        p.terminate()
        p.wait(5)
        fcntl.flock(lock, fcntl.LOCK_UN)
        os.close(lock)


@pytest.fixture
def demo_xcp(backend, demo):
    b = xcp_backends.make(backend, xcp_backends.Target(demo, CMD, RES, DEMO_A2L))
    b.info = b.connect()
    yield b
    b.close()


@pytest.fixture
def demo_a2l():
    import xcp_tools
    return xcp_tools.A2l.from_file(str(DEMO_A2L))


def test_connect(demo_xcp, evidence):
    evidence.metric("connect", demo_xcp.info)
    assert demo_xcp.info is not None


def test_get_status(demo_xcp):
    assert isinstance(call_or_na(demo_xcp.status), int)


def test_read_every_measurement(demo_xcp, demo_a2l, evidence):
    rows = []
    for m in demo_a2l.measurements():
        raw = call_or_na(demo_xcp.read, m["address"], m["length"])
        assert len(raw) == m["length"]
        rows.append([m["name"], m["datatype"], raw.hex()])
    evidence.table("measurements", ["name", "type", "raw"], rows)


def test_calibration_round_trip(demo_xcp, demo_a2l, backend):
    c = next(c for c in demo_a2l.characteristics() if c["writable"] and not c["dims"])
    if backend == "xcp-client":
        demo_xcp.write_name(c["name"], 42)  # by name; no read-back path headless
        return
    sig = Signals(demo_a2l, demo_xcp)
    orig = sig.read(c["name"])
    for v in (c["lower"], c["upper"], 42):
        sig.write(c["name"], v)
        assert sig.read(c["name"]) == pytest.approx(v)
    sig.write(c["name"], orig)


def test_daq_10ms(demo_xcp, demo_a2l, backend, evidence):
    m = demo_a2l.get("counter_u16_value")
    ev = demo_a2l.events()[0]
    if backend == "xcp-client":
        mf4 = demo_xcp.record([m["name"]], 2.0)
        assert mf4.is_file() and mf4.stat().st_size > 0, "no MDF4 recorded"
        evidence.metric("mdf4_bytes", mf4.stat().st_size)
        return
    samples = call_or_na(demo_xcp.daq, [(m["address"], m["length"], ev["channel"])], 2.0)
    n = len(samples)
    evidence.metric("samples_2s", n)
    assert n == pytest.approx(200, rel=0.1), f"{n} samples in 2 s at 10 ms"
    ts = [s[1] for s in samples if s[1] is not None]
    vals = [xcp_backends.decode(m["datatype"], s[2], demo_a2l.big_endian) for s in samples]
    x = ts if len(ts) == len(vals) else list(range(len(vals)))
    fig = timing.series({m["name"]: (x, vals)}, f"DAQ 10 ms via {backend}", "counter")
    evidence.figure(fig, f"daq_{backend}", f"DAQ samples from xcp_demo_c via {backend}")
    timing.close(fig)
