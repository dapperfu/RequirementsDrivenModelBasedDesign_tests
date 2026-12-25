"""One test per requirement UID in reqs/**/*.sdoc.

A requirement's verdict comes from the SIL cases traced to it (design
tag -> traceability.csv, else children/parents): it passes when every
traced SIL test passed, fails when one failed, and skips naming the cases
that did not run. These tests read the evidence the SIL tests wrote, so
conftest orders them last; with xdist run them as a second pass
(make requirements).
"""
from __future__ import annotations

import json
from collections import defaultdict

import pytest

from sil import catalog
from sil.config import CFG

REQS = catalog.requirements()


def sil_outcomes() -> dict[str, list[str]]:
    out: dict[str, list[str]] = defaultdict(list)
    for rec in CFG.evidence.glob("*/record.json"):
        r = json.loads(rec.read_text())
        for case in r.get("markers", {}).get("sil", []):
            out[case].append(r.get("outcome", "unknown"))
    return out


@pytest.mark.parametrize("uid", sorted(REQS), ids=sorted(REQS))
def test_requirement(uid, evidence, request):
    req = REQS[uid]
    request.node.add_marker(pytest.mark.req(uid))
    evidence.record["markers"]["req"] = [uid]
    cases = sorted(catalog.sil_cases_for(uid))
    outcomes = sil_outcomes()
    rows = [[c, catalog.sil_cases()[c].title, ", ".join(sorted(set(outcomes.get(c, ["not run"]))))]
            for c in cases]
    evidence.table(f"{uid}: {req.title}", ["SIL case", "title", "outcome"], rows)
    evidence.metric("document", req.document)
    evidence.metric("statement", req.statement)
    assert cases, f"{uid} traces to no SIL case"
    failed = [c for c in cases if "failed" in outcomes.get(c, [])]
    assert not failed, f"{uid} verified by failing SIL cases: {failed}"
    open_ = [c for c in cases if not outcomes.get(c) or set(outcomes[c]) - {"passed"}]
    if open_:
        pytest.skip(f"{uid}: SIL cases not passed yet: {', '.join(open_)}")
