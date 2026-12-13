"""Assignment 10 figures for the PostgreSQL reservation project.

Figure 1 follows the course's UML-style ER and relational model notation.
Figure 2 uses the course's two-column schedule notation.
Figures 2 and 3 read their outcomes from the saved JSON evidence files.
Usage: python make_figures.py <results_dir> <out_dir>
"""
from datetime import datetime
import json
from pathlib import Path
import sys

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.patches import Patch, Rectangle

RESULTS, OUT = Path(sys.argv[1]), Path(sys.argv[2])
OUT.mkdir(parents=True, exist_ok=True)

INK, GRID = "#000000", "#c9c9c9"
HEADER = "#eef1f5"
T1_FILL, T2_FILL = "#a9c4e4", "#f4c99a"
FAIL = "#c00000"
LINE = 0.8

plt.rcParams.update({
    "font.family": "Arial", "font.size": 9,
    "savefig.dpi": 300, "savefig.bbox": "tight", "savefig.pad_inches": 0.06, "savefig.facecolor": "white",
})


def save(fig, name):
    for ext in ("png", "pdf"):
        fig.savefig(OUT / f"{name}.{ext}")
    plt.close(fig)


def connector(ax, points, arrow=False):
    xs, ys = zip(*points)
    if arrow:
        ax.plot(xs[:-1], ys[:-1], color=INK, lw=LINE, solid_joinstyle="miter", zorder=2)
        ax.annotate("", xy=points[-1], xytext=points[-2],
                    arrowprops=dict(arrowstyle="-|>,head_width=0.16,head_length=0.32", color=INK, lw=LINE,
                                    shrinkA=0, shrinkB=0))
    else:
        ax.plot(xs, ys, color=INK, lw=LINE, solid_joinstyle="miter", zorder=2)


# ---------------------------------------------------------------- Figure 1
def er_box(ax, x, top, w, title, attributes, body):
    title_h = 3.0
    ax.add_patch(Rectangle((x, top - title_h), w, title_h, fc=HEADER, ec=INK, lw=LINE))
    ax.add_patch(Rectangle((x, top - title_h - body), w, body, fc="white", ec=INK, lw=LINE))
    ax.text(x + 0.8, top - title_h / 2, title, va="center", fontsize=9.5)
    for i, attribute in enumerate(attributes):
        ax.text(x + 0.8, top - title_h - 1.5 - i * 2.2, attribute, va="center", fontsize=8.8)


def relation_box(ax, x, top, w, title, rows):
    title_h, row_h, key_w = 3.0, 2.2, 5.0
    body = row_h * len(rows) + 1.0
    ax.add_patch(Rectangle((x, top - title_h), w, title_h, fc=HEADER, ec=INK, lw=LINE))
    ax.add_patch(Rectangle((x, top - title_h - body), w, body, fc="white", ec=INK, lw=LINE))
    ax.plot([x + key_w] * 2, [top - title_h, top - title_h - body], color=INK, lw=LINE)
    ax.text(x + 0.8, top - title_h / 2, title, va="center", fontsize=9.5)
    positions = {}
    for i, (key, name) in enumerate(rows):
        y = top - title_h - 1.6 - i * row_h
        ax.text(x + 0.8, y, key, va="center", fontsize=8.8)
        ax.text(x + key_w + 0.8, y, name, va="center", fontsize=8.8)
        positions[name] = y
    return positions


def association(ax, x1, x2, y, label, left, right):
    ax.plot([x1, x2], [y, y], color=INK, lw=LINE)
    ax.text((x1 + x2) / 2, y + 0.45, label, ha="center", va="bottom", fontsize=8.8)
    ax.text(x1 + 0.5, y - 0.45, left, ha="left", va="top", fontsize=8.8)
    ax.text(x2 - 0.5, y - 0.45, right, ha="right", va="top", fontsize=8.8)


