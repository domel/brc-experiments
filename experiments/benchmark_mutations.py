"""Measure detection and localization on seeded mutations of typed endpoint pairs."""

from argparse import ArgumentParser
from collections import Counter, defaultdict, deque
import json
from pathlib import Path
from random import Random
import sys

from .pgs import load_schema
from .profile_brc import project
from .relations import profile

CASES = {
    "SYM": ("cidoc-crm", "P121Type"),
    "TRA": ("owl2bench", "Edge_ACA_sameProgrammeAs"),
    "ACC": ("wordnet", "HyponymType"),
}
RATES = (0.001, 0.01, 0.05)


def adjacency(relation):
    out, incoming = defaultdict(set), defaultdict(set)
    for x, y in relation:
        out[x].add(y)
        incoming[y].add(x)
    return out, incoming


def topological(relation):
    out, incoming = adjacency(relation)
    nodes = out.keys() | incoming.keys()
    degree = {v: len(incoming[v]) for v in nodes}
    ready = deque(sorted(v for v in nodes if not degree[v]))
    ordered = []
    while ready:
        v = ready.popleft()
        ordered.append(v)
        for other in out[v]:
            degree[other] -= 1
            if degree[other] == 0:
                ready.append(other)
    return ordered if len(ordered) == len(nodes) else None


def cycle_edges(relation):
    """All directed pairs lying on a cycle, by two passes of Kosaraju's algorithm."""
    out, incoming = adjacency(relation)
    order, seen = [], set()
    for start in out.keys() | incoming.keys():
        if start in seen:
            continue
        seen.add(start)
        stack = [(start, iter(out[start]))]
        while stack:
            v, neighbors = stack[-1]
            child = next(neighbors, None)
            if child is None:
                order.append(v)
                stack.pop()
            elif child not in seen:
                seen.add(child)
                stack.append((child, iter(out[child])))
    component = {}
    for start in reversed(order):
        if start in component:
            continue
        component[start] = start
        stack = [start]
        while stack:
            v = stack.pop()
            for predecessor in incoming[v]:
                if predecessor not in component:
                    component[predecessor] = start
                    stack.append(predecessor)
    return {(x, y) for x, y in relation if component[x] == component[y]}


def locate(prop, pairs):
    if prop == "SYM":
        return Counter({(y, x): 1 for x, y in pairs if (y, x) not in pairs})
    if prop == "ACC":
        return Counter(dict.fromkeys(cycle_edges(pairs), 1))
    out, _ = adjacency(pairs)
    shortcuts = Counter()
    for x, neighbors in out.items():
        for y in neighbors:
            for z in out.get(y, ()):
                if z not in neighbors:
                    shortcuts[x, z] += 1
    return shortcuts


def materialize(base, kind, rate, random, topo=None, out=None):
    if kind == "SYM":
        eligible = sorted((x, y) for x, y in base if x < y)
    elif kind == "TRA":
        eligible = sorted((x, y) for x, y in base if x != y and len(out[x]) >= 3)
    else:
        eligible = sorted(base)
    count = max(1, round(rate * len(eligible)))
    chosen = random.sample(eligible, count)
    if kind == "SYM":
        remove = {(x, y) if random.getrandbits(1) else (y, x) for x, y in chosen}
        return len(eligible), base - remove, remove, base - remove - {(y, x) for x, y in remove}
    if kind == "TRA":
        remove = set(chosen)
        # Detach some vertices as singleton classes, retaining all loops.
        remaining = {x for x, _ in eligible}
        control_vertices = set(random.sample(sorted(remaining),
                                            max(1, round(rate * len(remaining) / 2))))
        control = {(x, y) for x, y in base if x == y or {x, y}.isdisjoint(control_vertices)}
        return len(eligible), base - remove, remove, control
    reverse = {(y, x) for x, y in chosen}
    forward = set()
    while len(forward) < count:
        i, j = sorted(random.sample(range(len(topo)), 2))
        pair = (topo[i], topo[j])
        if pair not in base:
            forward.add(pair)
    return len(eligible), base | reverse, reverse, base | forward


