"""Plot walk-test times against total and visited walk counts."""

import argparse
from collections import Counter
import json
from math import floor, log10
from pathlib import Path
from statistics import median

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.colors import LogNorm
from matplotlib.patches import Rectangle

from .benchmark_validation import DATASETS


def plot_counts(rows, tests, row_height, output):
    counts = {}
    for prop in tests:
        for use_visited in (False, True):
            cells = Counter()
            for row in rows:
                check = row["checks"][prop]
                walks = check["visited_walks"] if use_visited else row["walks"]
                milliseconds = 1000 * median(check["seconds"])
                cells[-1 if walks == 0 else floor(log10(walks)),
                      floor(log10(milliseconds))] += 1
            counts[prop, use_visited] = cells
    max_x = max(x for cells in counts.values() for x, _ in cells)
    min_y = min(y for cells in counts.values() for _, y in cells)
    max_y = max(y for cells in counts.values() for _, y in cells)
    norm = LogNorm(1, max(count for cells in counts.values() for count in cells.values()))
    cmap = plt.get_cmap("Blues")
    fig, axes = plt.subplots(len(tests), 2, figsize=(6.9, len(tests) * row_height),
                             sharex=True, sharey=True, squeeze=False, layout="constrained")
    axes[0, 0].set_title("Total two-step walks", fontsize=9)
    axes[0, 1].set_title("Visited two-step walks", fontsize=9)
    for prop, (total, visited) in zip(tests, axes):
        for ax, use_visited in ((total, False), (visited, True)):
            for (x, y), count in counts[prop, use_visited].items():
                shade = 0.14 + 0.76 * norm(count)
                ax.add_patch(Rectangle((x - 0.5, y - 0.5), 1, 1,
                                       facecolor=cmap(shade), edgecolor="white", linewidth=0.6))
                ax.text(x, y, str(count), ha="center", va="center", fontsize=7,
                        color="white" if shade >= 0.66 else "black")
            ax.set_xlim(-1.5, max_x + 0.5)
            ax.set_ylim(min_y - 0.5, max_y + 0.5)
            ax.set_xticks(range(-1, max_x + 1),
                          ["0", *[rf"$10^{{{e}}}$" for e in range(max_x + 1)]])
            ax.set_yticks(range(min_y, max_y + 1),
                          [rf"$10^{{{e}}}$" for e in range(min_y, max_y + 1)])
            ax.tick_params(labelsize=7.5, length=2, pad=2)
            ax.axvline(-0.5, color="0.45", linewidth=0.7)
            ax.spines[["top", "right"]].set_visible(False)
        total.set_ylabel(f"{prop} time (ms)", fontsize=9)
    fig.savefig(output, metadata={"CreationDate": None})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("reports", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--tests", nargs="+", choices=("TRA", "NTR", "ANT"),
                        default=("TRA", "NTR", "ANT"))
    parser.add_argument("--row-height", type=float, default=2.0, help="inches per row")
    parser.add_argument("--counts", action="store_true", help="show counts in decade bins")
    args = parser.parse_args()
    rows = []
    for name in DATASETS:
        report = json.loads((args.reports / f"{name}.json").read_text())
        rows.extend(report["edge_types"].values())
    if args.counts:
        plot_counts(rows, args.tests, args.row_height, args.output)
        return
    styles = {True: ("#145580", "o", "Holds"),
              False: ("#a34814", "^", "Fails")}
    fig, axes = plt.subplots(len(args.tests), 2, figsize=(6.9, args.row_height * len(args.tests)),
                             sharex="col", sharey=True, squeeze=False, layout="constrained")
    for prop, (total, visited) in zip(args.tests, axes):
        for ax, use_visited in ((total, False), (visited, True)):
            for flag, (color, marker, result) in styles.items():
                points = [row for row in rows if row["checks"][prop]["passes"] == flag]
                x = [1 + (row["checks"][prop]["visited_walks"] if use_visited else row["walks"])
                     for row in points]
                y = [1000 * median(row["checks"][prop]["seconds"]) for row in points]
                ax.scatter(x, y, c=color, marker=marker, s=13, alpha=0.65, label=result)
            ax.set(xscale="log", yscale="log")
            ax.grid(which="major", color="0.9", linewidth=0.5)
        total.set_ylabel(f"{prop} time (ms)")
    axes[-1, 0].set_xlabel("Total two-step walks + 1")
    axes[-1, 1].set_xlabel("Visited two-step walks + 1")
    axes[0, 1].legend(frameon=False, fontsize=8)
    fig.savefig(args.output, metadata={"CreationDate": None})


if __name__ == "__main__":
    main()
