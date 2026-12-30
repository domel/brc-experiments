"""Reproduce the corpus conformance, transitivity and OWL2Bench projection comparisons."""

import argparse
import csv
import json
from collections import Counter
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

from .pgs import load_schema
from .profile_brc import identifier_field, project
from .relations import profile


DATASET_GROUPS = {
    "real": ("hetio", "mb6", "fib25", "icij", "cord19", "twitch", "wordnet", "starwars"),
    "mixed": ("pole",),
    "synthetic": ("cidoc-crm", "pygraft", "owl2bench"),
}


def transitivity_counts(edge_types, names):
    counts = Counter(pass_without_walks=0, pass_with_walks=0, fail_with_walks=0)
    for name in names:
        relation = edge_types[name]
        passes = relation["brc"]["TRA"]
        if type(passes) is not bool:
            raise ValueError(f"Unresolved TRA verdict for {name}")
        if relation["walks"] == 0:
            if not passes:
                raise ValueError(f"Inconsistent TRA verdict without walks for {name}")
            counts["pass_without_walks"] += 1
        elif passes:
            counts["pass_with_walks"] += 1
        else:
            counts["fail_with_walks"] += 1
    return counts


def corpus_comparison(reports_dir, input_dir):
    conformance = {}
    totals = Counter(full_coverage=0, base_conformance=0, extended_conformance=0)
    tra = {}
    for group, datasets in DATASET_GROUPS.items():
        by_population = {"declared": Counter(), "all_nonempty": Counter()}
        for dataset in datasets:
            report = json.loads((reports_dir / f"{dataset}.json").read_text())
            if (Path(report["schema_path"]).name != f"{dataset}-brc.pgs"
                    or Path(report["csv_path"]).name != f"{dataset}-all.csv"
                    or report["controlled_edge_deletions"]):
                raise ValueError(f"Expected a report for the full {dataset} CSV and enriched schema")
            flags = report["declared_brc"]
            enriched = load_schema(input_dir / f"{dataset}-brc.pgs")
            base = load_schema(input_dir / f"{dataset}.pgs")
            expected = {name: props for name, props in enriched.declarations.items() if props}
            recorded = {name: frozenset(checks) for name, checks in flags.items() if checks}
            if recorded != expected:
                raise ValueError(f"The {dataset} report uses different BRC declarations")
            if any(type(ok) is not bool for checks in flags.values() for ok in checks.values()):
                raise ValueError(f"Unresolved declared constraint in {dataset}")
            outcomes = {
                "full_coverage": report["strict_coverage"],
                "base_conformance": report["base_conformance"],
                "extended_conformance": report["extended_conformance"],
            }
            totals.update(outcomes)
            violations = {
                name: sorted(prop for prop, passed in checks.items() if not passed)
                for name, checks in flags.items() if not all(checks.values())
            }
            conformance[dataset] = {
                **outcomes,
                "same_base_types_and_mode": (
                    base.nodes == enriched.nodes and base.edges == enriched.edges
                    and base.mode == enriched.mode
                ),
                "violations": violations,
            }
            edge_types = report["edge_types"]
            by_population["declared"].update(transitivity_counts(
                edge_types, (name for name, checks in flags.items() if "TRA" in checks)))
            by_population["all_nonempty"].update(transitivity_counts(
                edge_types, (name for name, data in edge_types.items() if data["pairs"])))
        tra[group] = by_population
    return {"datasets": conformance, "total_passing_datasets": totals, "TRA_by_provenance": tra}


def original_rows(source, destination):
    """Keep every node so that the typed projections use the same integer IDs."""
    csv.field_size_limit(sys.maxsize)
    with source.open(encoding="utf-8-sig", newline="") as src, destination.open(
            "w", encoding="utf-8", newline="") as dst:
        reader = csv.reader(src, strict=True)
        writer = csv.writer(dst)
        header = next(reader)
        writer.writerow(header)
        fields = [identifier_field(col) for col in header]
        node_id, origin = fields.index("_id"), fields.index("origin")
        for row in reader:
            if not row:
                continue
            if row[node_id] or row[origin] == "original":
                writer.writerow(row)
            elif row[origin] != "derived":
                raise ValueError(f"Unexpected OWL2Bench edge origin on line {reader.line_num}")


def owl_projection(input_dir):
    schema = load_schema(input_dir / "owl2bench-brc.pgs")
    source = input_dir / "owl2bench-all.csv"
    with TemporaryDirectory() as temp:
        original_csv = Path(temp) / "original.csv"
        original_rows(source, original_csv)
        _, _, before, _, _, original_nodes, _ = project(schema, original_csv, {})
    _, _, after, _, _, complete_nodes, _ = project(schema, source, {})
    if original_nodes != complete_nodes:
        raise ValueError("OWL2Bench projections have different node IDs")
    affected = {}
    for name, pairs in after.items():
        original = before[name]
        if not original <= pairs:
            raise ValueError(f"Missing original pairs after projection for {name}")
        if original == pairs:
            continue
        stages = {}
        for stage, relation in (("original", original), ("original_and_derived", pairs)):
            data = profile(relation, count_all_walks=True)
            metrics = ("pairs", "active_nodes", "loops", "missing_reverse_pairs",
                       "walks", "open_walks", "closed_walks")
            stages[stage] = {metric: data[metric] for metric in metrics}
            stages[stage]["declared_brc"] = {
                prop: data["brc"][prop] for prop in sorted(schema.declarations.get(name, ()))
            }
        affected[name] = stages
    return affected


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("reports_dir", type=Path, help="Directory with the 12 <dataset>.json reports")
    parser.add_argument("--input-dir", type=Path, default=Path(__file__).with_name("schemas"))
    args = parser.parse_args()
    result = corpus_comparison(args.reports_dir, args.input_dir)
    result["OWL2Bench_affected_types"] = owl_projection(args.input_dir)
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
