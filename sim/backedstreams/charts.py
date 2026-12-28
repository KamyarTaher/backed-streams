"""Five static charts. Colours are the validated light palette; text never wears a series colour."""

from __future__ import annotations

import pathlib

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

BLUE, ORANGE = "#257de0", "#f47230"
INK, MUTED, GRID, SURFACE = "#191919", "#666666", "#e4e4e4", "#ffffff"
GREY_DARK, GREY_LIGHT = "#a9a9a9", "#e6e6e6"

plt.rcParams.update(
    {
        "font.family": "sans-serif",
        "font.sans-serif": ["DejaVu Sans"],
        "font.size": 11,
        "text.color": INK,
        "axes.labelcolor": MUTED,
        "xtick.color": MUTED,
        "ytick.color": MUTED,
        "axes.edgecolor": GRID,
        "axes.facecolor": SURFACE,
        "figure.facecolor": SURFACE,
        "axes.spines.top": False,
        "axes.spines.right": False,
        "axes.spines.left": False,
        "axes.grid.axis": "y",
        "grid.color": GRID,
        "grid.linewidth": 1,
        "axes.axisbelow": True,
        "xtick.major.size": 0,
        "ytick.major.size": 0,
        "lines.solid_capstyle": "round",
        "lines.solid_joinstyle": "round",
    }
)


def _frame(fig, title: str, subtitle: str, note: str = "") -> None:
    fig.text(0.02, 0.975, title, fontsize=15, fontweight="bold", va="top")
    fig.text(0.02, 0.915, subtitle, fontsize=11, color=MUTED, va="top")
    if note:
        fig.text(0.02, 0.015, note, fontsize=9, color=MUTED, va="bottom")


def _save(fig, path: pathlib.Path) -> None:
    fig.savefig(path, dpi=170)
    plt.close(fig)


def gap(t: dict[str, np.ndarray], path: pathlib.Path) -> None:
    """The part of the block reward that burns today, and what open streams borrow from it."""
    fig, ax = plt.subplots(figsize=(10, 4.9))
    fig.subplots_adjust(left=0.06, right=0.98, top=0.74, bottom=0.17)
    x, lent, burned = t["quarter"], 100 * t["open"], 100 * t["burned"]
    ax.fill_between(x, 0, lent, color=BLUE, linewidth=0)
    ax.fill_between(x, lent, lent + burned, color=GREY_LIGHT, linewidth=0)
    ax.plot(x, lent + burned, color=GREY_DARK, linewidth=1.5)
    ax.plot(x, np.where(lent > 0, lent, np.nan), color=SURFACE, linewidth=2)
    ax.set_xlim(1, 12)
    ax.set_ylim(0, 12)
    ax.set_xticks([q + 0.5 for q in range(1, 12)], [f"Q{q}" for q in range(1, 12)])
    ax.set_yticks([0, 3, 6, 9, 12], ["0%", "3%", "6%", "9%", "12%"])
    ax.grid(True, axis="y")
    drops = [i for i in range(1, len(x)) if (lent + burned)[i] < (lent + burned)[i - 1] - 2]
    top = drops[2] - 1
    ax.annotate("Gate passes: the service stream\ntakes 5 points, open streams shrink", xy=(x[top], (lent + burned)[top]),
                xytext=(1.35, 8.6), fontsize=10.5, arrowprops={"arrowstyle": "-", "color": MUTED, "lw": 1})
    miss = int(np.searchsorted(x, 7 + 48_960 / 262_974))  # 17 days into Q7, when the step would land
    ax.annotate("Q6 misses its gate: no step,\nthe gap keeps growing", xy=(x[miss], (lent + burned)[miss]),
                xytext=(4.7, 10.2), fontsize=10.5, arrowprops={"arrowstyle": "-", "color": MUTED, "lw": 1})
    for left, colour, label in ((0.02, BLUE, "Lent to open streams"), (0.225, GREY_LIGHT, "Burned")):
        fig.add_artist(plt.Rectangle((left, 0.827), 0.016, 0.028, color=colour, transform=fig.transFigure))
        fig.text(left + 0.023, 0.841, label, va="center", fontsize=11)
    _frame(
        fig,
        "A passed gate reduces the open share of issuance",
        "Residual after consensus and service. The open allocation is capped at half the residual and five points of issuance.",
        "Q1 began on 19 October 2026. The open stream is registered after the Q4 check. Q6 volume misses its gate, every other quarter passes.",
    )
    _save(fig, path)


