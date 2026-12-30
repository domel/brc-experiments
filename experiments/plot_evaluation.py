"""Draw the two paper figures from the twelve profile_brc JSON reports.

Run python3 -m experiments.plot_evaluation REPORT_DIR from the repository root.
"""

import argparse
import json
from collections import Counter
from math import floor, log10
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.colors import LogNorm
from matplotlib.patches import Rectangle

from .reproduce_comparisons import DATASET_GROUPS

PROPERTIES = ("REF", "IRF", "SYM", "ANS", "ASM", "ACC", "TRA", "NTR", "ANT")
STYLES = {
    "real": ("#145580", "o", "Real"),
    "mixed": ("#a34814", "^", "Mixed"),
    "synthetic": ("#40734e", "s", "Synthetic"),
}


def read_groups(directory):
    groups = {}
    for group, datasets in DATASET_GROUPS.items():
        rows = []
        for dataset in datasets:
            report = json.loads((directory / f"{dataset}.json").read_text())
            if (Path(report["schema_path"]).name != f"{dataset}-brc.pgs"
                    or Path(report["csv_path"]).name != f"{dataset}-all.csv"
                    or report["controlled_edge_deletions"]):
                raise ValueError(f"Expected the full enriched-schema report for {dataset}")
            for row in report["edge_types"].values():
                if row["pairs"]:
                    if any(type(row["brc"][prop]) is not bool for prop in PROPERTIES):
                        raise ValueError(f"Unresolved BRC in {dataset}")
                    rows.append(row)
        groups[group] = rows
    return groups


def plot_properties(groups, output):
    fig, ax = plt.subplots(figsize=(3.34, 2.65), layout="constrained")
    for index, (group, rows) in enumerate(groups.items()):
        color, marker, label = STYLES[group]
        rates = [100 * sum(row["brc"][p] for row in rows) / len(rows) for p in PROPERTIES]
        ax.scatter(rates, [i + 0.22 * (index - 1) for i in range(len(rates))],
                   c=color, marker=marker, s=17, label=label, zorder=3)
    ax.set(yticks=range(len(PROPERTIES)), yticklabels=PROPERTIES,
           xticks=range(0, 101, 25), xlim=(-3, 103), ylim=(8.6, -0.6),
           xlabel="Edge types satisfying the property (%)")
    ax.grid(axis="x", color="0.87", linewidth=0.6)
    ax.legend(loc="lower center", bbox_to_anchor=(0.5, 1), ncol=3)
    fig.savefig(output, metadata={"CreationDate": None})
    plt.close(fig)


def plot_walks(groups, output):
    # Coordinates denote the lower decade of each count. Reserve row -1 for zero.
    counts = {}
    for group, rows in groups.items():
        counts[group] = Counter(
            (floor(log10(row["pairs"])),
             floor(log10(row["walks"])) if row["walks"] else -1)
            for row in rows
        )
    max_x = max(x for cells in counts.values() for x, y in cells)
    max_y = max(y for cells in counts.values() for x, y in cells)
    norm = LogNorm(vmin=1, vmax=max(max(cells.values()) for cells in counts.values()))
    fig, axes = plt.subplots(1, len(groups), figsize=(3.95, 2.24),
                             sharex=True, sharey=True, layout="constrained")
    for ax, (group, cells) in zip(axes, counts.items()):
        ax.set_title(f"{STYLES[group][2]} ({sum(cells.values())})", fontsize=8)
        ax.vlines([x + 0.5 for x in range(max_x)], -1.5, max_y + 0.5,
                  color="0.92", linewidth=0.35, zorder=0)
        ax.hlines([y + 0.5 for y in range(max_y)], -0.5, max_x + 0.5,
                  color="0.92", linewidth=0.35, zorder=0)
        for (x, y), count in cells.items():
            shade = norm(count)
            color = plt.get_cmap("Blues")(0.12 + 0.78 * shade)
            ax.add_patch(Rectangle((x - 0.5, y - 0.5), 1, 1,
                                   facecolor=color, edgecolor="white", linewidth=0.6))
            ax.text(x, y, str(count), ha="center", va="center", fontsize=7.2,
                    color="white" if shade >= 0.72 else "black")
        ax.axhline(-0.5, color="0.45", linewidth=0.6)
        ax.set(xlim=(-0.5, max_x + 0.5), ylim=(-1.5, max_y + 0.5))
        ax.set_xticks(range(0, max_x + 1, 2),
                      [rf"$10^{{{e}}}$" for e in range(0, max_x + 1, 2)])
        ax.tick_params(length=2, pad=2, labelsize=7.2)
    positive_ticks = list(range(0, max_y + 1, 2))
    axes[0].set_yticks([-1, *positive_ticks], ["0", *[rf"$10^{{{e}}}$" for e in positive_ticks]])
    axes[0].set_ylabel("Two-step walks")
    fig.supxlabel("Distinct endpoint pairs", fontsize=8)
    fig.savefig(output, metadata={"CreationDate": None})
    plt.close(fig)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("reports", type=Path)
    parser.add_argument("--output-dir", type=Path, default=Path("figures"))
    args = parser.parse_args()
    groups = read_groups(args.reports)
    args.output_dir.mkdir(parents=True, exist_ok=True)
    plt.rcParams.update({"font.family": "serif", "font.size": 8,
                         "pdf.fonttype": 42, "mathtext.fontset": "dejavuserif",
                         "axes.spines.right": False, "axes.spines.top": False,
                         "legend.frameon": False, "legend.handletextpad": 0.1,
                         "legend.columnspacing": 1.1})
    plot_properties(groups, args.output_dir / "brc-properties.pdf")
    plot_walks(groups, args.output_dir / "brc-walks.pdf")


if __name__ == "__main__":
    main()
