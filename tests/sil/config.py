"""Every path and tool location the suite uses, in one place.

Build artifacts (ELF, A2L, DBC, pins.csv, ...) are expected under build/.
Any value can be overridden with an environment variable of the same name
prefixed SIL_ (for example SIL_ELF=/path/app.elf).

Reference: plans/20261224_222741_sil-pytest-suite-and-report.md
"""
from __future__ import annotations

import os
import shutil
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def _env_path(name: str, default: Path | str) -> Path:
    return Path(os.environ.get(f"SIL_{name}", str(default))).expanduser()


def _first(build: Path, pattern: str) -> Path:
    hits = sorted(build.glob(pattern))
    return hits[0] if hits else build / pattern


@dataclass(frozen=True)
class Config:
    root: Path = ROOT
    build: Path = field(default_factory=lambda: _env_path("BUILD", ROOT / "build"))

    # design and requirement sources
    @property
    def test_cases_csv(self) -> Path:
        return ROOT / "docs/design/test_cases.csv"

    @property
    def traceability_csv(self) -> Path:
        return ROOT / "docs/design/traceability.csv"

    @property
    def reqs(self) -> Path:
        return _env_path("REQS", ROOT / "reqs")

    # build artifacts
    @property
    def elf(self) -> Path:
        return _env_path("ELF", _first(self.build, "*.elf"))

    @property
    def a2l(self) -> Path:
        return _env_path("A2L", _first(self.build, "*.a2l"))

    @property
    def dbc(self) -> Path:
        return _env_path("DBC", _first(self.build, "*.dbc"))

    @property
    def pins_csv(self) -> Path:
        return _env_path("PINS", self.build / "pins.csv")

    @property
    def map_file(self) -> Path:
        return _env_path("MAP", _first(self.build, "*.map"))

    # outputs
    @property
    def out(self) -> Path:
        return _env_path("OUT", self.build / "report")

    @property
    def evidence(self) -> Path:
        return self.out / "evidence"

    # tools
    @property
    def qemu_sil(self) -> Path:
        return _env_path("QEMU_SIL", "/opt/e200_toolchain/bin/qemu-eabivle-sil")

    @property
    def qemu_system(self) -> Path:
        return _env_path(
            "QEMU_SYSTEM",
            shutil.which("qemu-system-e200")
            or "/opt/e200-toolchain/bin/qemu-system-e200",
        )

    @property
    def lldb(self) -> Path:
        return _env_path("LLDB", "/opt/e200-toolchain/bin/powerpc-unknown-eabi-lldb")

    @property
    def nm(self) -> Path:
        return _env_path("NM", "/opt/e200-toolchain/bin/powerpc-unknown-eabi-llvm-nm")

    @property
    def devkit_sil(self) -> Path:
        return _env_path("DEVKIT_SIL", shutil.which("devkit-mpc5744p-sil") or "devkit-mpc5744p-sil")

    @property
    def xcp_client(self) -> Path:
        return _env_path("XCP_CLIENT", shutil.which("xcp-client") or "/opt/xcp-tools/bin/xcp-client")

    @property
    def periscope(self) -> Path:
        return _env_path("PERISCOPE", "/projects/lldb-gui-rs/target/release/periscope")

    # CAN and XCP (docs/design SIL-14, SIL-15)
    can_interfaces: tuple[str, ...] = tuple(
        os.environ.get("SIL_CAN_IFACES", ",".join(f"vcan{i}" for i in range(10))).split(",")
    )
    xcp_cmd_id: int = int(os.environ.get("SIL_XCP_CMD_ID", "0x555"), 0)
    xcp_res_id: int = int(os.environ.get("SIL_XCP_RES_ID", "0x556"), 0)
    heartbeat_id: int = int(os.environ.get("SIL_HEARTBEAT_ID", "0x100"), 0)
    # 16 hex digits: when set, the machine runs sil-strict=on with this netlist
    map_hash: str = os.environ.get("SIL_MAP_HASH", "")
    gdb_base_port: int = int(os.environ.get("SIL_GDB_PORT", "1234"))

    # benchmark: virtual seconds per run
    benchmark_seconds: float = float(os.environ.get("SIL_BENCH_SECONDS", "60"))
    video_seconds: float = float(os.environ.get("SIL_VIDEO_SECONDS", "10"))


CFG = Config()
