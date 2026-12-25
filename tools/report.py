#!/usr/bin/env python3
"""Build build/report/index.html from the evidence records the suite wrote.

Sections: summary, environment, SIL cases, requirements, pins, tool
comparison tables (XCP bindings, benchmark speeds), missing artifacts and
tools, then per-test evidence (screenshots, videos, plots, tables, CAN
snippets). pytest-html (build/report/pytest.html) is linked, not replaced.

Usage: tools/report.py [EVIDENCE_DIR] [OUT_HTML]
"""
from __future__ import annotations

import collections
import html
import json
import re
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))
from sil import catalog  # noqa: E402
from sil.config import CFG  # noqa: E402

RANK = {"failed": 4, "error": 4, "xpassed": 3, "skipped": 2, "xfailed": 1, "passed": 0}
COLOR = {"passed": "#1a7f37", "failed": "#cf222e", "error": "#cf222e", "skipped": "#9a6700",
         "xfailed": "#6e7781", "xpassed": "#8250df", "not run": "#6e7781"}
e = html.escape


def badge(outcome: str, text: str | None = None) -> str:
    return f'<span class="b" style="background:{COLOR.get(outcome, "#6e7781")}">{e(text or outcome)}</span>'


def worst(outcomes) -> str:
    outcomes = list(outcomes)
    return max(outcomes, key=lambda o: RANK.get(o, 2)) if outcomes else "not run"


def load(evidence: Path) -> list[dict]:
    recs = []
    for p in sorted(evidence.glob("*/record.json")):
        r = json.loads(p.read_text())
        r["_dir"] = p.parent.name
        recs.append(r)
    return recs


def table(header, rows, cls="") -> str:
    h = "".join(f"<th>{e(str(x))}</th>" for x in header)
    body = "".join("<tr>" + "".join(f"<td>{c if str(c).startswith('<span') else e(str(c))}</td>" for c in r) + "</tr>"
                   for r in rows)
    return f'<table class="{cls}"><thead><tr>{h}</tr></thead><tbody>{body}</tbody></table>'


def skip_reason(r: dict) -> str:
    m = re.search(r"(missing [^\n']+|n/a: [^\n']+|A2L has no [^\n']+)", r.get("longrepr", ""))
    return m.group(1) if m else ""


def environment() -> list[list[str]]:
    def run(*a):
        try:
            return subprocess.run(a, capture_output=True, text=True, timeout=10).stdout.strip()
        except Exception:
            return ""
    rows = [["commit", run("git", "-C", str(ROOT), "rev-parse", "--short=12", "HEAD")],
            ["generated", time.strftime("%Y-%m-%d %H:%M:%S")]]
    for name in ("elf", "a2l", "dbc", "pins_csv"):
        p = getattr(CFG, name)
        rows.append([name, f"{p} ({'present' if Path(p).is_file() else 'MISSING'})"])
    for name in ("qemu_system", "qemu_sil", "devkit_sil", "xcp_client", "periscope", "lldb"):
        p = Path(getattr(CFG, name))
        rows.append([name, f"{p} ({'present' if p.is_file() else 'MISSING'})"])
    try:
        import pyxcp, xcp_tools  # noqa: E401
        rows += [["pyxcp", pyxcp.__version__], ["xcp_tools", getattr(xcp_tools, "__version__", "?")]]
    except Exception as ex:
        rows.append(["python XCP", str(ex)])
    return rows


