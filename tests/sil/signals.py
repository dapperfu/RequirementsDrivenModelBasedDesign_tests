"""Read and write A2L objects by the names in tests/data/signals.toml."""
from __future__ import annotations

import re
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
        """A2L object by name. `base[i]` names element i of a 1-D array object,
        unless the A2L itself has an object spelled that way."""
        if name in self.a2l:
            return self.a2l.get(name)
        m = re.fullmatch(r"(.+)\[(\d+)\]", name)
        if m and m[1] in self.a2l:
            o = dict(self.a2l.get(m[1]))
            dims, i = o.get("dims") or [], int(m[2])
            if len(dims) != 1 or i >= dims[0]:
                pytest.fail(f"{name}: {m[1]} has dims {dims}")
            size = o["length"] // dims[0]
            o.update(name=name, address=o["address"] + i * size, length=size, dims=[])
            return o
        pytest.skip(f"A2L has no {name} (rename it in tests/data/signals.toml)")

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
