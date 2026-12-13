"""Results figures from the official CCAST experiment (job 815147).

Reads only the experiment's *_runs.csv. Throughput is successful decisions per
second, (accepted + rejected_conflict) / elapsed_seconds, so requests that gave
up after the retry limit are not counted as work done; gave-ups are shown
separately. Markers are medians of the 3 repeats; bars span min to max.
Usage: python make_results_figures.py <runs_csv> <out_dir>
"""
import csv
from collections import defaultdict
from pathlib import Path
from statistics import median
import sys

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.ticker import FuncFormatter

RUNS, OUT = Path(sys.argv[1]), Path(sys.argv[2])
OUT.mkdir(parents=True, exist_ok=True)

INK, GRID = "#000000", "#c9c9c9"
LINE = 0.8
CLIENTS = [1, 4, 8]
WORKLOADS = [("spread", "Spread workload (100 resources)"),
             ("concentrated", "Concentrated workload (3 resources)")]
# Distinct markers and line styles so the figure also reads in black and white.
STRATEGIES = [
    ("exclusion", "Exclusion constraint", "#2f5d8a", "o", "-"),
    ("locking", "Row locking (FOR UPDATE)", "#c46a1b", "s", "--"),
    ("serializable", "SERIALIZABLE + retries", "#555555", "^", ":"),
]

plt.rcParams.update({
    "font.family": "Arial", "font.size": 9,
    "axes.linewidth": LINE, "axes.edgecolor": INK, "xtick.major.width": LINE, "ytick.major.width": LINE,
    "savefig.dpi": 300, "savefig.bbox": "tight", "savefig.pad_inches": 0.06, "savefig.facecolor": "white",
})

runs = list(csv.DictReader(RUNS.open(encoding="utf-8")))
if len(runs) != 54 or any(int(r["requests"]) != 60000 for r in runs):
    sys.exit("Expected the official 54 runs of 60,000 requests each.")
if any(r["audit_passed"] != "True" or int(r["technical_errors"]) for r in runs):
    sys.exit("A run failed its audit or had technical errors; check the data before plotting.")

groups = defaultdict(list)
for r in runs:
    groups[(r["workload"], int(r["clients"]), r["strategy"])].append(r)


def successful_per_second(r):
    return (int(r["accepted"]) + int(r["rejected_conflict"])) / float(r["elapsed_seconds"])


def stats(workload, strategy, value):
    rows = []
    for clients in CLIENTS:
        values = [value(r) for r in groups[(workload, clients, strategy)]]
        rows.append((median(values), min(values), max(values)))
    return rows


def style_axis(ax, title):
    ax.set_title(title, fontsize=9.5, loc="left")
    ax.set_xticks(CLIENTS)
    ax.set_xlabel("Concurrent clients")
    ax.grid(axis="y", color=GRID, lw=0.5)
    ax.set_axisbelow(True)
    for side in ("top", "right"):
        ax.spines[side].set_visible(False)


def plot_lines(ax, workload, value, offsets=True):
    for i, (key, label, color, marker, dash) in enumerate(STRATEGIES):
        rows = stats(workload, key, value)
        shift = (i - 1) * 0.12 if offsets else 0  # small offset keeps range bars from overlapping
        xs = [c + shift for c in CLIENTS]
        mid = [m for m, _, _ in rows]
        err = [[m - lo for m, lo, _ in rows], [hi - m for m, _, hi in rows]]
        ax.errorbar(xs, mid, yerr=err, color=color, marker=marker, ls=dash, lw=1.1, ms=4.5,
                    capsize=2.5, elinewidth=LINE, label=label)


def save(fig, name):
    for ext in ("png", "pdf"):
        fig.savefig(OUT / f"{name}.{ext}")
    plt.close(fig)


thousands = FuncFormatter(lambda v, _: f"{v / 1000:g}k" if v else "0")

# ---------------------------------------------------------------- Throughput
fig, axes = plt.subplots(1, 2, figsize=(7.0, 3.0), sharey=True)
for ax, (workload, title) in zip(axes, WORKLOADS):
    plot_lines(ax, workload, successful_per_second)
    style_axis(ax, title)
    ax.yaxis.set_major_formatter(thousands)
axes[0].set_ylabel("Successful decisions per second")
axes[0].set_ylim(bottom=0)
axes[0].legend(frameon=False, fontsize=8, loc="upper left")
save(fig, "figure_results_throughput")

# ---------------------------------------------------------------- p95 latency
fig, axes = plt.subplots(1, 2, figsize=(7.0, 3.0), sharey=True)
for ax, (workload, title) in zip(axes, WORKLOADS):
    plot_lines(ax, workload, lambda r: float(r["latency_ms_p95"]))
    style_axis(ax, title)
    ax.set_yscale("log")
    ax.yaxis.set_major_formatter(FuncFormatter(lambda v, _: f"{v:g}"))
axes[0].set_ylabel("95th-percentile latency (ms, log scale)")
axes[0].legend(frameon=False, fontsize=8, loc="upper left")
save(fig, "figure_results_p95_latency")

# ---------------------------------------------------------------- Retries and gave-ups
# Every repeat is shown on its own bar, so the run-to-run spread stays visible.
fig, axes = plt.subplots(1, 2, figsize=(7.0, 2.9))
width = 0.22
fills = ["#ffffff", "#bdbdbd", "#555555"]
for ax, column, ylabel in ((axes[0], "retries", "Retries per run"),
                           (axes[1], "failed_retries_exhausted", "Requests that gave up per run")):
    for repeat in range(3):
        values = []
        for clients in CLIENTS:
            row = next(r for r in groups[("concentrated", clients, "serializable")] if int(r["repeat"]) == repeat)
            values.append(int(row[column]))
        xs = [i + (repeat - 1) * width for i in range(len(CLIENTS))]
        bars = ax.bar(xs, values, width, color=fills[repeat], edgecolor=INK, lw=LINE, label=f"Repeat {repeat + 1}")
        for bar, v in zip(bars, values):
            text = f"{v / 1000:.1f}k" if v >= 1000 else str(v)  # compact so neighbouring labels do not collide
            ax.text(bar.get_x() + bar.get_width() / 2, bar.get_height(), text, ha="center", va="bottom",
                    fontsize=6.5)
    ax.set_xticks(range(len(CLIENTS)), [str(c) for c in CLIENTS])
    ax.set_xlabel("Concurrent clients")
    ax.set_ylabel(ylabel)
    ax.yaxis.set_major_formatter(FuncFormatter(lambda v, _: f"{v:,.0f}"))
    ax.grid(axis="y", color=GRID, lw=0.5)
    ax.set_axisbelow(True)
    ax.margins(y=0.12)
    for side in ("top", "right"):
        ax.spines[side].set_visible(False)
axes[0].set_title("SERIALIZABLE, concentrated workload", fontsize=9.5, loc="left")
axes[0].legend(frameon=False, fontsize=8, loc="upper left")
fig.tight_layout(w_pad=2.5)
save(fig, "figure_results_serializable_retries")

print(f"Figures written to {OUT}")
