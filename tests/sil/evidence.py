"""Per-test evidence records that tools/report.py turns into HTML.

Each test owns build/report/evidence/<test id>/ holding record.json plus
any images, videos, plots and CAN logs. Mechanism only: what to record is
up to the tests.
"""
from __future__ import annotations

import json
import re
import shutil
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


def safe_name(nodeid: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]+", "_", nodeid).strip("_")[:150]


@dataclass
class Evidence:
    nodeid: str
    root: Path
    record: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.dir = self.root / safe_name(self.nodeid)
        self.dir.mkdir(parents=True, exist_ok=True)
        self.record = {
            "nodeid": self.nodeid,
            "started": time.time(),
            "markers": {},
            "images": [],
            "videos": [],
            "tables": [],
            "can": [],
            "metrics": {},
            "matrix": [],
            "notes": [],
        }

    # -- adders ------------------------------------------------------------
    def _adopt(self, path: Path) -> str:
        path = Path(path)
        dest = self.dir / path.name
        if path.resolve() != dest.resolve():
            shutil.copy2(path, dest)
        return dest.name

    def image(self, path: Path, caption: str) -> None:
        self.record["images"].append({"file": self._adopt(path), "caption": caption})

    def video(self, path: Path, caption: str) -> None:
        self.record["videos"].append({"file": self._adopt(path), "caption": caption})

    def figure(self, fig, name: str, caption: str) -> Path:
        path = self.dir / f"{name}.png"
        fig.savefig(path, dpi=110, bbox_inches="tight")
        self.record["images"].append({"file": path.name, "caption": caption})
        return path

    def table(self, title: str, header: list[str], rows: list[list[Any]]) -> None:
        self.record["tables"].append({"title": title, "header": header, "rows": rows})

    def can(self, label: str, frames: list[dict]) -> None:
        self.record["can"].append({"label": label, "frames": frames})

    def metric(self, key: str, value: Any) -> None:
        self.record["metrics"][key] = value

    def matrix(self, check: str, tool: str, outcome: str, detail: str = "") -> None:
        """One cell of a tool comparison table (check x tool)."""
        self.record["matrix"].append(
            {"check": check, "tool": tool, "outcome": outcome, "detail": detail}
        )

    def note(self, text: str) -> None:
        self.record["notes"].append(text)

    def save(self, outcome: str, longrepr: str = "") -> None:
        self.record["outcome"] = outcome
        self.record["longrepr"] = longrepr[-4000:]
        self.record["finished"] = time.time()
        (self.dir / "record.json").write_text(json.dumps(self.record, indent=1, default=str))