def room(rows: list[dict], path: pathlib.Path) -> None:
    fig, axes = plt.subplots(1, 3, figsize=(10, 4.6), sharey=True)
    fig.subplots_adjust(left=0.06, right=0.98, top=0.74, bottom=0.16, wspace=0.08)
    for ax, gates in zip(axes, dict.fromkeys(r["gates"] for r in rows)):
        for policy, colour in (("ride", BLUE), ("reserve", ORANGE)):
            mine = [r for r in rows if r["gates"] == gates and r["policy"] == policy]
            x = [r["quarter"] for r in mine]
            ax.fill_between(x, [r["low"] for r in mine], [r["high"] for r in mine], color=colour, alpha=0.10, linewidth=0)
            ax.plot(x, [r["mean"] for r in mine], color=colour, linewidth=2)
        ax.set_title(gates[0].upper() + gates[1:], fontsize=11, loc="left", color=INK)
        ax.set_xticks([1, 4, 8, 12], ["Q1", "Q4", "Q8", "Q12"])
        ax.set_ylim(0, 42)
        ax.set_yticks([0, 10, 20, 30, 40], ["0%", "10%", "20%", "30%", "40%"])
        ax.grid(True, axis="y")
    for x, colour, label in ((0.02, BLUE, "Lower the new streams in the gate's own batch"), (0.42, ORANGE, "Keep one 5-point step unused at all times")):
        fig.add_artist(plt.Line2D([x, x + 0.025], [0.845, 0.845], color=colour, linewidth=2.5))
        fig.text(x + 0.033, 0.845, label, va="center", fontsize=11)
    _frame(
        fig,
        "When every gate passes, holding a step in reserve leaves almost nothing",
        "Quarterly share of issuance available to new streams. Lines give the mean and bands show the range.",
    )
    _save(fig, path)


def attacks(rows: list[dict], path: pathlib.Path) -> None:
    fig, ax = plt.subplots(figsize=(10, 5.0))
    fig.subplots_adjust(left=0.23, right=0.97, top=0.80, bottom=0.13)
    y = np.arange(len(rows))[::-1]
    for i, row in zip(y, rows):
        left = 0.0
        for key, colour, ink in (
            ("honest_under_attack_fil", BLUE, "#ffffff"),
            ("taken_fil", ORANGE, INK),
            ("burned_fil", GREY_LIGHT, INK),
        ):
            value = 100 * row[key] / row["budget_fil"]
            if value > 0.05:
                ax.barh(i, max(0.0, value - 0.25), left=left, height=0.5, color=colour)
                if value >= 6:
                    label = f"{value:.1f}%" if 99 <= value < 100 else f"{value:.0f}%"
                    ax.text(left + 1.2, i, label, va="center", color=ink, fontsize=11)
            left += value
        ax.text(-1.5, i, row["rule"], ha="right", va="center", fontsize=11, fontweight="bold" if row["rule"].startswith("Backed") else "normal")
    ax.set_xlim(0, 100)
    ax.set_ylim(-0.6, len(rows) - 0.4)
    ax.set_yticks([])
    ax.set_xticks([0, 25, 50, 75, 100], ["0%", "25%", "50%", "75%", "100%"])
    ax.spines["bottom"].set_visible(False)
    for x, colour, label in ((0.02, BLUE, "Reaches the honest streams"), (0.29, ORANGE, "Taken by the attacker"), (0.505, GREY_LIGHT, "Burned")):
        fig.add_artist(plt.Rectangle((x, 0.834), 0.016, 0.026, color=colour, transform=fig.transFigure))
        fig.text(x + 0.023, 0.847, label, va="center", fontsize=11)
    budget = rows[0]["budget_fil"]
    _frame(
        fig,
        "How each rule divides one quarter of funding",
        f"Where one quarter's budget of {budget:,.0f} FIL goes once the best attack found by search is running",
        "Three honest streams settling $20,000, $10,000 and $5,000 a quarter. A fake is exposed with 15% chance a quarter.",
    )
    _save(fig, path)