def figure1():
    fig, ax = plt.subplots(figsize=(7.4, 4.0))
    ax.set_xlim(0, 74); ax.set_ylim(9.5, 49.5); ax.axis("off")

    ax.text(1, 48.6, "(a) ER Model", fontsize=10.5, weight="bold", va="center")
    er_box(ax, 2, 45.5, 17, "User", ["username {CK}"], 8.0)
    er_box(ax, 29, 45.5, 16, "Reservation", ["start_time", "end_time", "created_at"], 8.0)
    er_box(ax, 55, 45.5, 17, "Resource", ["resource_name {CK}"], 8.0)
    association(ax, 19, 29, 39.0, "makes", "1..1", "0..*")
    association(ax, 45, 55, 39.0, "is_for", "0..*", "1..1")

    ax.text(1, 30.2, "(b) Relational Model", fontsize=10.5, weight="bold", va="center")
    users = relation_box(ax, 2, 27.5, 20, "users", [("PK", "user_id"), ("", "username")])
    resources = relation_box(ax, 52, 27.5, 20, "resources", [("PK", "resource_id"), ("", "resource_name")])
    reservations = relation_box(ax, 27, 27.5, 20, "reservations", [
        ("PK", "reservation_id"), ("FK1", "user_id"), ("FK2", "resource_id"),
        ("", "start_time"), ("", "end_time"), ("", "created_at")])
    connector(ax, [(27, reservations["user_id"]), (24.5, reservations["user_id"]),
                   (24.5, users["user_id"]), (22, users["user_id"])], arrow=True)
    connector(ax, [(47, reservations["resource_id"]), (49.5, reservations["resource_id"]),
                   (49.5, resources["resource_id"]), (52, resources["resource_id"])], arrow=True)
    save(fig, "figure1_er_and_schema")


# ---------------------------------------------------------------- Figure 2
def schedule(ax, title, rows, result, wait=None, failed=False):
    """Draw a two-column schedule; time runs from the top row downward."""
    ax.set_xlim(0, 10); ax.set_ylim(0, 10.6); ax.axis("off")
    left, right, top, bottom, header = 0.1, 9.9, 9.75, 1.45, 0.72
    middle = (left + right) / 2
    ax.text(left, 10.3, title, fontsize=10, weight="bold", va="center")
    ax.add_patch(Rectangle((left, top - header), right - left, header, fc=HEADER, ec=INK, lw=LINE))
    ax.add_patch(Rectangle((left, bottom), right - left, top - header - bottom, fc="white", ec=INK, lw=LINE))
    ax.plot([middle, middle], [bottom, top], color=INK, lw=LINE)
    ax.text(left + 0.2, top - header / 2, "T1 (alice)", va="center", fontsize=9)
    ax.text(middle + 0.2, top - header / 2, "T2 (bob)", va="center", fontsize=9)

    row_h = (top - header - bottom) / len(rows)
    y_of = lambda index: top - header - row_h * (index + 0.5)
    for i, (first, second) in enumerate(rows):
        if i:
            ax.plot([left, right], [top - header - row_h * i] * 2, color=GRID, lw=0.5, zorder=1)
        if first:
            ax.text(left + 0.2, y_of(i), first, va="center", fontsize=8.6)
        if second:
            ax.text(middle + 0.2, y_of(i), second, va="center", fontsize=8.6)
    if wait:
        x = middle + 0.55
        ax.annotate("", xy=(x, y_of(wait[1]) - row_h * 0.32), xytext=(x, y_of(wait[0]) + row_h * 0.32),
                    arrowprops=dict(arrowstyle="-|>,head_width=0.14,head_length=0.28", color=INK, lw=LINE,
                                    linestyle=(0, (3, 2)), shrinkA=0, shrinkB=0))
        ax.text(x + 0.3, (y_of(wait[0]) + y_of(wait[1])) / 2, "waits for lock", va="center",
                fontsize=8.4, style="italic")
    ax.add_patch(Rectangle((left, 0.1), right - left, 1.0, fc="white", ec=FAIL if failed else INK,
                           lw=1.1 if failed else LINE))
    ax.text(middle, 0.6, result, ha="center", va="center", fontsize=8.4, linespacing=1.25,
            color=FAIL if failed else INK)


