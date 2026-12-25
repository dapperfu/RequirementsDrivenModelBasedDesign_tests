"""Timing diagrams and statistics from raw samples.

Inputs are plain data (edge lists, sample lists), so the same plots serve
SIL pin captures, XCP DAQ streams and debugger samples.
"""
from __future__ import annotations

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import numpy as np  # noqa: E402


def digital(edges: dict[str, list[tuple[float, float]]], title: str, t_max: float | None = None):
    """Stacked logic-analyzer view of pin edges [(t, level), ...]."""
    names = list(edges)
    fig, axes = plt.subplots(len(names), 1, sharex=True, figsize=(11, 0.7 * len(names) + 1.2),
                             squeeze=False)
    for ax, name in zip(axes[:, 0], names):
        e = edges[name]
        if e:
            t = [x for x, _ in e] + [t_max or e[-1][0]]
            v = [y for _, y in e] + [e[-1][1]]
            ax.step(t, v, where="post", lw=1.2)
        ax.set_ylabel(name, rotation=0, ha="right", va="center", fontsize=8)
        ax.set_yticks([])
        ax.spines[["top", "right"]].set_visible(False)
    axes[-1, 0].set_xlabel("virtual time [s]")
    fig.suptitle(title)
    return fig


def series(samples: dict[str, tuple[list[float], list[float]]], title: str, ylabel: str = ""):
    """Line plot of named (t, value) series, e.g. XCP DAQ or debugger samples."""
    fig, ax = plt.subplots(figsize=(11, 4))
    for name, (t, v) in samples.items():
        ax.plot(t, v, marker=".", ms=3, lw=1, label=name)
    ax.set_xlabel("time [s]")
    ax.set_ylabel(ylabel)
    ax.legend(fontsize=8)
    ax.grid(alpha=0.3)
    ax.set_title(title)
    return fig


def jitter(release_times: list[float], nominal: float) -> dict[str, float]:
    """Release jitter against an absolute schedule t0 + k*nominal (SIL-20)."""
    t = np.asarray(release_times)
    k = np.round((t - t[0]) / nominal)
    err = (t - t[0]) - k * nominal
    return {"n": int(len(t)), "mean_s": float(err.mean()), "max_abs_s": float(np.abs(err).max()),
            "std_s": float(err.std()), "drift_s": float(err[-1])}


def jitter_hist(errs: dict[str, list[float]], title: str):
    fig, ax = plt.subplots(figsize=(8, 3.5))
    for name, e in errs.items():
        ax.hist(np.asarray(e) * 1e6, bins=40, alpha=0.6, label=name)
    ax.set_xlabel("release error [µs]")
    ax.set_ylabel("count")
    ax.legend(fontsize=8)
    ax.set_title(title)
    return fig


def close(fig) -> None:
    plt.close(fig)
