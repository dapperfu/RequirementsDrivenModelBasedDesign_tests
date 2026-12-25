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
        machine = "devkit-mpc5744p,sil=sil,sil-strict=on"
        argv = [str(CFG.qemu_system), "-display", "none", "-nodefaults",
                "-icount", f"shift=4,sleep={sleep}",
                "-chardev", f"socket,id=sil,path={self.sil_sock},server=on,wait=off",
                "-qmp", f"unix:{self.qmp_sock},server=on,wait=off",
                "-kernel", str(self.elf)]
        if self.can_iface:
            machine += ",canbus0=canbus0"
            argv += ["-object", "can-bus,id=canbus0",
                     "-object", f"can-host-socketcan,id=canhost0,if={self.can_iface},canbus=canbus0"]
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


@dataclass
class SilCtl:
    sock: Path
    qmp_sock: Path | None = None

    @staticmethod
    def name(pin: str) -> str:
        """Function name (PWM0) -> bridge name (J1-5); bridge names pass through."""
        from .catalog import board_name
        return pin if pin[:1] == "J" and "-" in pin or ":" in pin else board_name(pin)

    def run(self, *args: str, timeout: float = 120.0) -> str:
        argv = [str(CFG.qemu_sil), "--socket", str(self.sock)]
        if self.qmp_sock:
            argv += ["--qmp", str(self.qmp_sock)]
        argv += list(args)
        res = subprocess.run(argv, capture_output=True, text=True, timeout=timeout)
        if res.returncode:
            raise HarnessError(f"{' '.join(args)}: {res.stderr.strip() or res.stdout.strip()}")
        return res.stdout

    def info(self) -> str:
        return self.run("info")

    def pins(self) -> list[str]:
        return [ln.split()[0] for ln in self.run("pin", "list").splitlines() if ln.strip()]

    def get(self, pin: str) -> str:
        return self.run("pin", "get", self.name(pin)).strip().split()[-1]

    def set(self, pin: str, state: str | int) -> None:
        self.run("pin", "set", self.name(pin), str(state))

    def release(self, pin: str) -> None:
        self.run("pin", "release", self.name(pin))

    def analog(self, pin: str, volts: float) -> None:
        self.run("analog", "set", self.name(pin), f"{volts:.6f}")

    def fault(self, pin: str, kind: str, at: str = "0s", duration: str = "10ms") -> None:
        self.run("fault", "inject", "--type", kind, "--at", at, "--duration", duration, self.name(pin))

    def pwm(self, pin: str, hz: float, duty_pct: float = 50, duration: str = "1s") -> None:
        self.run("generate", "pwm", "--frequency", f"{hz}Hz", "--duty", f"{duty_pct}%",
                 "--duration", duration, self.name(pin), timeout=600)

    def drive(self, events: list[tuple[float, str, float]], kind: str = "digital",
              tail: str = "0ms") -> None:
        """Play (time s, pin, value) events in virtual time through `replay`.

        A CSV trace and its channel map are generated: one column per pin.
        """
        pins = sorted({p for _, p, _ in events})
        d = Path(tempfile.mkdtemp(prefix="drive-"))
        rows: dict[float, dict[str, float]] = {}
        for t, p, v in sorted(events):
            rows.setdefault(t, {})[p] = v
        with open(d / "trace.csv", "w", newline="") as f:
            w = csv.writer(f)
            w.writerow(["time_s"] + pins)
            for t, vals in rows.items():
                w.writerow([f"{t:.9f}"] + [vals.get(p, "") for p in pins])
        chans = "".join(f"  - source: {p}\n    pin: {self.name(p)}\n    kind: {kind}\n    missing: hold\n"
                        for p in pins)
        (d / "map.yaml").write_text(
            f"time_column: time_s\ntime_unit: s\ninterpolation: zoh\nrelease_at_end: false\nchannels:\n{chans}")
        self.run("replay", "--map", str(d / "map.yaml"), "--tail", tail, str(d / "trace.csv"), timeout=900)

    def replay_capture(self, capture: "Capture", src: str, dst: str) -> None:
        """Harness loopback: play the edges recorded on src onto dst."""
        t0 = capture.edges[src][0][0] if capture.edges.get(src) else 0.0
        self.drive([(t - t0, dst, v) for t, v in capture.edges.get(src, [])])

    def capture(self, out: Path, pins: list[str] | None = None, duration: str = "1s",
                lockstep: bool = True) -> "Capture":
        args = ["capture", "--output", str(out), "--duration", duration]
        args += ["--pins", ",".join(map(self.name, pins))] if pins else ["--all-pins"]
        if lockstep:
            args.append("--lockstep")
        self.run(*args, timeout=600)
        cap = Capture.load(out)
        for fn in pins or []:  # look up by the names the test asked for
            if fn not in cap.edges and self.name(fn) in cap.edges:
                cap.edges[fn] = cap.edges[self.name(fn)]
        return cap

    def measure(self, capture: Path, pin: str) -> str:
        return self.run("measure", "pin", "--pin", self.name(pin), str(capture))


@dataclass
class Capture:
    """Edges per pin from a one-row-per-change CSV capture (time in s)."""
    path: Path
    edges: dict[str, list[tuple[float, float]]]

    @classmethod
    def load(cls, path: Path) -> "Capture":
        edges: dict[str, list[tuple[float, float]]] = {}
        with open(path, newline="") as f:
            rows = csv.DictReader(f)
            tcol = rows.fieldnames[0]
            last: dict[str, str] = {}
            for row in rows:
                t = float(row[tcol])
                for pin, val in row.items():
                    if pin == tcol or val in ("", None) or last.get(pin) == val:
                        continue
                    last[pin] = val
                    edges.setdefault(pin, []).append((t, float(val)))
        return cls(Path(path), edges)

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
