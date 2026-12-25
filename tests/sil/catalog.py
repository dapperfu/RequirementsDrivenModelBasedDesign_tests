"""Read the design and requirement data that drives test generation.

Sources: docs/design/test_cases.csv, docs/design/traceability.csv,
reqs/**/*.sdoc and pins.csv. Tests are parametrized from this data, so
adding a row adds a test.
"""
from __future__ import annotations

import csv
import re
from dataclasses import dataclass, field
from functools import cache
from pathlib import Path

from .config import CFG

DESIGN_TAG = re.compile(r"\b(?:ARCH|IO|XCP|RT|ALG|RGB|SAFE)-\d{3}\b")


@dataclass(frozen=True)
class SilCase:
    id: str
    requirements: tuple[str, ...]
    title: str
    procedure: str
    acceptance: str


@dataclass
class Requirement:
    uid: str
    title: str
    document: str
    statement: str = ""
    tags: set[str] = field(default_factory=set)
    parents: set[str] = field(default_factory=set)
    children: set[str] = field(default_factory=set)


@dataclass(frozen=True)
class Pin:
    function: str
    connector: str
    pad: str
    mux: str
    direction: str
    default: str

    @property
    def kind(self) -> str:
        """PWM, CAP, COMPARE, TRACE, GPIO, ADC, UART, CAN or GND."""
        return re.sub(r"\d+$", "", self.function.split("_")[0])


@cache
def sil_cases() -> dict[str, SilCase]:
    with open(CFG.test_cases_csv, newline="") as f:
        return {
            r["ID"]: SilCase(r["ID"], tuple(r["Requirements"].split()), r["Title"],
                             r["Procedure"], r["Acceptance"])
            for r in csv.DictReader(f)
        }


@cache
def design_trace() -> dict[str, tuple[str, ...]]:
    """Design ID (ARCH-001, ...) -> SIL case IDs."""
    with open(CFG.traceability_csv, newline="") as f:
        return {r["Requirement"]: tuple(r["SIL cases"].split(";")) for r in csv.DictReader(f)}


def _parse_sdoc(path: Path) -> list[Requirement]:
    reqs: list[Requirement] = []
    cur: Requirement | None = None
    block: str | None = None
    for line in path.read_text().splitlines():
        if line.startswith("[REQUIREMENT]"):
            cur = Requirement("", "", path.stem)
            reqs.append(cur)
            continue
        if cur is None:
            continue
        if block:
            if line.startswith("<<<"):
                block = None
            else:
                if block == "STATEMENT" and line.strip() and not cur.statement:
                    cur.statement = line.strip()
                cur.tags |= set(DESIGN_TAG.findall(line))
            continue
        if line.startswith("UID:"):
            cur.uid = line.split(":", 1)[1].strip()
        elif line.startswith("TITLE:"):
            cur.title = line.split(":", 1)[1].strip()
        elif line.rstrip().endswith(">>>"):
            block = line.split(":", 1)[0]
        elif line.strip().startswith("VALUE:"):
            cur.parents.add(line.split(":", 1)[1].strip())
    return [r for r in reqs if r.uid]


@cache
def requirements() -> dict[str, Requirement]:
    reqs = {r.uid: r for p in sorted(CFG.reqs.glob("*/*.sdoc")) for r in _parse_sdoc(p)}
    for r in reqs.values():
        for p in r.parents:
            if p in reqs:
                reqs[p].children.add(r.uid)
    return reqs


def sil_cases_for(uid: str, _seen: frozenset[str] = frozenset()) -> set[str]:
    """SIL cases verifying a requirement: via its design tags, else via children."""
    reqs = requirements()
    req = reqs[uid]
    cases = {c for t in req.tags for c in design_trace().get(t, ())}
    for child in req.children - _seen:
        cases |= sil_cases_for(child, _seen | {uid})
    if not cases:
        # derived (SSS, IRS, TP) and test-description (TD) items point at
        # the requirements they refine or verify through Parent relations
        for parent in req.parents - _seen:
            if parent in reqs:
                cases |= {c for t in reqs[parent].tags for c in design_trace().get(t, ())}
                cases |= sil_cases_for(parent, _seen | {uid} | req.parents) if not cases else set()
    return cases


@cache
def pins() -> tuple[Pin, ...]:
    path = CFG.pins_csv
    if not path.exists():  # design copy, until build/ provides one
        path = CFG.reqs / "docs/design/pins.csv"
    with open(path, newline="") as f:
        return tuple(Pin(**r) for r in csv.DictReader(f))


# Loopback pairs defined by the design (SIL-07, SIL-09, SIL-12, SIL-13).
LOOPBACKS: tuple[tuple[str, str], ...] = (
    ("GPIO_OUT0", "GPIO_IN0"), ("GPIO_OUT1", "GPIO_IN1"),
    ("GPIO_OUT2", "GPIO_IN2"), ("GPIO_OUT3", "GPIO_IN3"),
    ("PWM0", "CAP0"), ("PWM1", "CAP1"),
    ("UART_TX", "UART_RX"),
)


# Board parts that are not on the J headers (DEVKIT-MPC5744P netlist names).
PARTS = {"SW1": "net:PB_SW1", "SW2": "net:PB_SW2", "LED_R": "net:LED_RED",
         "LED_G": "net:LED_GREEN", "LED_B": "net:LED_BLUE", "POT": "net:ADC1_AN6"}


def board_name(function: str) -> str:
    """qemu-sil id for a logical function: pad:<pad> from pins.csv, else a
    board part net (SW1 -> net:PB_SW1)."""
    for p in pins():
        if p.function == function and p.pad != "GND":
            return f"pad:{p.pad}"
    if function in PARTS:
        return PARTS[function]
    raise KeyError(f"{function} is neither in pins.csv nor a known board part")
