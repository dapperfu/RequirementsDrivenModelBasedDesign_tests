"""Sample program state through the QEMU gdb stub with lldb in batch mode.

The lldb command file is generated: one `continue` plus one `expression`
per watched expression and per breakpoint hit. Values are parsed from
lldb's "(type) $N = value" lines.
"""
from __future__ import annotations

import re
import subprocess
import tempfile
from pathlib import Path

from .config import CFG

_VALUE = re.compile(r"^\([^)]*\) \$\d+ = (-?\w+)", re.M)


def script(elf: Path, port: int, breakpoint: str, exprs: list[str], hits: int) -> str:
    lines = [f"target create {elf}", f"gdb-remote localhost:{port}",
             f"breakpoint set --name {breakpoint}"]
    for _ in range(hits):
        lines.append("process continue")
        lines += [f"expression -f d -- {e}" for e in exprs]
    lines += ["process kill", "quit"]
    return "\n".join(lines) + "\n"


def sample(elf: Path, port: int, breakpoint: str, exprs: list[str], hits: int,
           timeout: float = 120.0) -> list[dict[str, int]]:
    """Run to `breakpoint` `hits` times; return one {expr: value} per hit."""
    cmds = Path(tempfile.mkstemp(suffix=".lldb")[1])
    cmds.write_text(script(elf, port, breakpoint, exprs, hits))
    res = subprocess.run([str(CFG.lldb), "--batch", "--source", str(cmds)],
                         capture_output=True, text=True, timeout=timeout)
    values = [int(v, 0) for v in _VALUE.findall(res.stdout)]
    if len(values) < len(exprs):
        raise RuntimeError(f"lldb returned no values:\n{res.stdout[-2000:]}\n{res.stderr[-1000:]}")
    n = len(exprs)
    return [dict(zip(exprs, values[i:i + n])) for i in range(0, len(values) - n + 1, n)]


def step_script(elf: Path, port: int, breakpoint: str, steps: int) -> str:
    """Commands for a step-through demo: break, then source-level steps."""
    lines = [f"target create {elf}", f"gdb-remote localhost:{port}",
             f"breakpoint set --name {breakpoint}", "process continue", "frame variable"]
    for _ in range(steps):
        lines += ["thread step-over", "frame variable"]
    return "\n".join(lines + ["process kill", "quit"]) + "\n"
