"""Reproduce the CSV mutation and induced-subgraph experiments."""

import argparse
from collections import defaultdict
import csv
from dataclasses import dataclass
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from .profile_brc import identifier_field, run


@dataclass(frozen=True)
class Trial:
    name: str
    edge_type: str
    label: str
    expected_failures: tuple[str, ...]
    add: tuple[tuple[str, str], ...] = ()
    remove: tuple[str, str] | None = None
    keep_nodes: tuple[str, ...] = ()
    close_transitively: bool = False


PLACE = "http://example.org/id/place/"
VOLUME = "http://example.org/id/stv/"
TRIALS = {
    "wordnet": (
        Trial("action_open_walk", "ActionType", "action", ("TRA",), add=(("114076", "1"),)),
        Trial("action_closed_walk", "ActionType", "action", ("ANT",),
              add=(("114076", "1"), ("101096", "1"))),
        Trial("hyponym_closure", "HyponymType", "hyponym", ("NTR",), close_transitively=True),
        Trial("hyponym_induced", "HyponymType", "hyponym", ("NTR",),
              keep_nodes=("318913", "285653", "291008")),
    ),
    "pole": (
        Trial("family_induced", "FamilyRelType", "FAMILY_REL", (), keep_nodes=("1286", "877", "874")),
        Trial("family_drop_shortcut", "FamilyRelType", "FAMILY_REL", ("TRA",), remove=("1286", "874")),
    ),
    "owl2bench": (
        Trial("course_drop_loop", "Edge_ACA_sharesCourseWith", "ACA_sharesCourseWith",
              ("REF",), remove=("n1168", "n1168")),
        Trial("course_drop_direction", "Edge_ACA_sharesCourseWith", "ACA_sharesCourseWith",
              ("SYM",), remove=("n1168", "n1170")),
        Trial("part_of_drop_shortcut", "Edge_OB_isPartOf", "OB_isPartOf",
              ("TRA",), remove=("n1047", "n1045")),
    ),
    "cidoc-crm": (
        Trial("overlap_drop_loop", "P121Type", "P121_overlaps_with",
              ("REF",), remove=(PLACE + "1", PLACE + "1")),
        Trial("separation_drop_direction", "P133Type", "P133_is_spatiotemporally_separated_from",
              ("SYM",), remove=(VOLUME + "1", VOLUME + "1360")),
    ),
}


def missing_shortcuts(pairs):
    """Pairs needed for the positive transitive closure, with no reflexive padding."""
    outgoing = defaultdict(set)
    for source, target in pairs:
        outgoing[source].add(target)
    added = set()
    for source, direct in outgoing.items():
        reached = set(direct)
        pending = list(direct)
        while pending:
            target = pending.pop()
            for successor in outgoing.get(target, ()):
                if successor not in reached:
                    reached.add(successor)
                    pending.append(successor)
        added.update((source, target) for target in reached - direct)
    return added


def write_trial_csv(source, destination, trial):
    vertices = set(trial.keep_nodes)
    original_pairs = set()
    removed = 0
    with source.open(encoding="utf-8-sig", newline="") as src, destination.open(
        "w", encoding="utf-8", newline=""
    ) as dst:
        reader = csv.reader(src, strict=True)
        writer = csv.writer(dst)
        header = next(reader)
        writer.writerow(header)
        names = [identifier_field(name) for name in header]
        node, start, end, label = (names.index(key) for key in ("_id", "_start", "_end", "_type"))
        for row in reader:
            if not row:
                continue
            pair = (row[start], row[end])
            if row[label] == trial.label:
                if pair == trial.remove:
                    removed += 1
                    continue
                if trial.add or trial.close_transitively:
                    original_pairs.add(pair)
            if vertices:
                if row[node] and row[node] not in vertices:
                    continue
                if not row[node] and not (pair[0] in vertices and pair[1] in vertices):
                    continue
            writer.writerow(row)

        additions = missing_shortcuts(original_pairs) if trial.close_transitively else set(trial.add)
        if additions & original_pairs:
            raise ValueError(f"{trial.name}: an intended addition is already present")
        for x, y in sorted(additions):
            row = [""] * len(header)
            row[start], row[end], row[label] = x, y, trial.label
            writer.writerow(row)
    if trial.remove and removed != 1:
        raise ValueError(f"{trial.name}: expected one matching edge to delete, found {removed}")
    return len(additions), removed


def summarize(report, edge_type):
    data = report["edge_types"][edge_type]
    return {
        "coverage": report["coverage"],
        "checks": report["declared_brc"][edge_type],
        **{key: data[key] for key in ("pairs", "active_nodes", "loops", "walks", "open_walks",
                                      "closed_walks", "missing_ref_loops", "missing_reverse_pairs")},
        "witnesses": data["witnesses"],
    }


def reproduce(dataset, folder, work):
    source = folder / f"{dataset}-all.csv"
    schema = folder / f"{dataset}-brc.pgs"
    # The filtering experiment adds TRA as a probe on the POLE family relation.
    extra = {"FamilyRelType": {"TRA"}} if dataset == "pole" else {}
    original = run(schema, source, {}, {}, None, True, declarations=extra)
    if not original["strict_coverage"]:
        raise ValueError(f"{dataset}: the original graph has unmatched nodes or edges")
    results = {}
    for trial in TRIALS[dataset]:
        destination = work / "trial.csv"
        added, removed = write_trial_csv(source, destination, trial)
        after = run(schema, destination, {}, {}, None, True, declarations=extra)
        before_stats = summarize(original, trial.edge_type)
        after_stats = summarize(after, trial.edge_type)
        if not all(before_stats["checks"].values()):
            raise ValueError(f"{trial.name}: original target relation fails the selected checks")
        failures = {p for p, passed in after_stats["checks"].items() if not passed}
        if failures != set(trial.expected_failures) or not after["strict_coverage"]:
            raise ValueError(f"{trial.name}: unexpected checks or incomplete coverage: {after_stats}")
        if trial.keep_nodes and after["coverage"]["nodes"] != len(trial.keep_nodes):
            raise ValueError(f"{trial.name}: selected nodes missing from snapshot")
        newly_failed = sorted(
            (edge_type, prop) for edge_type, checks in after["declared_brc"].items()
            for prop, accepted in checks.items()
            if not accepted and original["declared_brc"][edge_type][prop]
        )
        if not trial.keep_nodes and any(name != trial.edge_type for name, _ in newly_failed):
            raise ValueError(f"{trial.name}: new failure on another type: {newly_failed}")
        results[trial.name] = {
            "edge_type": trial.edge_type, "label": trial.label,
            "added_pairs": added, "explicit_deletions": removed, "deleted_pair": trial.remove,
            "selected_nodes": trial.keep_nodes, "newly_failed": newly_failed,
            "before": before_stats, "after": after_stats,
        }
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input-dir", type=Path, default=Path(__file__).with_name("schemas"))
    parser.add_argument("--dataset", choices=tuple(TRIALS), help="run only this dataset")
    args = parser.parse_args()
    datasets = (args.dataset,) if args.dataset else TRIALS
    with TemporaryDirectory() as work:
        reports = {name: reproduce(name, args.input_dir, Path(work)) for name in datasets}
    print(json.dumps(reports, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
