"""Measure validation on the twelve CSV snapshots, one fresh process per dataset."""

import argparse
import json
import platform
import resource
import sys
from collections import Counter, defaultdict
from pathlib import Path
from random import Random
from time import perf_counter

from .pgs import load_schema
from .profile_brc import EXPORT_TYPE_HINTS, project
from .relations import find_cycle, profile
from .reproduce_comparisons import DATASET_GROUPS

DATASETS = tuple(name for names in DATASET_GROUPS.values() for name in names)
INPUT = Path(__file__).with_name("schemas")


def walk_check(outgoing, want_shortcut):
    visited = 0
    for targets in outgoing.values():
        for middle in targets:
            for end in outgoing.get(middle, ()):
                visited += 1
                if (end in targets) == want_shortcut:
                    return True, visited
    return False, visited


def index_pairs(pairs):
    outgoing = defaultdict(set)
    incoming = Counter()
    for x, y in pairs:
        outgoing[x].add(y)
        incoming[y] += 1
    active = outgoing.keys() | incoming.keys()
    return outgoing, active, sum(degree * len(outgoing.get(v, ())) for v, degree in incoming.items())


def checks_for(pairs, outgoing, active):
    def tra():
        found, visited = walk_check(outgoing, False)
        return not found, visited

    def ant():
        found, visited = walk_check(outgoing, True)
        return not found, visited

    return {
        "REF": lambda: (all((x, x) in pairs for x in active), None),
        "IRF": lambda: (all(x != y for x, y in pairs), None),
        "SYM": lambda: (all((y, x) in pairs for x, y in pairs), None),
        "ANS": lambda: (not any(x != y and (y, x) in pairs for x, y in pairs), None),
        "ASM": lambda: (not any((y, x) in pairs for x, y in pairs), None),
        "ACC": lambda: (find_cycle(outgoing, active) is None, None),
        "TRA": tra,
        "NTR": lambda: walk_check(outgoing, False),
        "ANT": ant,
    }


def measure_relation(pairs, matched, repeats, random):
    started = perf_counter()
    outgoing, active, walks = index_pairs(pairs)
    index_seconds = perf_counter() - started
    checks = checks_for(pairs, outgoing, active)
    order = list(checks)
    outcomes = {key: {"seconds": []} for key in order}
    for sample in range(repeats + 1):
        random.shuffle(order)
        for key in order:
            start = perf_counter()
            verdict, visited = checks[key]()
            elapsed = perf_counter() - start
            if sample == 0:
                outcomes[key].update(passes=verdict, visited_walks=visited)
            else:
                if (verdict, visited) != (outcomes[key]["passes"], outcomes[key]["visited_walks"]):
                    raise ValueError(f"Unstable result for {key}")
                outcomes[key]["seconds"].append(elapsed)
    return {"matched_edges": matched, "pairs": len(pairs), "active": len(active),
            "walks": walks, "index_seconds": index_seconds, "checks": outcomes}


def peak_mib():
    # Linux ru_maxrss is a process high-water mark in KiB.
    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024


def benchmark(dataset, input_dir, repeats):
    start = perf_counter()
    schema = load_schema(input_dir / f"{dataset}-brc.pgs")
    schema_seconds = perf_counter() - start
    start = perf_counter()
    coverage, _, pair_sets, matched, _, ids, _ = project(
        schema, input_dir / f"{dataset}-all.csv", EXPORT_TYPE_HINTS.get(dataset, {}))
    projection_seconds = perf_counter() - start
    projection_peak = peak_mib()
    del ids
    rng = Random(42)
    relations = {}
    for name, pairs in pair_sets.items():
        relations[name] = measure_relation(pairs, matched[name], repeats, rng)
    measured_peak = peak_mib()

    for name, pairs in pair_sets.items():
        expected = profile(pairs)
        measured = relations[name]
        assert expected["walks"] == measured["walks"], name
        assert expected["brc"] == {k: v["passes"] for k, v in measured["checks"].items()}, name

    declared = {name: sorted(codes) for name, codes in schema.declarations.items()}
    full_coverage = coverage["unmatched_edges"] == coverage["unmatched_nodes"] == 0
    conforms = (schema.mode == "LOOSE" or full_coverage) and all(
        relations[name]["checks"][code]["passes"]
        for name, codes in declared.items() for code in codes)
    return {"dataset": dataset, "coverage": coverage, "declared": declared, "conforms": conforms,
            "python": platform.python_version(), "platform": platform.platform(),
            "repeats": repeats, "seed": 42, "schema_seconds": schema_seconds,
            "projection_seconds": projection_seconds, "projection_peak_mib": projection_peak,
            "peak_rss_mib": measured_peak, "edge_types": relations}


def benchmark_walk_controls(repeats):
    """Keep the relation order, cardinality and degree histograms fixed per k."""
    rng = Random(42)
    rows = []
    for k in (10, 100, 1000):
        u, v = k + 1, k + 2
        sources = {(i, u if i < k else v) for i in range(k + 1)}
        targets = set(range(k + 3, 2 * k + 4))
        for high_overlap in (False, True):
            one_target = max(targets)
            heavy, light = (u, v) if high_overlap else (v, u)
            pairs = sources | {(heavy, t) for t in targets - {one_target}} | {(light, one_target)}
            result = measure_relation(pairs, len(pairs), repeats, rng)
            ant = result["checks"]["ANT"]
            assert result["walks"] == ant["visited_walks"] == (k * k + 1 if high_overlap else 2 * k)
            assert ant["passes"]
            rows.append({"k": k, "high_overlap": high_overlap, **result})
    return {"repeats": repeats, "results": rows}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dataset", choices=(*DATASETS, "walk-controls"))
    parser.add_argument("--input-dir", type=Path, default=INPUT)
    parser.add_argument("--repeats", type=int, default=5)
    args = parser.parse_args()
    if sys.platform != "linux" or args.repeats < 1:
        parser.error("Requires Linux and at least one repetition")
    result = (benchmark_walk_controls(args.repeats) if args.dataset == "walk-controls"
              else benchmark(args.dataset, args.input_dir, args.repeats))
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
