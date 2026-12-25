"""Algorithm benchmarks: the same 60 s of virtual time run all out
(icount sleep=off) and at wall-clock speed (sleep=on).

Reported per algorithm: jobs completed, jobs per virtual second, wall time,
real-time factor (virtual s / wall s) and, from the trace pins, job
execution time. The report renders the speed x algorithm table.
"""
from __future__ import annotations

import time

import pytest

from sil import timing
from sil.config import CFG

ALGS = {"iir": ("alg_jobs_iir", "TRACE_CONTROL"),
        "fft": ("alg_jobs_fft", "TRACE_SLOW"),
        "solver": ("alg_jobs_solver", "TRACE_SLOW")}


@pytest.mark.benchmark
@pytest.mark.slow
@pytest.mark.sil("SIL-27")
@pytest.mark.parametrize("speed", ["max", "wall"])
def test_benchmark_algorithms(speed, sil_machine, a2l, evidence):
    from sil import xcp_backends
    from sil.signals import Signals
    m = sil_machine(speed=speed)
    xcp = xcp_backends.make("xcp_tools", xcp_backends.Target(m.can_iface))
    xcp.connect()
    sig = Signals(a2l, xcp)
    sig.write("cal_trace_mode", 1)
    start = {k: int(sig.read(sym)) for k, (sym, _) in ALGS.items()}
    t0 = time.perf_counter()
    cap = m.ctl.capture(evidence.dir / f"{speed}.csv",
                        pins=sorted({p for _, p in ALGS.values()}),
                        duration=f"{CFG.benchmark_seconds}s", lockstep=(speed == "max"))
    wall = time.perf_counter() - t0
    rows = []
    for k, (sym, pin) in ALGS.items():
        jobs = int(sig.read(sym)) - start[k]
        r, f = cap.rising(pin), cap.falling(pin)
        exec_us = [(next(x for x in f if x > a) - a) * 1e6 for a in r if any(x > a for x in f)]
        mean_exec = sum(exec_us) / len(exec_us) if exec_us else float("nan")
        rows.append([k, jobs, f"{jobs / CFG.benchmark_seconds:.1f}", f"{mean_exec:.1f}"])
        evidence.matrix(f"{k} jobs/s", speed, "passed" if jobs else "failed",
                        f"{jobs / CFG.benchmark_seconds:.1f}")
        evidence.matrix(f"{k} exec µs", speed, "passed", f"{mean_exec:.1f}")
    rtf = CFG.benchmark_seconds / wall
    evidence.matrix("wall time s", speed, "passed", f"{wall:.2f}")
    evidence.matrix("real-time factor", speed, "passed", f"{rtf:.2f}×")
    evidence.table(f"{speed}: {CFG.benchmark_seconds:.0f} s virtual in {wall:.2f} s wall ({rtf:.2f}×)",
                   ["algorithm", "jobs", "jobs / virtual s", "mean exec µs"], rows)
    evidence.metric("wall_s", wall)
    evidence.metric("real_time_factor", rtf)
    fig = timing.digital({p: [e for e in cap.edges.get(p, []) if e[0] < cap_t0(cap) + 0.2]
                          for p in sorted({p for _, p in ALGS.values()})},
                         f"Algorithm task trace, first 200 ms ({speed})")
    evidence.figure(fig, f"trace_{speed}", f"Algorithm traces at {speed} speed")
    timing.close(fig)
    xcp.close()
    assert all(r[1] > 0 for r in rows), "an algorithm never ran"
    if speed == "wall":
        assert rtf == pytest.approx(1.0, rel=0.1), f"wall-clock run at {rtf:.2f}× real time"


def cap_t0(cap) -> float:
    return min((e[0][0] for e in cap.edges.values() if e), default=0.0)