def figure2(db, lock):
    concurrent = db["concurrent"]["requests"]
    bob_id, alice_id = concurrent["bob"]["reservation_id"], concurrent["alice"]["reservation_id"]
    assert bob_id < alice_id, "The drawn insert order must match the logged reservation ids."
    case = lock["cases"]["identical"]
    requests = case["requests"]
    blocked = case["lock_wait_observation"]["blocking_pids"]
    assert blocked[str(requests["bob"]["backend_pid"])] == [requests["alice"]["backend_pid"]]
    assert requests["alice"]["status"] == "accepted" and requests["bob"]["status"] == "rejected_conflict"
    accepted = requests["alice"]["reservation_id"]
    pairs = db["concurrent"]["overlap_pairs"]

    fig, axes = plt.subplots(1, 2, figsize=(7.4, 4.1))
    schedule(axes[0], "(a) No locking", [
        ("Read(overlaps) = none", ""),
        ("", "Read(overlaps) = none"),
        ("", f"Insert(id {bob_id})"),
        (f"Insert(id {alice_id})", ""),
        ("", "Commit"),
        ("Commit", ""),
    ], f"{len(db['concurrent']['committed_reservations'])} committed rows, {len(pairs)} overlapping pair\n"
       f"(ids {pairs[0][0]} and {pairs[0][1]}): double booking", failed=True)
    schedule(axes[1], "(b) Write lock on the resource row", [
        ("Write_lock(room)", ""),
        ("", "Write_lock(room)"),
        ("Read(overlaps) = none", ""),
        (f"Insert(id {accepted})", ""),
        ("Commit; Unlock(room)", ""),
        ("", "Lock granted"),
        ("", f"Read(overlaps) = id {accepted}"),
        ("", "Reject; Unlock(room)"),
    ], f"{len(case['committed_reservations'])} committed row, {len(case['overlap_pairs'])} overlapping pairs\n"
       "T2 rejected", wait=(2, 4))
    fig.tight_layout(w_pad=1.4)
    save(fig, "figure2_race_vs_lock")