def dial(rows: list[dict], path: pathlib.Path) -> None:
    fig, axes = plt.subplots(1, 2, figsize=(10, 4.5))
    fig.subplots_adjust(left=0.06, right=0.98, top=0.72, bottom=0.16, wspace=0.16)
    x = [100 * r["exposure"] for r in rows]
    series = (
        ("Collateral needed per FIL paid each quarter", [r["collateral_per_fil_paid"] for r in rows], (0, 40), "{:.0f}"),
        ("Share of the support left after the cost of the collateral", [100 * r["reaches_service"] for r in rows], (0, 100), "{:.0f}%"),
    )
    for ax, (title, y, limits, form) in zip(axes, series):
        ax.plot(x, y, color=BLUE, linewidth=2)
        at = min(range(len(x)), key=lambda i: abs(x[i] - 15))
        ax.plot([x[at]], [y[at]], "o", color=BLUE, markersize=9, markeredgecolor=SURFACE, markeredgewidth=2)
        text = f"{y[at]:.1f} at 15%" if limits[1] == 40 else f"{y[at]:.0f}% at 15%"
        ax.annotate(text, xy=(x[at], y[at]), xytext=(12, 12 if limits[1] == 40 else -20), textcoords="offset points", fontsize=11)
        ax.set_ylim(*limits)
        ax.set_xlim(0, 50)
        ax.set_xticks(range(0, 51, 10), [f"{v}%" for v in range(0, 51, 10)])
        ax.set_yticks(np.linspace(*limits, 5), [form.format(v) for v in np.linspace(*limits, 5)])
        ax.set_title(title, fontsize=11, loc="left", color=INK)
        ax.set_xlabel("Chance per quarter that a fake stream is exposed")
        ax.grid(True, axis="y")
    _frame(
        fig,
        "Higher assumed detection reduces the collateral requirement",
        "Break-even collateral in the model and steady support for an honest operator at 10% annual cost",
        "",
    )
    _save(fig, path)


def wrong_guess(rows: list[dict], path: pathlib.Path) -> None:
    fig, ax = plt.subplots(figsize=(10, 4.7))
    fig.subplots_adjust(left=0.06, right=0.97, top=0.76, bottom=0.17)
    for assumed, colour in ((0.15, BLUE), (0.075, ORANGE)):
        mine = sorted((r for r in rows if r["assumed"] == assumed), key=lambda r: r["true"])
        x = [100 * r["true"] for r in mine]
        ax.fill_between(x, [100 * r["leaked_p10"] for r in mine], [100 * r["leaked_p90"] for r in mine], color=colour, alpha=0.10, linewidth=0)
        ax.plot(x, [100 * r["leaked_median"] for r in mine], color=colour, linewidth=2)
    ax.set_xlim(0, 20)
    ax.set_ylim(0, 100)
    ax.set_xticks([0, 5, 10, 15, 20], ["0%", "5%", "10%", "15%", "20%"])
    ax.set_yticks([0, 25, 50, 75, 100], ["0%", "25%", "50%", "75%", "100%"])
    ax.set_xlabel("True chance per quarter that a fake is exposed")
    ax.grid(True, axis="y")
    for x, colour, label in ((0.02, BLUE, "Collateral set for 15%"), (0.25, ORANGE, "Collateral set for 7.5%")):
        fig.add_artist(plt.Line2D([x, x + 0.025], [0.85, 0.85], color=colour, linewidth=2.5))
        fig.text(x + 0.033, 0.85, label, va="center", fontsize=11)
    _frame(
        fig,
        "Payouts when timely detection falls below the assumed rate",
        "Receipts including the escrow tail as a share of the three-year budget. Median and 10th to 90th percentiles over 200 runs",
    )
    _save(fig, path)


def draw_all(tables: dict, timeline: dict, folder: pathlib.Path) -> None:
    gap(timeline, folder / "1_gap.png")
    room(tables["room"], folder / "2_room.png")
    attacks(tables["attacks"], folder / "3_attacks.png")
    dial(tables["dial"], folder / "4_exposure.png")
    wrong_guess(tables["wrong_guess"], folder / "5_wrong_guess.png")
