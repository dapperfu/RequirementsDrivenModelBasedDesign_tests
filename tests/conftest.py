"""Fixtures shared by the SIL suite.

Missing build artifacts or tools skip the test and name what is missing;
the reason is kept in the evidence record so the report can list it.
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from sil import canbus, xcp_backends
from sil.config import CFG
from sil.evidence import Evidence
from sil.harness import Machine, tool_available


# ---------------------------------------------------------------- skips ---
def need_artifact(path: Path) -> Path:
    if not Path(path).is_file():
        pytest.skip(f"missing build artifact: {path}")
    return Path(path)


def need_tool(path: Path, what: str) -> Path:
    if not tool_available(Path(path)):
        pytest.skip(f"missing tool {what}: {path}")
    return Path(path)


@pytest.fixture(scope="session")
def elf() -> Path:
    return need_artifact(CFG.elf)


@pytest.fixture(scope="session")
def a2l_path() -> Path:
    return need_artifact(CFG.a2l)


@pytest.fixture(scope="session")
def a2l(a2l_path):
    import xcp_tools
    return xcp_tools.A2l.from_file(str(a2l_path))


@pytest.fixture(scope="session")
def dbc():
    import cantools
    return cantools.database.load_file(str(need_artifact(CFG.dbc)))


# ------------------------------------------------------------- evidence ---
@pytest.fixture(autouse=True)
def evidence(request) -> Evidence:
    ev = Evidence(request.node.nodeid, CFG.evidence)
    for m in request.node.iter_markers():
        if m.name in ("sil", "req", "pin") and m.args:
            ev.record["markers"].setdefault(m.name, []).extend(map(str, m.args))
    callspec = getattr(request.node, "callspec", None)
    if callspec:
        ev.record["params"] = {k: str(v) for k, v in callspec.params.items()}
    request.node._evidence = ev
    return ev


@pytest.hookimpl(wrapper=True)
def pytest_runtest_makereport(item, call):
    rep = yield
    ev: Evidence | None = getattr(item, "_evidence", None)
    if ev is None:
        return rep
    # the outcome is the worst phase: a setup skip or a call failure wins
    if rep.when == "call" or rep.outcome != "passed":
        outcome = "skipped" if rep.skipped else rep.outcome
        if hasattr(rep, "wasxfail"):
            outcome = "xfailed" if rep.skipped else "xpassed"
        longrepr = ""
        if rep.longrepr:
            longrepr = rep.longrepr[2] if isinstance(rep.longrepr, tuple) else str(rep.longrepr)
        prev = ev.record.get("outcome")
        if prev in (None, "passed"):
            backend = ev.record.get("params", {}).get("backend")
            if backend and item.get_closest_marker("xcp_backend"):
                ev.matrix(item.originalname, backend, outcome, longrepr.splitlines()[-1] if longrepr else "")
            ev.save(outcome, longrepr)
    return rep


# ------------------------------------------------------------------ CAN ---
@pytest.fixture
def can_lease():
    lease = canbus.Lease()
    yield lease
    lease.release()


@pytest.fixture
def can_iface(can_lease) -> str:
    return can_lease.iface


@pytest.fixture
def can_rec(can_iface, evidence):
    with canbus.Recorder(can_iface, evidence.dir / f"{can_iface}.log") as rec:
        yield rec
    for label, frames in rec.snippets():
        evidence.can(label, frames)
    evidence.metric("can_frames", len(rec.frames))


# -------------------------------------------------------------- machine ---
@pytest.fixture
def sil_machine(elf, can_lease, can_rec, evidence):
    """Factory: sil_machine(speed="max"|"wall", gdb=False, hold=False).

    Function scoped: every QEMU it starts is torn down with the test, so
    the only thing tests ever wait on is a free vcan interface.
    """
    can_iface = can_lease.iface
    need_tool(CFG.qemu_system, "qemu-system-e200")
    need_tool(CFG.qemu_sil, "qemu-eabivle-sil")
    started: list[Machine] = []

    def start(speed: str = "max", gdb: bool = False, hold: bool = False) -> Machine:
        # the vcan lease is exclusive, so its index makes the gdb port unique
        port = CFG.gdb_base_port + 10 * can_lease.index + len(started) if gdb else None
        m = Machine(elf, can_iface=can_iface, speed=speed, gdb_port=port, hold=hold).start()
        started.append(m)
        can_rec.mark("machine started")
        return m

    yield start
    for m in started:
        m.stop()
        if m.log.exists():
            evidence.note(f"qemu log tail: {m.log.read_text()[-800:]}")


@pytest.fixture
def machine(sil_machine):
    return sil_machine()


# ------------------------------------------------------------------ XCP ---
@pytest.fixture(params=xcp_backends.BACKENDS)
def backend(request) -> str:
    return request.param


@pytest.fixture
def xcp(backend, machine, can_iface, request):
    """A connected XCP master of the parametrized backend, on the SIL bus."""
    if backend == "xcp-client":
        need_tool(CFG.xcp_client, "xcp-client")
    a2l = CFG.a2l if CFG.a2l.is_file() else None
    b = xcp_backends.make(backend, xcp_backends.Target(can_iface, a2l=a2l))
    try:
        b.info = b.connect()
    except xcp_backends.Unsupported as e:
        pytest.skip(str(e))
    yield b
    b.close()


def call_or_na(fn, *args):
    """Run a backend operation; an unsupported one skips with 'n/a'."""
    try:
        return fn(*args)
    except xcp_backends.Unsupported as e:
        pytest.skip(f"n/a: {e}")


# --------------------------------------------------------------- report ---
def pytest_sessionfinish(session, exitstatus):
    if hasattr(session.config, "workerinput"):  # xdist worker
        return
    CFG.out.mkdir(parents=True, exist_ok=True)
    (CFG.out / "session.json").write_text(json.dumps(
        {"exitstatus": int(exitstatus), "args": session.config.invocation_params.args}))
    if session.config.getoption("--no-sil-report"):
        return
    subprocess.run([sys.executable, str(CFG.root / "tools/report.py")], check=False)


def pytest_collection_modifyitems(config, items):
    """Requirement verdicts read SIL evidence, so they run last."""
    items.sort(key=lambda it: it.nodeid.startswith("tests/test_requirements.py")
               or "test_requirements.py" in it.nodeid)


def pytest_addoption(parser):
    parser.addoption("--no-sil-report", action="store_true",
                     help="do not build build/report/index.html at the end")


@pytest.fixture
def master(machine, can_iface):
    """One XCP master (xcp_tools) for tests that are not tool comparisons."""
    b = xcp_backends.make("xcp_tools", xcp_backends.Target(can_iface))
    b.connect()
    yield b
    b.close()


@pytest.fixture
def sig(a2l, master):
    from sil.signals import Signals
    return Signals(a2l, master)


@pytest.fixture
def names():
    from sil.signals import names as _names
    return _names()
