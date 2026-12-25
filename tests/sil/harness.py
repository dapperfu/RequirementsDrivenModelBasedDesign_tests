"""Start the e200 QEMU machine and drive its SIL pin bridge.

Machine  : qemu-system-e200 with the e200-sil-bridge chardev, a CAN bus
           bridged to one vcanN, an optional gdb stub and a QMP socket.
SilCtl   : thin wrapper over qemu-eabivle-sil (pin/analog/capture/fault).
Capture  : edges read back from a .csv capture, for independent timing math.

Speed modes: "max" runs icount with sleep=off (as fast as the host can);
"wall" runs icount with sleep=on, so virtual time tracks the wall clock.
"""
from __future__ import annotations

import csv
import json
import os
import socket
import subprocess
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path

from .config import CFG


class HarnessError(RuntimeError):
    pass


def _wait_socket(path: Path, timeout: float, proc: subprocess.Popen) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            raise HarnessError(f"QEMU exited with {proc.returncode} before {path} appeared")
        if path.exists():
            s = socket.socket(socket.AF_UNIX)
            try:
                s.connect(str(path))
                return
            except OSError:
                pass
            finally:
                s.close()
        time.sleep(0.05)
    raise HarnessError(f"timed out waiting for {path}")


@dataclass
class Machine:
    elf: Path
    can_iface: str | None = None
    speed: str = "max"            # "max" | "wall"
    gdb_port: int | None = None
    hold: bool = False            # start halted (-S) for a debugger
    extra: list[str] = field(default_factory=list)

    def __post_init__(self) -> None:
        self.dir = Path(tempfile.mkdtemp(prefix="sil-"))
        self.sil_sock = self.dir / "sil.sock"
        self.qmp_sock = self.dir / "qmp.sock"
        self.log = self.dir / "qemu.log"
        self.proc: subprocess.Popen | None = None

    def argv(self) -> list[str]:
        sleep = "off" if self.speed == "max" else "on"
        machine = "devkit-mpc5744p,sil=sil" + (",sil-strict=on" if CFG.map_hash else "")
        argv = [str(CFG.qemu_system), "-display", "none", "-nodefaults",
                "-icount", f"shift=4,sleep={sleep}",
                "-chardev", f"socket,id=sil,path={self.sil_sock},server=on,wait=off",
                "-qmp", f"unix:{self.qmp_sock},server=on,wait=off",
                "-kernel", str(self.elf)]
        if self.can_iface:
            # FlexCAN_0 and FlexCAN_1 share the one vcanN: CAN1 (IRS005, SIL-12) is only
            # reachable when canbus1 is bridged too.
            machine += ",canbus0=canbus0,canbus1=canbus1"
            for k in (0, 1):
                argv += ["-object", f"can-bus,id=canbus{k}",
                         "-object", f"can-host-socketcan,id=canhost{k},if={self.can_iface},canbus=canbus{k}"]
        argv[argv.index("-icount"):argv.index("-icount")] = ["-M", machine]
        if self.gdb_port:
            argv += ["-gdb", f"tcp::{self.gdb_port}"]
        if self.hold:
            argv += ["-S"]
        return argv + self.extra

    def start(self, timeout: float = 20.0) -> "Machine":
        self.proc = subprocess.Popen(self.argv(), stdout=self.log.open("w"),
                                     stderr=subprocess.STDOUT)
        _wait_socket(self.sil_sock, timeout, self.proc)
        return self

    def stop(self) -> None:
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(5)
            except subprocess.TimeoutExpired:
                self.proc.kill()

    def __enter__(self) -> "Machine":
        return self.start()

    def __exit__(self, *exc) -> None:
        self.stop()

    @property
    def ctl(self) -> "SilCtl":
        return SilCtl(self.sil_sock, self.qmp_sock)

    def qmp(self, command: str, **arguments) -> dict:
        s = socket.socket(socket.AF_UNIX)
        s.connect(str(self.qmp_sock))
        f = s.makefile("rw")
        json.loads(f.readline())
        for cmd in ({"execute": "qmp_capabilities"}, {"execute": command, "arguments": arguments}):
            f.write(json.dumps(cmd) + "\n")
            f.flush()
            while "return" not in (reply := json.loads(f.readline())) and "error" not in reply:
                pass
        s.close()
        if "error" in reply:
            raise HarnessError(reply["error"])
        return reply["return"]


THRESHOLD_V = 1.65  # digital level of a recorded voltage (3.3 V I/O)