def trial(prop, pairs, injected):
    report = profile(pairs)
    diagnoses = locate(prop, pairs)
    if prop == "TRA":
        out, incoming = adjacency(pairs)
        oracle = {e: len(out.get(e[0], set()) & incoming.get(e[1], set())) for e in injected}
        if diagnoses != Counter({e: count for e, count in oracle.items() if count}):
            raise ValueError("Enumeration disagrees with shortcut intersections")
        if report["open_walks"] is not None and report["open_walks"] != sum(diagnoses.values()):
            raise ValueError("Incorrect open-walk count")
    elif prop == "SYM":
        if diagnoses.keys() != injected or len(diagnoses) != report["missing_reverse_pairs"]:
            raise ValueError("Unexpected SYM diagnosis for this mutation")
    elif (topological(pairs) is None) != bool(diagnoses):
        raise ValueError("SCC and topological-sort verdicts disagree")
    if report["brc"][prop] == bool(diagnoses):
        raise ValueError(f"Profiler disagrees with the diagnosis for {prop}")
    identified = diagnoses.keys() & injected
    key = {"TRA": "TRA_open_walk", "SYM": "SYM_missing_reverse_of", "ACC": "ACC_cycle"}[prop]
    example = report["witnesses"].get(key)
    if example and prop == "TRA":
        indicated = {(example[0], example[-1])}
    elif example and prop == "SYM":
        indicated = {tuple(reversed(example))}
    elif example:
        indicated = set(zip(example, example[1:]))
    else:
        indicated = set()
    if not indicated <= diagnoses.keys():
        raise ValueError(f"Profiler witness lies outside the exhaustive diagnosis for {prop}")
    return {
        "fails": not report["brc"][prop],
        "injected": sorted(injected),
        "reports": len(diagnoses), "matched_defects": len(identified),
        "reports_for_other_pairs": len(diagnoses) - len(identified),
        "missed_defects": len(injected) - len(identified),
        "open_walks": sum(diagnoses.values()) if prop == "TRA" else None,
        "example": example, "defects_in_example": len(indicated & injected),
    }


def experiment(input_dir, reps, seed):
    result = {"seed": seed, "reps": reps, "cases": {}}
    for prop, (dataset, edge_type) in CASES.items():
        random = Random(seed)
        schema = load_schema(input_dir / f"{dataset}-brc.pgs")
        coverage, _, projections, _, _, ids, _ = project(schema, input_dir / f"{dataset}-all.csv", {})
        if coverage["unmatched_nodes"] or coverage["unmatched_edges"]:
            raise ValueError(f"Incomplete baseline coverage for {dataset}")
        base = projections[edge_type]
        baseline = profile(base)
        if not baseline["brc"][prop]:
            raise ValueError(f"Baseline must satisfy {prop}")
        out, _ = adjacency(base)
        topo = topological(base) if prop == "ACC" else None
        if prop == "TRA":
            # The selected input is an equivalence relation, so detaching vertices preserves TRA.
            if not (baseline["brc"]["REF"] and baseline["brc"]["SYM"]):
                raise ValueError("The TRA control requires an equivalence relation")
        rows = []
        for rate in RATES:
            for repetition in range(reps):
                eligible, positive, injected, negative = materialize(base, prop, rate, random, topo, out)
                pos = trial(prop, positive, injected)
                neg = trial(prop, negative, set())
                pos["injected"] = [[ids[x], ids[y]] for x, y in pos["injected"]]
                if pos["example"]:
                    pos["example"] = [ids[v] for v in pos["example"]]
                rows.append({"rate": rate, "repetition": repetition, "eligible": eligible,
                             "positive": pos, "negative": neg,
                             "negative_edits": [[ids[x], ids[y]] for x, y in sorted(base ^ negative)]})
        result["cases"][prop] = {"dataset": dataset, "edge_type": edge_type, "base_pairs": len(base),
                                 "original": trial(prop, base, set()),
                                 "runs": rows}
        print(f"{dataset} {prop} complete", flush=True, file=sys.stderr)
    return result


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--input-dir", type=Path, default=Path(__file__).with_name("schemas"))
    parser.add_argument("--reps", type=int, default=5)
    parser.add_argument("--seed", type=int, default=42)
    args = parser.parse_args()
    if args.reps < 1:
        parser.error("Use at least one repetition")
    print(json.dumps(experiment(args.input_dir, args.reps, args.seed), indent=2))


if __name__ == "__main__":
    main()
