"""One interface over the three XCP masters the suite compares.

    xcp_tools  : pyo3 binding of xcp-tools-rs (Client.socketcan)
    pyxcp      : pyxcp.master.Master on SocketCAN
    xcp-client : the xcp-tools CLI, run headless from a generated session TOML

Every backend implements connect/status/read/write/daq/disconnect.
An operation a backend cannot do raises Unsupported, which the report
shows as "n/a" in the tool comparison table, not as a failure.
"""
from __future__ import annotations

import struct
import subprocess
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

from .config import CFG

BACKENDS = ("xcp_tools", "pyxcp", "xcp-client")


class Unsupported(Exception):
    pass


BOOT_S = 3.0  # how long a freshly started target may take to answer CONNECT


def boot_retry(connect):
    """Repeat CONNECT until the slave answers or BOOT_S passes.

    The machine fixtures connect within ~50 ms of QEMU start; the firmware's
    XCP server comes up later. ASAM XCP leaves CONNECT repetition to the
    master, and none of the three masters repeats it on its own.
    """
    def wrapper(self) -> dict:
        end = time.monotonic() + BOOT_S
        while True:
            try:
                return connect(self)
            except Exception:
                if time.monotonic() >= end:
                    raise
                self.close()
                time.sleep(0.1)
    return wrapper


@dataclass
class Target:
    iface: str
    cmd_id: int = CFG.xcp_cmd_id
    res_id: int = CFG.xcp_res_id
    a2l: Path | None = None


class Backend:
    name = "?"

    def __init__(self, target: Target) -> None:
        self.t = target

    def connect(self) -> dict: ...
    def status(self) -> int: ...
    def read(self, addr: int, length: int) -> bytes: ...
    def write(self, addr: int, data: bytes) -> None: ...
    def disconnect(self) -> None: ...

    def daq(self, signals: list[tuple[int, int, int]], seconds: float) -> list[tuple[int, float | None, bytes]]:
        """signals: (address, size, event channel). Returns (index, ts, raw)."""
        raise Unsupported(f"{self.name}: DAQ by address is not wired in tests/sil/xcp_backends.py")

    def close(self) -> None:
        try:
            self.disconnect()
        except Exception:
            pass


class XcpToolsBackend(Backend):
    name = "xcp_tools"

    @boot_retry
    def connect(self) -> dict:
        import xcp_tools
        self.c = xcp_tools.Client.socketcan(self.t.iface, tx_id=self.t.cmd_id, rx_id=self.t.res_id)
        return dict(self.c.connect()) if not isinstance(self.c.connect, dict) else {}

    def status(self) -> int:
        return self.c.get_status()[0]

    def read(self, addr: int, length: int) -> bytes:
        return bytes(self.c.read_memory(addr, length))

    def write(self, addr: int, data: bytes) -> None:
        self.c.write_memory(addr, data)

    def daq(self, signals, seconds):
        self.c.start_daq([(a, s, e, 1) for a, s, e in signals])
        out, end = [], time.monotonic() + seconds
        while time.monotonic() < end:
            out += [(i, ts, bytes(b)) for i, ts, b in self.c.poll_daq(0.1)]
        self.c.stop_daq()
        return out

    def disconnect(self) -> None:
        self.c.disconnect()


class PyxcpBackend(Backend):
    name = "pyxcp"

    @boot_retry
    def connect(self) -> dict:
        from pyxcp.config import create_application_from_config
        from pyxcp.master import Master
        app = create_application_from_config({"Transport": {"CAN": {
            "interface": "socketcan", "channel": self.t.iface,
            "can_id_master": self.t.cmd_id, "can_id_slave": self.t.res_id,
            "max_dlc_required": True, "fd": False}}})
        self.m = Master("can", config=app)
        self.m.__enter__()  # opens the CAN transport
        res = self.m.connect()
        self.m.getCommModeInfo()  # push() needs the block-mode limits
        return {"max_cto": res.maxCto, "max_dto": res.maxDto,
                "protocol": res.protocolLayerVersion, "transport": res.transportLayerVersion}

    def status(self) -> int:
        st = self.m.getStatus().sessionStatus
        return int(st) if isinstance(st, int) else int(getattr(st, "value", 0))

    def read(self, addr: int, length: int) -> bytes:
        self.m.setMta(addr)
        return bytes(self.m.upload(length))

    def write(self, addr: int, data: bytes) -> None:
        self.m.push(addr, 0, data)

    def disconnect(self) -> None:
        self.m.disconnect()
        self.m.__exit__(None, None, None)


class XcpClientBackend(Backend):
    """xcp-client is session-driven: connect/write/DAQ only, by A2L name."""
    name = "xcp-client"

    def _run(self, body: str, seconds: float = 1.0) -> subprocess.CompletedProcess:
        d = Path(tempfile.mkdtemp(prefix="xcpc-"))
        cfg = d / "session.toml"
        a2l = f'a2l = "{self.t.a2l}"\n' if self.t.a2l else ""
        cfg.write_text(
            f'headless = true\n[connection]\ntransport = "socketcan"\ntarget = "{self.t.iface}"\n'
            f"{a2l}connect = true\n{body}\n[stop]\nafter_s = {seconds}\n")
        argv = [str(CFG.xcp_client), "--config", str(cfg), "--headless",
                "--cto-id", hex(self.t.cmd_id), "--dto-id", hex(self.t.res_id)]
        self._dir = d
        return subprocess.run(argv, capture_output=True, text=True, timeout=seconds + 30)

    @boot_retry
    def connect(self) -> dict:
        res = self._run("", 0.5)
        if res.returncode == 1:
            raise ConnectionError(res.stdout + res.stderr)
        if res.returncode:
            raise RuntimeError(f"xcp-client exit {res.returncode}: {res.stderr}")
        return {"log": res.stdout[-500:]}

    def status(self) -> int:
        raise Unsupported("xcp-client has no GET_STATUS command line")

    def read(self, addr: int, length: int) -> bytes:
        raise Unsupported("xcp-client reads by DAQ, not by address")

    def write_name(self, name: str, value: float) -> None:
        res = self._run(f'[[write]]\nname = "{name}"\nvalue = {value}\n', 0.5)
        if res.returncode:
            raise RuntimeError(res.stdout + res.stderr)

    def write(self, addr: int, data: bytes) -> None:
        raise Unsupported("xcp-client writes by A2L name; use write_name")

    def record(self, names: list[str], seconds: float) -> Path:
        """DAQ to MDF4 by name; returns the .mf4 path."""
        sig = ", ".join(f'"{n}"' for n in names)
        body = f'[measure]\nstart = true\nsignals = [{sig}]\n[record]\nfile = "rec.mf4"\n'
        res = self._run(body, seconds)
        if res.returncode:
            raise RuntimeError(res.stdout + res.stderr)
        return self._dir / "rec.mf4"

    def disconnect(self) -> None:
        pass


def make(name: str, target: Target) -> Backend:
    return {"xcp_tools": XcpToolsBackend, "pyxcp": PyxcpBackend,
            "xcp-client": XcpClientBackend}[name](target)


def decode(datatype: str, raw: bytes, big_endian: bool) -> float:
    fmt = {"UBYTE": "B", "SBYTE": "b", "UWORD": "H", "SWORD": "h", "ULONG": "I",
           "SLONG": "i", "FLOAT32_IEEE": "f", "FLOAT64_IEEE": "d", "A_UINT64": "Q"}[datatype]
    return struct.unpack((">" if big_endian else "<") + fmt, raw[: struct.calcsize(fmt)])[0]