@dataclass
class SilCtl:
    """qemu-eabivle-sil, one CLI call per bridge session.

    The bridge lets go of every level a session drove when it disconnects,
    so stimulus and recording run in one session (`session`), and levels
    that must stay while XCP reads happen run in a background session
    (`hold`).
    """
    sock: Path
    qmp_sock: Path | None = None

    @staticmethod
    def name(pin: str) -> str:
        """Function (PWM0) -> bridge id (pad:PD10); ids pass through."""
        from .catalog import board_name
        return pin if ":" in pin else board_name(pin)

    def argv(self, *args: str) -> list[str]:
        argv = [str(CFG.qemu_sil), "--socket", str(self.sock)]
        if self.qmp_sock:
            argv += ["--qmp", str(self.qmp_sock)]
        if CFG.map_hash:
            argv += ["--map-hash", CFG.map_hash]
        return argv + list(args)

    def run(self, *args: str, timeout: float = 120.0) -> str:
        res = subprocess.run(self.argv(*args), capture_output=True, text=True, timeout=timeout)
        if res.returncode:
            raise HarnessError(f"{' '.join(args)}: {res.stderr.strip() or res.stdout.strip()}")
        return res.stdout

    # -- state -------------------------------------------------------------
    def info(self) -> str:
        return self.run("info")

    def pins(self) -> set[str]:
        """Every id the board reports: pad:PD10 and net:... forms."""
        ids = set()
        for ln in self.run("pin", "list").splitlines():
            ids |= {t.strip("()") for t in ln.split() if ":" in t}
        return ids

    def pad(self, pin: str) -> str:
        """Pad name the recordings use for a pin (PF12 for net:PB_SW1)."""
        cache = self.__dict__.setdefault("_pads", {})
        if pin not in cache:
            cache[pin] = self.state(pin)["pad"]
        return cache[pin]

    def state(self, pin: str) -> dict:
        return json.loads(self.run("pin", "get", self.name(pin)))

    def get(self, pin: str) -> int:
        return 1 if self.state(pin)["value"] == "high" else 0

    def volts(self, pin: str) -> float:
        return self.state(pin)["uv"] / 1e6

    # -- stimulus + recording ------------------------------------------------
    def _trace(self, events: list[tuple[float, str, float]], kind: str) -> tuple[Path, Path]:
        d = Path(tempfile.mkdtemp(prefix="drive-"))
        pins = sorted({p for _, p, _ in events})
        rows: dict[float, dict[str, float]] = {}
        for t, p, v in sorted(events):
            rows.setdefault(t, {})[p] = v
        with open(d / "trace.csv", "w", newline="") as f:
            w = csv.writer(f)
            w.writerow(["time_s"] + pins)
            for t, vals in rows.items():
                w.writerow([f"{t:.9f}"] + [vals.get(p, "") for p in pins])
        unit = "    unit: V\n" if kind == "analog" else ""
        chans = "".join(f"  - source: {p}\n    pin: {self.name(p)}\n    kind: {kind}\n{unit}    missing: hold\n"
                        for p in pins)
        (d / "map.yaml").write_text("time_column: time_s\ntime_unit: s\ninterpolation: zoh\n"
                                    f"release_at_end: false\nchannels:\n{chans}")
        return d / "trace.csv", d / "map.yaml"

    def _replay_args(self, events, kind, tail, record, out) -> list[str]:
        if not events:  # replay needs one op: re-drive nothing, hold the idle level
            events = [(0.0, record[0], 0)] if record else []
        trace, mapping = self._trace(events, kind)
        args = ["replay", "--map", str(mapping), "--tail", tail]
        if record:
            args += ["--pins", ",".join(self.name(p) for p in record), "--output", str(out)]
        return args + [str(trace)]

    def session(self, out: Path, events: list[tuple[float, str, float]] = (),
                record: list[str] = (), duration: float = 0.0, kind: str = "digital") -> "Capture":
        """Play (t s, pin, value) events and record pins in one session.

        Recording runs for `duration` s of virtual time after the last event.
        """
        events, record = list(events), list(record)
        self.run(*self._replay_args(events, kind, f"{int(duration * 1e6)}us", record, out),
                 timeout=900)
        return Capture.load(out, {p: self.pad(p) for p in record})

    def drive(self, events, kind: str = "digital", tail: str = "0ms") -> None:
        events = list(events)
        self.run(*self._replay_args(events, kind, tail, [], None), timeout=900)

    def capture(self, out: Path, pins: list[str] | None = None, duration: str = "1s",
                lockstep: bool = False) -> "Capture":
        # Not lockstep by default: after a --lockstep session ends, qemu-system-e200 stays
        # paused (QMP query-status "paused", `cont` does not resume), so the firmware stops
        # answering XCP and sending heartbeats for the rest of the test.
        args = ["capture", "--output", str(out), "--duration", duration]
        args += ["--pins", ",".join(map(self.name, pins))] if pins else ["--all-pins"]
        if lockstep:
            args.append("--lockstep")
        self.run(*args, timeout=900)
        return Capture.load(out, {p: self.pad(p) for p in pins or []})

    def hold(self, levels: dict[str, float], kind: str = "digital", seconds: float = 3600.0) -> "Hold":
        """Keep `levels` driven while the with-block runs (XCP reads etc.)."""
        return self.background([(0.0, p, v) for p, v in levels.items()], kind, seconds)

    def background(self, events, kind: str = "digital", seconds: float = 3600.0) -> "Hold":
        """Play events, then hold the last levels, while the with-block runs.

        The bridge serves no other CLI session meanwhile: check results
        over XCP inside the block, or record with `session` afterwards.
        """
        return Hold(self.argv(*self._replay_args(list(events), kind, f"{int(seconds)}s", [], None)))

    @staticmethod
    def square(pin: str, hz: float, seconds: float, duty: float = 0.5) -> list[tuple[float, str, int]]:
        """Events of a square wave, for background() and session()."""
        period, out, t = 1 / hz, [], 0.0
        while t < seconds:
            out += [(t, pin, 1), (t + duty * period, pin, 0)]
            t += period
        return out

    def pwm(self, pin: str, hz: float, duty_pct: float = 50, duration: str = "1s") -> None:
        self.run("generate", "pwm", "--frequency", f"{hz}Hz", "--duty", f"{duty_pct}%",
                 "--duration", duration, "--lockstep", self.name(pin), timeout=900)

    def fault(self, pin: str, kind: str, at: str = "0s", duration: str = "10ms") -> None:
        self.run("fault", "inject", "--type", kind, "--at", at, "--duration", duration,
                 "--lockstep", self.name(pin))

    def replay_capture(self, capture: "Capture", src: str, dst: str, record: list[str],
                       out: Path, tail: float = 0.0) -> "Capture":
        """Harness loopback: play src's recorded edges onto dst, recording."""
        e = capture.edges.get(src, [])
        t0 = e[0][0] if e else 0.0
        return self.session(out, [(t - t0, dst, v) for t, v in e], record, tail)

    def measure(self, capture: Path, pin: str) -> str:
        return self.run("measure", "pin", "--pin", self.name(pin), str(capture))