def matrices(recs) -> str:
    groups: dict[str, dict] = collections.defaultdict(lambda: {"cells": {}, "tools": [], "checks": []})
    for r in recs:
        group = r["nodeid"].split("::")[0].rsplit("/", 1)[-1].removesuffix(".py")
        for c in r.get("matrix", []):
            g = groups[group]
            if c["tool"] not in g["tools"]:
                g["tools"].append(c["tool"])
            if c["check"] not in g["checks"]:
                g["checks"].append(c["check"])
            g["cells"].setdefault((c["check"], c["tool"]), []).append(c)
    out = []
    for name, g in groups.items():
        rows = []
        for chk in g["checks"]:
            row = [chk]
            for tool in g["tools"]:
                cells = g["cells"].get((chk, tool), [])
                if not cells:
                    row.append(badge("not run", "—"))
                    continue
                o = worst(c["outcome"] for c in cells)
                txt = cells[-1]["detail"] if o == "passed" and cells[-1]["detail"] else o
                if o == "skipped" and "n/a" in cells[-1]["detail"]:
                    o, txt = "xfailed", "n/a"
                row.append(badge(o, txt[:40]))
            rows.append(row)
        score = []
        for tool in g["tools"]:
            cells = [c for (chk, t), cs in g["cells"].items() if t == tool for c in cs]
            ok = sum(c["outcome"] == "passed" for c in cells)
            score.append(f"{ok}/{len(cells)}")
        rows.append(["passed (total)"] + score)
        title = {"test_sil_xcp": "XCP checks × binding", "test_benchmark": "Benchmark: all out vs wall clock"}.get(name, name)
        out.append(f"<h3>{e(title)}</h3>" + table(["check"] + g["tools"], rows, "matrix"))
    return "".join(out) or "<p>No tool comparison results yet.</p>"


def evidence_block(r: dict) -> str:
    d = f"evidence/{r['_dir']}"
    parts = [f'<details id="{e(r["_dir"])}"><summary>{badge(r.get("outcome", "?"))} <code>{e(r["nodeid"])}</code></summary>']
    if r.get("outcome") in ("failed", "error") and r.get("longrepr"):
        parts.append(f"<pre class='fail'>{e(r['longrepr'][-1500:])}</pre>")
    elif r.get("outcome") == "skipped":
        parts.append(f"<p class='skip'>{e(skip_reason(r) or r.get('longrepr', '')[-300:])}</p>")
    for t in r.get("tables", []):
        parts.append(f"<h4>{e(t['title'])}</h4>" + table(t["header"], t["rows"]))
    if r.get("metrics"):
        parts.append(table(["metric", "value"], [[k, json.dumps(v, default=str)[:200]] for k, v in r["metrics"].items()]))
    for img in r.get("images", []):
        parts.append(f'<figure><a href="{d}/{img["file"]}"><img loading="lazy" src="{d}/{img["file"]}"></a>'
                     f'<figcaption>{e(img["caption"])}</figcaption></figure>')
    for v in r.get("videos", []):
        parts.append(f'<figure><video controls preload="none" src="{d}/{v["file"]}"></video>'
                     f'<figcaption>{e(v["caption"])}</figcaption></figure>')
    for c in r.get("can", []):
        lines = "\n".join(f"({f['t']:10.6f}) {f['id']:03X}#{f['data'].upper()}  [{f['dlc']}]" for f in c["frames"])
        parts.append(f"<h4>{e(c['label'])}</h4><pre class='can'>{e(lines) or '(no frames)'}</pre>")
    for n in r.get("notes", []):
        parts.append(f"<pre class='note'>{e(n)}</pre>")
    return "".join(parts) + "</details>"


CSS = """body{font:14px/1.45 system-ui,sans-serif;margin:0 auto;max-width:1200px;padding:24px;color:#1f2328}
h1{font-size:24px}h2{border-bottom:1px solid #d0d7de;padding-bottom:4px;margin-top:36px}
table{border-collapse:collapse;margin:8px 0;font-size:13px}td,th{border:1px solid #d0d7de;padding:3px 8px;text-align:left;vertical-align:top}
th{background:#f6f8fa}.matrix td{text-align:center}.b{color:#fff;border-radius:10px;padding:1px 8px;font-size:12px;white-space:nowrap}
img{max-width:100%;border:1px solid #d0d7de}video{max-width:100%}figure{margin:10px 0}figcaption{color:#57606a;font-size:12px}
pre{background:#f6f8fa;padding:8px;overflow:auto;font-size:12px}.fail{background:#ffebe9}.skip{color:#9a6700}
details{border:1px solid #d0d7de;border-radius:6px;padding:6px 10px;margin:6px 0}summary{cursor:pointer}
.kpi{display:inline-block;margin-right:24px;font-size:28px}.kpi small{display:block;font-size:12px;color:#57606a}"""


