"""Headless screens for GUI evidence: Xvfb, tiling, screenshots, videos.

A Screen owns one Xvfb display. Tools started with Screen.launch() get
tiled left/right so two of them are visible side by side in every
screenshot. Screenshots use ImageMagick `import`, videos use ffmpeg x11grab.
"""
from __future__ import annotations

import os
import shutil
import signal
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path

WIDTH, HEIGHT = 1920, 1080


def available() -> list[str]:
    """Missing programs needed for GUI evidence (empty list = all present)."""
    return [p for p in ("Xvfb", "import", "ffmpeg", "xdotool") if not shutil.which(p)]


@dataclass
class Screen:
    display: int = 90 + int(os.environ.get("PYTEST_XDIST_WORKER", "gw0")[2:] or 0)
    procs: list[subprocess.Popen] = field(default_factory=list)

    @property
    def env(self) -> dict[str, str]:
        return {**os.environ, "DISPLAY": f":{self.display}"}

    def __enter__(self) -> "Screen":
        self.xvfb = subprocess.Popen(
            ["Xvfb", f":{self.display}", "-screen", "0", f"{WIDTH}x{HEIGHT}x24", "-nolisten", "tcp"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        for _ in range(100):
            if Path(f"/tmp/.X11-unix/X{self.display}").exists():
                break
            time.sleep(0.05)
        return self

    def __exit__(self, *exc) -> None:
        # tools run in their own process group: devkit-sil's QEMU child
        # would otherwise outlive it and keep answering on the vcan
        for p in self.procs:
            if p.poll() is None:
                os.killpg(p.pid, signal.SIGTERM)
        for p in self.procs:
            try:
                p.wait(5)
            except subprocess.TimeoutExpired:
                os.killpg(p.pid, signal.SIGKILL)
        self.xvfb.terminate()
        self.xvfb.wait(5)

    def launch(self, argv: list[str], log: Path, wait_title: str | None = None,
               timeout: float = 20.0) -> subprocess.Popen:
        p = subprocess.Popen(argv, env=self.env, stdout=log.open("w"), stderr=subprocess.STDOUT,
                             start_new_session=True)
        self.procs.append(p)
        if wait_title:
            self.wait_window(wait_title, timeout)
        return p

    def windows(self, title: str) -> list[str]:
        res = subprocess.run(["xdotool", "search", "--onlyvisible", "--name", title],
                             env=self.env, capture_output=True, text=True)
        return res.stdout.split()

    def wait_window(self, title: str, timeout: float) -> str:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if w := self.windows(title):
                return w[0]
            time.sleep(0.2)
        raise TimeoutError(f"no window named {title!r} on :{self.display}")

    def tile(self, titles: list[str]) -> None:
        """Place windows side by side in equal columns."""
        width = WIDTH // max(1, len(titles))
        for i, title in enumerate(titles):
            for w in self.windows(title)[:1]:
                subprocess.run(["xdotool", "windowsize", w, str(width), str(HEIGHT),
                                "windowmove", w, str(i * width), "0"], env=self.env)

    def key(self, title: str, keys: str) -> None:
        w = self.wait_window(title, 5)
        subprocess.run(["xdotool", "windowactivate", "--sync", w, "key", keys], env=self.env)

    def screenshot(self, out: Path) -> Path:
        subprocess.run(["import", "-display", f":{self.display}", "-window", "root", str(out)],
                       check=True, env=self.env)
        return out

    def record(self, out: Path, seconds: float, fps: int = 15) -> subprocess.Popen:
        """Start a screen recording; wait() on the result to finish it."""
        return subprocess.Popen(
            ["ffmpeg", "-loglevel", "error", "-y", "-f", "x11grab", "-video_size",
             f"{WIDTH}x{HEIGHT}", "-framerate", str(fps), "-i", f":{self.display}",
             "-t", str(seconds), "-c:v", "libvpx-vp9", "-b:v", "1M", str(out)],
            env=self.env)
