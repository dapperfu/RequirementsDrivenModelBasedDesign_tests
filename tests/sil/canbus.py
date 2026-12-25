"""vcanN allocation and CAN recording for test evidence.

Each pytest-xdist worker (or each test, when serial) takes its own vcanN so
runs do not see each other's traffic. A Recorder logs every frame on that
interface to a candump-style .log and keeps the first/last frames as the
"before" and "after" snippets for the report.
"""
from __future__ import annotations

import itertools
import os
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

import can

from .config import CFG

_counter = itertools.count()


def allocate_iface() -> str:
    worker = os.environ.get("PYTEST_XDIST_WORKER", "")
    idx = int(worker[2:]) if worker.startswith("gw") else next(_counter)
    return CFG.can_interfaces[idx % len(CFG.can_interfaces)]


def candump(msg: can.Message, t0: float, iface: str) -> str:
    ident = f"{msg.arbitration_id:08X}" if msg.is_extended_id else f"{msg.arbitration_id:03X}"
    return f"({msg.timestamp - t0:10.6f}) {iface} {ident}#{msg.data.hex().upper()}"


def as_dict(msg: can.Message, t0: float) -> dict:
    return {"t": round(msg.timestamp - t0, 6), "id": msg.arbitration_id,
            "ext": msg.is_extended_id, "dlc": msg.dlc, "data": msg.data.hex()}


@dataclass
class Recorder:
    iface: str
    log_path: Path
    frames: list[can.Message] = field(default_factory=list)
    marks: list[tuple[str, float]] = field(default_factory=list)

    def __enter__(self) -> "Recorder":
        self.bus = can.Bus(interface="socketcan", channel=self.iface, receive_own_messages=True)
        self.t0 = time.time()
        self._stop = threading.Event()
        self._thr = threading.Thread(target=self._run, daemon=True)
        self._thr.start()
        return self

    def _run(self) -> None:
        while not self._stop.is_set():
            msg = self.bus.recv(0.05)
            if msg is not None:
                self.frames.append(msg)

    def mark(self, label: str) -> None:
        """Split point between the 'before' and 'after' snippets."""
        self.marks.append((label, time.time()))

    def __exit__(self, *exc) -> None:
        self._stop.set()
        self._thr.join(1)
        self.bus.shutdown()
        self.log_path.write_text(
            "\n".join(candump(m, self.t0, self.iface) for m in self.frames) + "\n")

    def snippets(self, n: int = 12) -> list[tuple[str, list[dict]]]:
        split = self.marks[0][1] if self.marks else None
        before = [m for m in self.frames if split is None or m.timestamp < split]
        after = [m for m in self.frames if split is not None and m.timestamp >= split]
        out = [(f"{self.iface}: first frames (before test)", before[:n])]
        if after:
            out.append((f"{self.iface}: last frames (after test)", after[-n:]))
        elif len(before) > n:
            out.append((f"{self.iface}: last frames (after test)", before[-n:]))
        return [(label, [as_dict(m, self.t0) for m in msgs]) for label, msgs in out]

    def ids(self, arbitration_id: int) -> list[can.Message]:
        return [m for m in self.frames if m.arbitration_id == arbitration_id]
