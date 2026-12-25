"""Every SIL case in docs/design/test_cases.csv has at least one test."""
from __future__ import annotations

import pytest

from sil import catalog


def collected_sil_ids(session) -> set[str]:
    return {m.args[0] for item in session.items for m in item.iter_markers("sil") if m.args}


def test_every_sil_case_has_a_test(request, evidence):
    have = collected_sil_ids(request.session)
    if len(have) < 2:
        pytest.skip("run the full suite to check coverage")
    want = set(catalog.sil_cases())
    evidence.table("SIL coverage", ["case", "title", "tested"],
                   [[c, catalog.sil_cases()[c].title, c in have] for c in sorted(want)])
    assert want <= have, f"SIL cases without a test: {sorted(want - have)}"
