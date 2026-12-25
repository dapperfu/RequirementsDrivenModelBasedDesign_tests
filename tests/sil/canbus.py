"""vcanN allocation and CAN recording for test evidence.

Each test leases its own vcanN from a file-locked pool so runs do not see
each other's traffic. A Recorder logs every frame on that
interface to a candump-style .log and keeps the first/last frames as the
"before" and "after" snippets for the report.
"""
from __future__ import annotations

import fcntl
import os
import tempfile
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

import can

from .config import CFG

LOCK_DIR = Path(os.environ.get("SIL_LOCK_DIR", Path(tempfile.gettempdir()) / "sil-vcan-locks"))


class Lease:
    """Exclusive use of one vcanN, held by an flock until release().

    The vcan pool is the only shared resource: any number of tests (and
    xdist workers) run at once, and a test waits only while every
    interface is taken.
    """

    def __init__(self, timeout: float = 3600.0) -> None:
        LOCK_DIR.mkdir(parents=True, exist_ok=True)
        deadline = time.monotonic() + timeout
        while True:
            for idx, iface in enumerate(CFG.can_interfaces):
                fd = os.open(LOCK_DIR / f"{iface}.lock", os.O_CREAT | os.O_RDWR, 0o644)
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    os.close(fd)
                    continue
                self.iface, self.index, self._fd = iface, idx, fd
                return
            if time.monotonic() > deadline:
                raise TimeoutError("no free vcan interface")
            time.sleep(0.2)

    def release(self) -> None:
        if self._fd is not None:
            fcntl.flock(self._fd, fcntl.LOCK_UN)
            os.close(self._fd)
            self._fd = None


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