# ---------------------------------------------------------------- Figure 3
def figure3(db, lock):
    parse = datetime.fromisoformat
    base = parse("2030-01-01T10:00:00+00:00")
    hours = lambda text: 10 + (parse(text) - base).total_seconds() / 3600
    default = {"start_time": db["start_time"], "end_time": db["end_time"]}
    rows = []

    def add(label, requests, pairs):
        items = [(who, hours((r.get("request") or default)["start_time"]),
                  hours((r.get("request") or default)["end_time"]), r["status"])
                 for who, r in sorted(requests.items())]
        accepted = sum(item[3] == "accepted" for item in items)
        rows.append((label, items, pairs, accepted, len(items) - accepted))

    add("Unprotected, sequential", db["sequential"]["requests"], len(db["sequential"]["overlap_pairs"]))
    add("Unprotected, concurrent", db["concurrent"]["requests"], len(db["concurrent"]["overlap_pairs"]))
    cases = lock["cases"]
    for key, label in (("identical", "Locked, identical"), ("partial", "Locked, partial overlap"),
                       ("adjacent", "Locked, adjacent"), ("different_resources", "Locked, different rooms")):
        add(label, cases[key]["requests"], len(cases[key]["overlap_pairs"]))
    python_ok = all(r["status"] == "rejected_invalid_time" for r in cases["invalid_times"]["requests"].values())
    check_ok = all(a["passed"] and a["sqlstate"] == "23514" for a in cases["database_constraint"]["attempts"])
    assert python_ok and check_ok

    fig, ax = plt.subplots(figsize=(7.4, 4.7))
    count = len(rows)
    right = 15.3
    ax.set_xlim(7.35, right + 0.05); ax.set_ylim(-1.2, count + 0.62); ax.axis("off")
    columns = ((12.72, "Accepted"), (13.42, "Rejected"), (14.12, "Overlaps"), (14.85, "Result"))

    ax.add_patch(Rectangle((7.4, count), right - 7.4, 0.55, fc=HEADER, ec=INK, lw=LINE))
    ax.add_patch(Rectangle((7.4, 0), right - 7.4, count, fc="white", ec=INK, lw=LINE))
    ax.text(7.5, count + 0.275, "Test", va="center", fontsize=8.8)
    ax.text(11.0, count + 0.275, "Requested interval", ha="center", va="center", fontsize=8.8)
    for x, heading in columns:
        ax.text(x, count + 0.275, heading, ha="center", va="center", fontsize=8.2)
    for x in (9.75, 12.35):
        ax.plot([x, x], [0, count + 0.55], color=INK, lw=LINE)
    for hour in (10, 10.5, 11, 11.5, 12):
        ax.plot([hour, hour], [0, count], color=GRID, lw=0.5, zorder=1)
        ax.text(hour, -0.1, f"{int(hour)}:{'30' if hour % 1 else '00'}", ha="center", va="top", fontsize=8)

    bar = 0.3
    for i, (label, items, pairs, accepted, rejected) in enumerate(rows):
        center = count - i - 0.5
        if i:
            ax.plot([7.4, right], [count - i] * 2, color=GRID, lw=0.5, zorder=1)
        ax.text(7.5, center, label, va="center", fontsize=8.6)
        for j, (who, start, end, status) in enumerate(items):
            y = center + (0.19 if j == 0 else -0.19) - bar / 2
            fill = T1_FILL if who == "alice" else T2_FILL
            if status == "accepted":
                ax.add_patch(Rectangle((start, y), end - start, bar, fc=fill, ec=INK, lw=0.7, zorder=3))
            else:
                ax.add_patch(Rectangle((start, y), end - start, bar, fc="white", ec=INK, lw=0.7,
                                       hatch="////", zorder=3))
        if pairs:
            ax.add_patch(Rectangle((9.97, center - 0.43), 1.06, 0.86, fc="none", ec=FAIL, lw=1.3, zorder=4))
        values = (accepted, rejected, pairs, "Fail" if pairs else "Pass")
        for (x, _), value in zip(columns, values):
            bad = pairs and value in (pairs, "Fail")
            ax.text(x, center, str(value), ha="center", va="center", fontsize=8.8,
                    color=FAIL if bad else INK)

    handles = [Patch(fc=T1_FILL, ec=INK, lw=0.7, label="T1 (alice) committed"),
               Patch(fc=T2_FILL, ec=INK, lw=0.7, label="T2 (bob) committed"),
               Patch(fc="white", ec=INK, lw=0.7, hatch="////", label="Rejected"),
               Patch(fc="none", ec=FAIL, lw=1.3, label="Overlap")]
    ax.legend(handles=handles, ncol=4, loc="center", bbox_to_anchor=((7.4 + right) / 2, -0.66),
              bbox_transform=ax.transData, frameon=False, fontsize=8.2, handlelength=1.7, columnspacing=1.5)
    ax.text((7.4 + right) / 2, -1.08, "Invalid intervals (zero-length and reversed) were rejected by Python (2/2) "
            "and by the CHECK constraint (2/2).", ha="center", va="center", fontsize=8)
    save(fig, "figure3_correctness_checks")


DB_FILE = next(p.name for p in RESULTS.glob("double_booking_*.json"))
LOCK_FILE = next(p.name for p in RESULTS.glob("locking_checks_*.json"))
db = json.loads((RESULTS / DB_FILE).read_text())
lock = json.loads((RESULTS / LOCK_FILE).read_text())
assert db["status"] == "race_reproduced" and lock["status"] == "all_checks_passed"
figure1()
figure2(db, lock)
figure3(db, lock)
print("done:", DB_FILE, LOCK_FILE)
