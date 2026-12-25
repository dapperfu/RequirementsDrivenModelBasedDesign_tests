"""SIL-28..31: RGB modes, switch debounce, startup/reset, watchdog."""
from __future__ import annotations

import itertools

import pytest

from sil import timing


def run(machine, ev, tag, secs, pins=()):
    return machine.ctl.capture(ev.dir / f"{tag}.csv", pins=list(pins), duration=f"{secs}s")


@pytest.mark.sil("SIL-28")
@pytest.mark.parametrize("rgb", list(itertools.product((0, 255), repeat=3)))
def test_sil28_mode0_calibrated(rgb, machine, sig, names, evidence):
    r = names["rgb"]
    sig.write(r["mode"], 0)
    for n, v in zip(r["cal"], rgb):
        sig.write(n, v)
    run(machine, evidence, "m0", 0.05)
    assert tuple(int(sig.read(n)) for n in r["out"]) == rgb


@pytest.mark.sil("SIL-28")
def test_sil28_mode1_pot(machine, sig, names, evidence):
    r, a = names["rgb"], names["alg"]
    sig.write(r["mode"], 1)
    sig.write(a["pot_override_enable"], 1)
    seen = []
    for pot in (0.0, 0.5, 1.0):
        sig.write(a["pot_override"], pot)
        run(machine, evidence, "m1", 0.05)
        seen.append([int(sig.read(n)) for n in r["out"]])
    evidence.table("mode 1", ["R", "G", "B"], seen)
    red, green, blue = zip(*seen)
    assert list(red) == sorted(red) and red[0] < red[-1]
    assert list(blue) == sorted(blue, reverse=True) and blue[0] > blue[-1]
    assert set(green) == {0}


@pytest.mark.sil("SIL-28")
def test_sil28_mode2_heartbeat(machine, sig, names, evidence):
    r = names["rgb"]
    sig.write(r["mode"], 2)
    for _ in range(3):
        run(machine, evidence, "m2", 0.3)
        hb = int(sig.read(names["heartbeat"]["counter"]))
        rr, g, b = (int(sig.read(n)) for n in r["out"])
        assert (rr, b) == (0, 0)
        assert abs(g - hb) % 256 <= 1


@pytest.mark.sil("SIL-29")
def test_sil29_debounce_and_arbitration(machine, sig, names, evidence):
    r = names["rgb"]
    sw1, sw2 = r["sw_pins"]
    sig.write(r["mode"], 0)
    # 5 bounces of 2 ms, then held 50 ms: exactly one press
    drives = []
    t = 0.0
    for i in range(10):
        drives.append(f"{t:.4f}s:{sw1}={i % 2}")
        t += 0.002
    drives += [f"{t:.4f}s:{sw1}=1", f"{t + 0.05:.4f}s:{sw1}=0"]
    machine.ctl.run("generate", *drives)
    run(machine, evidence, "bounce", 0.1, [sw1])
    assert int(sig.read(r["mode"])) == 1, "bouncing press not counted once"
    # simultaneous SW1+SW2: SW2 wins -> mode 0
    machine.ctl.run("generate", f"0s:{sw1}=1", f"0s:{sw2}=1", f"0.05s:{sw1}=0", f"0.05s:{sw2}=0")
    run(machine, evidence, "both", 0.1, [sw1, sw2])
    assert int(sig.read(r["mode"])) == 0, "SW2 did not take precedence"


@pytest.mark.sil("SIL-30")
def test_sil30_startup_no_spurious_pulses(sil_machine, evidence):
    m = sil_machine(hold=True)
    outs = ["PWM0", "PWM1", "PWM2", "PWM3", "COMPARE0", "COMPARE1",
            "GPIO_OUT0", "GPIO_OUT1", "GPIO_OUT2", "GPIO_OUT3"]
    m.qmp("cont")
    cap = m.ctl.capture(evidence.dir / "boot.csv", pins=outs, duration="0.2s")
    fig = timing.digital({p: cap.edges.get(p, []) for p in outs}, "SIL-30 outputs from reset", t_max=0.2)
    evidence.figure(fig, "boot", "Outputs from reset release")
    timing.close(fig)
    for p in outs:
        e = cap.edges.get(p, [])
        if len(e) >= 3:
            first_pulse = e[2][0] - e[1][0]
            later = [b[0] - a[0] for a, b in zip(e[2:], e[3:])]
            assert not later or first_pulse >= min(later) * 0.9, f"{p} runt pulse at start"


@pytest.mark.sil("SIL-30")
def test_sil30_reset_restores_defaults(machine, sig, names, evidence):
    pwm = names["pwm"]
    sig.write(pwm["freq"][0], 5000)
    machine.qmp("system_reset")
    run(machine, evidence, "reset", 0.1)
    assert sig.read(pwm["freq"][0]) == pwm["default_hz"][0]


@pytest.mark.sil("SIL-31")
@pytest.mark.parametrize("task", [0, 1, 2, 3])
def test_sil31_watchdog_stall(task, machine, sig, names, evidence):
    s = names["safety"]
    n0 = int(sig.read(s["wdg_service_count"]))
    run(machine, evidence, "healthy", 0.5)
    assert int(sig.read(s["wdg_service_count"])) > n0, "healthy run did not service watchdog"
    sig.write(s["stall_task"], task + 1)
    run(machine, evidence, "stalled", 2.0)
    assert int(sig.read(s["reset_cause"])) != 0, "no watchdog reset recorded"
