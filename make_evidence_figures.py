"""Correctness-check matrix for all three strategies from the official CCAST checks.

Reads only the strategy_checks JSON written by check_strategies.py in job 815147.
Usage: python make_evidence_figures.py <strategy_checks_json> <out_dir>
"""
import json
from pathlib import Path
import sys

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.patches import Rectangle

SOURCE, OUT = Path(sys.argv[1]), Path(sys.argv[2])
OUT.mkdir(parents=True, exist_ok=True)
checks = json.loads(SOURCE.read_text())

INK, GRID, HEADER, PASS_FILL, FAIL, NA = "#000000", "#c9c9c9", "#eef1f5", "#e3efe6", "#c00000", "#f4f4f4"
LINE = 0.8
plt.rcParams.update({"font.family": "Arial", "font.size": 9, "savefig.dpi": 300, "savefig.bbox": "tight",
                     "savefig.pad_inches": 0.06, "savefig.facecolor": "white"})

STRATEGIES = [("locking", "Row locking"), ("serializable", "SERIALIZABLE"), ("exclusion", "Exclusion")]
CASES = [
    ("identical", "Identical intervals, concurrent"),
    ("partial", "Partial overlap, concurrent"),
    ("adjacent", "Adjacent intervals, concurrent"),
    ("different_resources", "Different rooms, concurrent"),
    ("sequential", "Sequential conflict"),
    ("invalid_intervals", "Zero-length and reversed intervals"),
    ("unknown_resource", "Unknown resource"),
    ("retries_observed", "Serialization failures retried"),
    ("retry_limit_respected", "Gives up after 6 attempts"),
    ("independent_of_constraint", "Works without the constraint"),
    ("constraint_installed", "Constraint present"),
    ("direct_sql_overlap_blocked", "Direct SQL overlap blocked"),
]


def cell_text(result):
    if result is None:
        return "-", NA, INK
    if not result["passed"]:
        return "Fail", FAIL, "white"
    if "rounds" in result:
        text = f"{result['rounds_passed']}/{result['rounds']}"
        if result.get("retries"):
            text += f"  ({result['retries']} {'retry' if result['retries'] == 1 else 'retries'})"
        return text, PASS_FILL, INK
    return "Pass", PASS_FILL, INK


label_w, col_w, row_h = 4.2, 2.3, 0.42
width = label_w + col_w * len(STRATEGIES)
height = row_h * (len(CASES) + 1)
fig, ax = plt.subplots(figsize=(width * 0.95, height * 0.95))
ax.set_xlim(-0.02, width + 0.02)  # small margin so the outer border is not clipped
ax.set_ylim(-0.02, height + 0.02)
ax.axis("off")

top = height
ax.add_patch(Rectangle((0, top - row_h), width, row_h, fc=HEADER, ec=INK, lw=LINE))
ax.text(0.12, top - row_h / 2, "Check", va="center", weight="bold")
for i, (key, label) in enumerate(STRATEGIES):
    x = label_w + i * col_w
    status = checks["strategies"][key]["status"]
    ax.text(x + col_w / 2, top - row_h / 2, label, ha="center", va="center", weight="bold")
for r, (case, label) in enumerate(CASES, start=1):
    y = top - row_h * (r + 1)
    ax.text(0.12, y + row_h / 2, label, va="center")
    for i, (key, _) in enumerate(STRATEGIES):
        text, fill, color = cell_text(checks["strategies"][key]["cases"].get(case))
        x = label_w + i * col_w
        ax.add_patch(Rectangle((x, y), col_w, row_h, fc=fill, ec=GRID, lw=0.5))
        ax.text(x + col_w / 2, y + row_h / 2, text, ha="center", va="center", color=color, fontsize=8.6)
    ax.plot([0, width], [y, y], color=GRID, lw=0.5)
ax.add_patch(Rectangle((0, 0), width, height, fc="none", ec=INK, lw=LINE))
ax.plot([label_w, label_w], [0, height], color=INK, lw=LINE)

statuses = {key: checks["strategies"][key]["status"] for key, _ in STRATEGIES}
ax.text(0, -0.3, f"Overall: {checks['status']}.  Concurrent cases run {checks['rounds_per_pair_case']} rounds of two "
        "simultaneous clients; '-' means the check does not apply to that strategy.", va="top", fontsize=8.2)
for ext in ("png", "pdf"):
    fig.savefig(OUT / f"figure_ccast_strategy_checks.{ext}")
print("statuses:", statuses)