class Hold:
    """A background replay that keeps levels on the board until exit."""

    def __init__(self, argv: list[str]) -> None:
        self.argv = argv

    def __enter__(self) -> "Hold":
        self.proc = subprocess.Popen(self.argv, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        time.sleep(0.2)
        if self.proc.poll() is not None:
            raise HarnessError(f"hold failed: {self.proc.stderr.read().decode()}")
        return self

    def __exit__(self, *exc) -> None:
        self.proc.terminate()
        self.proc.wait(5)


@dataclass
class Capture:
    """Recorded levels per pin from a qemu-sil long-format CSV
    (simulation_time_ns, pin, signal_type, value, unit).

    edges[pin]  = [(t s, 0|1), ...] digital level changes
    volts[pin]  = [(t s, V), ...]   every recorded sample
    Keys are the CSV pad names and also the names the test asked for.
    """
    path: Path
    edges: dict[str, list[tuple[float, float]]]
    volts: dict[str, list[tuple[float, float]]]
    conflicts: list[tuple[float, str]] = field(default_factory=list)

    @classmethod
    def load(cls, path: Path, asked: dict[str, str] | None = None) -> "Capture":
        volts: dict[str, list[tuple[float, float]]] = {}
        edges: dict[str, list[tuple[float, float]]] = {}
        conflicts: list[tuple[float, str]] = []
        scale = {"uV": 1e-6, "mV": 1e-3}
        with open(path, newline="") as f:
            for row in csv.DictReader(f):
                t = int(row["simulation_time_ns"]) / 1e9
                raw = row["value"]
                if raw in ("high", "low"):
                    v = 3.3 if raw == "high" else 0.0
                else:
                    try:
                        v = float(raw) * scale.get(row.get("unit", ""), 1)
                    except ValueError:  # contention ("conflict") and other states
                        conflicts.append((t, row["pin"]))
                        continue
                volts.setdefault(row["pin"], []).append((t, v))
                level = 1.0 if v > THRESHOLD_V else 0.0
                e = edges.setdefault(row["pin"], [])
                if not e or e[-1][1] != level:
                    e.append((t, level))
        cap = cls(Path(path), edges, volts, conflicts)
        for fn, col in (asked or {}).items():  # alias by the requested name
            for d in (cap.edges, cap.volts):
                if col in d and fn not in d:
                    d[fn] = d[col]
        return cap

    def rising(self, pin: str) -> list[float]:
        e = self.edges.get(pin, [])
        return [t for (t, v), (_, pv) in zip(e[1:], e) if v > pv]

    def falling(self, pin: str) -> list[float]:
        e = self.edges.get(pin, [])
        return [t for (t, v), (_, pv) in zip(e[1:], e) if v < pv]

    def period_duty(self, pin: str) -> tuple[float, float]:
        """Mean period (s) and duty (0..1) from complete cycles."""
        r, f = self.rising(pin), self.falling(pin)
        if len(r) < 2:
            raise AssertionError(f"{pin}: fewer than two rising edges in {self.path.name}")
        period = (r[-1] - r[0]) / (len(r) - 1)
        highs = [next(x for x in f if x > a) - a for a in r[:-1] if any(x > a for x in f)]
        return period, (sum(highs) / len(highs) / period) if highs else 0.0


def tool_available(path: Path) -> bool:
    return Path(path).is_file() and os.access(path, os.X_OK)
