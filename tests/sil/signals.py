"""Read and write A2L objects by the names in tests/data/signals.toml."""
from __future__ import annotations

import struct
import tomllib
from functools import cache
from pathlib import Path

import pytest

from .xcp_backends import Backend, decode

_FMT = {"UBYTE": "B", "SBYTE": "b", "UWORD": "H", "SWORD": "h", "ULONG": "I", "SLONG": "i",
        "FLOAT32_IEEE": "f", "FLOAT64_IEEE": "d"}


@cache
def names() -> dict:
    return tomllib.loads((Path(__file__).parents[1] / "data/signals.toml").read_text())


class Signals:
    def __init__(self, a2l, xcp: Backend) -> None:
        self.a2l, self.xcp = a2l, xcp
        self.be = bool(a2l.big_endian)

    def obj(self, name: str) -> dict:
        if name not in self.a2l:
            pytest.skip(f"A2L has no {name} (rename it in tests/data/signals.toml)")
        return self.a2l.get(name)

    def read(self, name: str) -> float:
        o = self.obj(name)
        return decode(o["datatype"], self.xcp.read(o["address"], o["length"]), self.be)

    def read_raw(self, name: str) -> bytes:
        o = self.obj(name)
        return self.xcp.read(o["address"], o["length"])

    def encode(self, name: str, value: float) -> bytes:
        o = self.obj(name)
        fmt = _FMT[o["datatype"]]
        v = value if fmt in "fd" else int(value)
        return struct.pack((">" if self.be else "<") + fmt, v)

    def write(self, name: str, value: float) -> None:
        self.xcp.write(self.obj(name)["address"], self.encode(name, value))