def build(evidence: Path, out: Path) -> Path:
    recs = load(evidence)
    by_case: dict[str, list[str]] = collections.defaultdict(list)
    by_req: dict[str, str] = {}
    by_pin: dict[str, list[dict]] = collections.defaultdict(list)
    for r in recs:
        for c in r.get("markers", {}).get("sil", []):
            by_case[c].append(r.get("outcome", "?"))
        for u in r.get("markers", {}).get("req", []):
            by_req[u] = r.get("outcome", "?")
        pins_here = set(r.get("markers", {}).get("pin", []))
        m = re.search(r"test_pin_function\[([^\]]+)\]", r["nodeid"])
        if m:  # a pin test that skipped in setup has no pin marker yet
            pins_here.add(m.group(1))
        for p in pins_here:
            by_pin[p].append(r)
    counts = collections.Counter(r.get("outcome", "?") for r in recs)
    kpis = "".join(f'<div class="kpi" style="color:{COLOR.get(k, "#000")}">{v}<small>{k}</small></div>'
                   for k, v in sorted(counts.items(), key=lambda kv: -RANK.get(kv[0], 0)))

    cases = catalog.sil_cases()
    case_rows = [[c, cases[c].title, " ".join(cases[c].requirements), badge(worst(by_case.get(c, []))),
                  len(by_case.get(c, []))] for c in cases]
    reqs = catalog.requirements()
    req_rows = [[u, reqs[u].document, reqs[u].title, ", ".join(sorted(catalog.sil_cases_for(u))) or "—",
                 badge(by_req.get(u, "not run"))] for u in sorted(reqs)]
    pin_rows = []
    for p in catalog.pins():
        rs = by_pin.get(p.function, [])
        o = worst(r.get("outcome", "?") for r in rs)
        why = next((skip_reason(r) for r in rs if r.get("outcome") == "skipped"), "")
        pin_rows.append([p.function, p.connector, p.pad, p.mux, p.direction, badge(o), why])
    reasons = collections.Counter(skip_reason(r) for r in recs if r.get("outcome") == "skipped" and skip_reason(r))

    order = sorted(recs, key=lambda r: (-RANK.get(r.get("outcome"), 0), r["nodeid"]))
    with_media = [r for r in order if r.get("images") or r.get("videos") or r.get("can") or r.get("outcome") == "failed"]
    rest = [r for r in order if r not in with_media]
    doc = f"""<!DOCTYPE html><html><head><meta charset="utf-8"><title>DEVKIT-MPC5744P SIL report</title>
<style>{CSS}</style></head><body>
<h1>DEVKIT-MPC5744P SIL verification report</h1>
<p>Design baseline: docs/design (Rev 0.2), requirements: reqs/. Raw pytest output:
<a href="pytest.html">pytest.html</a>. Evidence folder: <code>evidence/</code>.</p>
{kpis}
<h2>Environment</h2>{table(["item", "value"], environment())}
<h2>SIL cases</h2>{table(["case", "title", "design reqs", "outcome", "tests"], case_rows)}
<h2>Tool comparison</h2>{matrices(recs)}
<h2>Pins (qemu-sil)</h2>{table(["function", "connector", "pad", "mux", "dir", "outcome", "reason"], pin_rows)}
<h2>Requirements</h2>{table(["UID", "document", "title", "SIL cases", "verdict"], req_rows)}
<h2>Why tests skipped</h2>{table(["reason", "tests"], reasons.most_common()) if reasons else "<p>None.</p>"}
<h2>Evidence: screenshots, plots, CAN, failures</h2>{"".join(evidence_block(r) for r in with_media) or "<p>None yet.</p>"}
<h2>Other tests</h2>{"".join(evidence_block(r) for r in rest)}
</body></html>"""
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(doc)
    return out


if __name__ == "__main__":
    ev = Path(sys.argv[1]) if len(sys.argv) > 1 else CFG.evidence
    dest = Path(sys.argv[2]) if len(sys.argv) > 2 else CFG.out / "index.html"
    print(build(ev, dest))
