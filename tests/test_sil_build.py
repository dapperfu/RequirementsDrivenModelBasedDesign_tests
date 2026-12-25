"""SIL-01, SIL-02, SIL-33: code generation provenance, reproducible build,
exported model interface. All read build/ only.
"""
from __future__ import annotations

import hashlib
import os
import re
import subprocess

import pytest

from conftest import need_artifact, need_tool
from sil.config import CFG


def sources():
    files = sorted(CFG.build.rglob("*.c")) + sorted(CFG.build.rglob("*.h"))
    if not files:
        pytest.skip(f"missing build artifact: generated sources under {CFG.build}")
    return files


@pytest.mark.sil("SIL-01")
def test_sil01_tlc_backend_provenance(evidence):
    files = sources()
    text = {f: f.read_text(errors="replace") for f in files}
    blob = "\n".join(text.values())
    assert "matlab.System" not in blob and "SystemObject" not in blob, "System Object backend"
    mains = [f.name for f, t in text.items() if re.search(r"^\s*int\s+main\s*\(", t, re.M)]
    evidence.metric("main_definitions", mains)
    assert len(mains) <= 1, f"duplicate main: {mains}"
    assert re.search(r"\bhal_\w+\s*\(", blob), "generated code does not call the HAL"
    tlc = sorted(CFG.build.rglob("*.tlc"))
    evidence.table("TLC files", ["file"], [[str(p.relative_to(CFG.build))] for p in tlc])


@pytest.mark.sil("SIL-02")
def test_sil02_reproducible_build(evidence, tmp_path):
    cmd = os.environ.get("SIL_BUILD_CMD")
    if not cmd:
        pytest.skip("set SIL_BUILD_CMD to the command that rebuilds build/*.elf")
    elf = need_artifact(CFG.elf)
    hashes = []
    for i in range(2):
        subprocess.run(cmd, shell=True, check=True, cwd=CFG.root)
        hashes.append(hashlib.sha256(elf.read_bytes()).hexdigest())
    evidence.table("ELF sha256", ["build", "sha256"], [[i + 1, h] for i, h in enumerate(hashes)])
    assert hashes[0] == hashes[1], "build not reproducible"


@pytest.mark.sil("SIL-33")
def test_sil33_a2l_matches_elf_symbols(elf, a2l, evidence):
    need_tool(CFG.nm, "llvm-nm")
    nm = subprocess.run([str(CFG.nm), "--defined-only", str(elf)], capture_output=True, text=True,
                        check=True).stdout
    syms = {p[2]: int(p[0], 16) for p in (ln.split() for ln in nm.splitlines()) if len(p) == 3}
    rows, bad = [], []
    for obj in list(a2l.measurements()) + list(a2l.characteristics()):
        addr = syms.get(obj["name"])
        ok = addr == obj["address"]
        rows.append([obj["name"], hex(obj["address"]), hex(addr) if addr else "missing", "ok" if ok else "MISMATCH"])
        if not ok:
            bad.append(obj["name"])
    evidence.table("A2L vs ELF", ["name", "A2L", "ELF", ""], rows)
    assert not bad, f"{len(bad)} A2L objects disagree with the ELF: {bad[:10]}"


@pytest.mark.sil("SIL-33")
def test_sil33_required_symbols_exported(a2l, names):
    want = set()
    for section in names.values():
        for v in section.values():
            vals = v.values() if isinstance(v, dict) else v if isinstance(v, list) else [v]
            want |= {x for x in vals if isinstance(x, str) and re.match(r"^[a-z][a-z0-9_]+$", x)
                     and "_" in x and not x.endswith(".c:1")}
    missing = sorted(n for n in want if n not in a2l)
    assert not missing, f"optimized away or not exported: {missing}"
