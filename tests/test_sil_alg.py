"""SIL-24..27: IIR/PID, FFT, matrix/nonlinear solver, cross-rate integration.

Inputs go in through the POT override calibration; outputs are compared
with independent numpy references at abs 1e-5 + rel 1e-4 (design tolerance).
Algorithm coefficients are read from the target so the reference uses the
frozen values, not a copy that can drift.
"""
from __future__ import annotations

import numpy as np
import pytest

from sil import timing

ABS, REL = 1e-5, 1e-4


def close(a, b):
    a, b = np.asarray(a, float), np.asarray(b, float)
    return np.all(np.abs(a - b) <= ABS + REL * np.abs(b))


def drive_pot(machine, sig, names, values, step_s, out_name, ev, tag):
    a = names["alg"]
    sig.write(a["pot_override_enable"], 1)
    outs = []
    for i, v in enumerate(values):
        sig.write(a["pot_override"], float(v))
        machine.ctl.capture(ev.dir / f"{tag}.csv", pins=[], duration=f"{step_s}s")
        outs.append(sig.read(out_name))
    sig.write(a["pot_override_enable"], 0)
    return np.asarray(outs)


def iir_reference(b, a, x):
    y, zx, zy = [], [0.0] * len(b), [0.0] * len(a)
    for v in x:
        zx = [v] + zx[:-1]
        out = sum(bi * xi for bi, xi in zip(b, zx)) - sum(ai * yi for ai, yi in zip(a[1:], zy))
        zy = [out] + zy[:-1]
        y.append(out)
    return np.asarray(y)


SEQUENCES = {
    "step": np.r_[np.zeros(10), np.ones(40)],
    "ramp": np.linspace(0, 1, 50),
    "impulse": np.r_[0, 1, np.zeros(48)],
    "saturation": np.r_[np.zeros(5), np.full(45, 1.0)] * 10,
}


@pytest.mark.sil("SIL-24")
@pytest.mark.parametrize("seq", SEQUENCES)
def test_sil24_iir(seq, machine, sig, names, a2l, evidence):
    coeffs = [c["name"] for c in a2l.characteristics() if c["name"].startswith("cal_iir_")]
    if not coeffs:
        pytest.skip("A2L has no cal_iir_* coefficients to build the reference from")
    b = [sig.read(n) for n in sorted(coeffs) if "_b" in n]
    a = [1.0] + [sig.read(n) for n in sorted(coeffs) if "_a" in n and not n.endswith("a0")]
    x = SEQUENCES[seq]
    y = drive_pot(machine, sig, names, x, 0.005, names["alg"]["iir_out"], evidence, seq)
    ref = iir_reference(b, a, np.clip(x, 0, 1))
    fig = timing.series({"SIL": (list(range(len(y))), y), "reference": (list(range(len(ref))), ref)},
                        f"SIL-24 IIR {seq}", "output")
    evidence.figure(fig, f"iir_{seq}", f"IIR {seq}: SIL vs numpy reference")
    timing.close(fig)
    assert np.all(np.isfinite(y))
    assert close(y, ref), f"max err {np.max(np.abs(y-ref)):.3g}"


@pytest.mark.sil("SIL-24")
def test_sil24_reset_reproducible(sil_machine, a2l, names, evidence):
    from sil import xcp_backends
    from sil.signals import Signals
    runs = []
    for _ in range(2):
        m = sil_machine()
        b = xcp_backends.make("xcp_tools", xcp_backends.Target(m.can_iface)); b.connect()
        s = Signals(a2l, b)
        runs.append(drive_pot(m, s, names, SEQUENCES["step"], 0.005, names["alg"]["pid_out"], evidence, "pid"))
        b.close(); m.stop()
    assert np.array_equal(runs[0], runs[1]), "PID not reproducible after reset"


FFT_INPUTS = {
    "dc": np.full(128, 0.5),
    "impulse": np.r_[1.0, np.zeros(127)],
    "sine_bin8": 0.5 + 0.5 * np.sin(2 * np.pi * 8 * np.arange(128) / 128),
}


@pytest.mark.sil("SIL-25")
@pytest.mark.parametrize("kind", FFT_INPUTS)
def test_sil25_fft(kind, machine, sig, names, a2l, evidence):
    mag_name = names["alg"]["fft_mag"]
    obj = sig.obj(mag_name)
    if not obj["dims"]:
        pytest.skip(f"{mag_name} is not an array")
    x = FFT_INPUTS[kind]
    drive_pot(machine, sig, names, x, 0.005, mag_name, evidence, kind)
    n = obj["dims"][0]
    width = obj["length"] // n
    raw = sig.xcp.read(obj["address"], obj["length"])
    import struct
    fmt = (">" if sig.be else "<") + ("f" if width == 4 else "d") * n
    got = np.asarray(struct.unpack(fmt, raw))
    ref = np.abs(np.fft.fft(x))[:n] / len(x)  # frozen convention: magnitude / N
    fig = timing.series({"SIL": (list(range(n)), got), "numpy DFT": (list(range(n)), ref)},
                        f"SIL-25 FFT {kind}", "|X[k]|/N")
    evidence.figure(fig, f"fft_{kind}", f"FFT {kind}: SIL vs numpy")
    timing.close(fig)
    assert close(got, ref)


@pytest.mark.sil("SIL-26")
@pytest.mark.parametrize("pot", [0.0, 0.5, 1.0])
@pytest.mark.parametrize("workload", [0, 1, 64, 256])
def test_sil26_solver(pot, workload, machine, sig, names, evidence):
    a = names["alg"]
    sig.write(a["pot_override_enable"], 1)
    sig.write(a["pot_override"], pot)
    sig.write(names["rtos"]["workload"], workload)
    machine.ctl.capture(evidence.dir / "solve.csv", pins=[], duration="0.2s")
    iters = int(sig.read(a["solver_iter"]))
    out = sig.read(a["solver_out"])
    assert np.isfinite(out)
    assert iters <= max(workload, 1), "iterations not bounded by workload"
    if workload == 0:
        assert iters == 0, "workload 0 must disable optional iterations"
    evidence.metric("solver", {"pot": pot, "workload": workload, "iters": iters, "out": out})


@pytest.mark.sil("SIL-27")
def test_sil27_cross_rate_integration(machine, sig, names, evidence):
    a = names["alg"]
    jobs0 = [int(sig.read(n)) for n in a["job_count"]]
    for g in (0.5, 2.0, 1.0):
        sig.write(a["gain"], g)
        machine.ctl.capture(evidence.dir / "x.csv", pins=[], duration="0.1s")
        assert np.isfinite(sig.read(a["pid_out"]))
    jobs = [int(sig.read(n)) - j for n, j in zip(a["job_count"], jobs0)]
    evidence.table("jobs in 0.3 s", ["iir", "fft", "solver"], [jobs])
    assert all(j > 0 for j in jobs), "an algorithm task did not run"
    w0 = int(sig.read(a["solver_iter"]))
    sig.write(names["rtos"]["workload"], 256)
    machine.ctl.capture(evidence.dir / "w.csv", pins=[], duration="0.2s")
    assert int(sig.read(a["solver_iter"])) != w0, "workload did not change iteration count"
