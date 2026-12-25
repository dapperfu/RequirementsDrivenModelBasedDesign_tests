"""SIL-03, SIL-20..23, SIL-32: FreeRTOS releases, jitter, preemption,
trace modes, overload and PIT/STM timing.

Timing diagrams come from three independent sources: the TRACE_* pins in
the SIL capture, XCP reads of the release counters, and lldb samples of
the STM counter at a breakpoint.
"""
from __future__ import annotations

import pytest

from sil import debugger, timing
from sil.config import CFG

TRACE = ["TRACE_ADC", "TRACE_CONTROL", "TRACE_SLOW", "TRACE_XCP"]


@pytest.mark.sil("SIL-03")
def test_sil03_release_counts_10s(machine, sig, names, evidence):
    r = names["rtos"]
    start = {k: int(sig.read(v)) for k, v in r["release_count"].items()}
    machine.ctl.capture(evidence.dir / "10s.csv", pins=TRACE, duration="10s")
    rows, bad = [], []
    for task, sym in r["release_count"].items():
        n = int(sig.read(sym)) - start[task]
        exp = r["expected_10s"][task]
        rows.append([task, exp, n])
        if n != exp:
            bad.append(task)
    evidence.table("Release counts in [0, 10 s)", ["task", "expected", "actual"], rows)
    assert not bad, f"release count mismatch: {bad}"


@pytest.mark.sil("SIL-20")
def test_sil20_absolute_releases_and_jitter(machine, evidence):
    cap = machine.ctl.capture(evidence.dir / "trace.csv", pins=TRACE, duration="10s")
    stats, errs = [], {}
    for pin, period in (("TRACE_ADC", 1e-3), ("TRACE_CONTROL", 10e-3), ("TRACE_SLOW", 100e-3)):
        rises = cap.rising(pin)
        if len(rises) < 3:
            pytest.fail(f"{pin}: no trace edges (trace mode disabled?)")
        j = timing.jitter(rises, period)
        stats.append([pin, j["n"], f"{j['max_abs_s']*1e6:.2f}", f"{j['drift_s']*1e6:.2f}"])
        errs[pin] = [(t - rises[0]) - round((t - rises[0]) / period) * period for t in rises]
        assert abs(j["drift_s"]) < period / 100, f"{pin} drifts"
    evidence.table("Release jitter vs absolute schedule", ["trace", "n", "max |err| µs", "drift µs"], stats)
    fig = timing.jitter_hist(errs, "SIL-20 release error (pin capture)")
    evidence.figure(fig, "jitter", "Release jitter histogram from TRACE pins")
    timing.close(fig)
    fig = timing.digital({p: [e for e in cap.edges.get(p, []) if e[0] < 0.25] for p in TRACE},
                         "SIL-20 task trace, first 250 ms", t_max=0.25)
    evidence.figure(fig, "trace_250ms", "TRACE pins, first 250 ms of virtual time")
    timing.close(fig)


@pytest.mark.sil("SIL-21")
def test_sil21_preemption(machine, sig, names, evidence):
    sig.write(names["rtos"]["trace_mode"], 2)  # scheduler marks
    sig.write(names["rtos"]["workload"], 8)   # 8 ms slow demand
    cap = machine.ctl.capture(evidence.dir / "pre.csv", pins=TRACE, duration="0.5s")
    slow_hi, adc_hi = cap.rising("TRACE_SLOW"), cap.rising("TRACE_ADC")
    slow_lo = cap.falling("TRACE_SLOW")
    preempted = [a for a in adc_hi if slow_hi and slow_hi[0] < a < slow_lo[0]]
    assert preempted, "ADC never preempted the slow task"
    # in scheduler mode TRACE_SLOW drops while ADC runs
    assert any(slow_hi[0] < f < slow_lo[-1] for f in slow_lo[:-1]), "slow trace not switched out"
    fig = timing.digital({p: [e for e in cap.edges.get(p, []) if e[0] < slow_lo[0] + 2e-3] for p in TRACE},
                         "SIL-21 preemption of slow by ADC")
    evidence.figure(fig, "preemption", "Slow task preempted by ADC")
    timing.close(fig)


@pytest.mark.sil("SIL-22")
@pytest.mark.parametrize("mode", [0, 1, 2], ids=["disabled", "application", "scheduler"])
def test_sil22_trace_modes(mode, machine, sig, names, evidence):
    sig.write(names["rtos"]["trace_mode"], mode)
    cap = machine.ctl.capture(evidence.dir / f"mode{mode}.csv", pins=TRACE, duration="0.3s")
    counts = {p: len(cap.edges.get(p, [])) for p in TRACE}
    evidence.metric("edges", counts)
    if mode == 0:
        assert all(n <= 1 for n in counts.values()), "trace disabled but pins toggle"
    else:
        assert all(counts[p] > 2 for p in TRACE[:3]), counts


@pytest.mark.sil("SIL-23")
def test_sil23_overload(machine, sig, names, evidence):
    r = names["rtos"]
    miss0 = int(sig.read(r["deadline_miss"]))
    ctrl0 = int(sig.read(r["release_count"]["control"]))
    sig.write(r["workload"], 150)  # > 100 ms slow period
    machine.ctl.capture(evidence.dir / "over.csv", pins=TRACE, duration="1s")
    misses = int(sig.read(r["deadline_miss"])) - miss0
    ctrl = int(sig.read(r["release_count"]["control"])) - ctrl0
    evidence.metric("slow_misses", misses)
    assert 1 <= misses <= 10, "misses not counted once per job"
    assert ctrl == pytest.approx(100, abs=1), "higher-priority control lost releases"


@pytest.mark.sil("SIL-32")
def test_sil32_stm_via_debugger(sil_machine, elf, names, evidence):
    """STM timestamps sampled by lldb at each control step (debugger source)."""
    m = sil_machine(gdb=True, hold=True)
    r = names["rtos"]
    hits = debugger.sample(elf, m.gdb_port, names["debug"]["step_function"],
                           [r["stm_now"], r["pit_count"]], hits=50)
    stm = [h[r["stm_now"]] for h in hits]
    dt = [(b - a) % (1 << 32) for a, b in zip(stm, stm[1:])]  # wrap-safe
    fig = timing.series({"STM delta (ticks)": (list(range(len(dt))), dt)},
                        "SIL-32 STM ticks between control steps (lldb)", "ticks")
    evidence.figure(fig, "stm_lldb", "STM deltas sampled at a breakpoint by lldb")
    timing.close(fig)
    assert max(dt) - min(dt) <= max(dt) * 0.01, "control step interval not constant"
    pit = [h[r["pit_count"]] for h in hits]
    assert all(b >= a for a, b in zip(pit, pit[1:])), "PIT count went backwards"
