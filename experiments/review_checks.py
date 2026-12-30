"""Check WordNet normalization, corpus counts and validation algorithms. Run as python -m experiments.review_checks."""

import csv
from collections import defaultdict, Counter
from pathlib import Path
from itertools import product
from .improvement_analysis import INPUT, load, save
from .improvement_performance import layered, samples
from .benchmark_validation import index_pairs, walk_check
from .relations import profile
from .reproduce_wordnet import normalize_suffix

BASE = Path("results")
OUT = BASE / "checks"


def wordnet():
    report = load(BASE / "profiles/wordnet.json")
    edges = defaultdict(set)
    uris = {}
    with (INPUT / "wordnet-all.csv").open(newline="") as stream:
        for row in csv.DictReader(stream):
            if row["_id"]:
                uris[row["_id"]] = row["uri"]
            else:
                edges[row["_type"]].add((row["_start"], row["_end"]))
    assert len(edges) == len(report["edge_types"]) == 36
    results = {}
    for name, old in report["edge_types"].items():
        (label,) = old["matched_labels"]
        pairs = {(uris[x], uris[y]) for x, y in edges[label]}
        before = profile(pairs, count_all_walks=True)
        for key in ("pairs", "walks", "brc"):
            assert before[key] == old[key]
        folded = {(normalize_suffix(x), normalize_suffix(y)) for x, y in pairs}
        after = profile(folded, count_all_walks=True)
        changed = [p for p in before["brc"] if before["brc"][p] != after["brc"][p]]
        declared = [p for p in changed if p in report["declared_brc"][name]]
        results[name] = dict(
            before=before, after=after, changed=changed, declared=declared
        )
        if changed:
            print(name, changed, declared)
    for when in ("before", "after"):
        print(
            when,
            Counter(
                (v[when]["brc"]["TRA"], v[when]["walks"] > 0) for v in results.values()
            ),
        )
        print(
            "passed",
            sum(
                v[when]["brc"][p]
                for t, v in results.items()
                for p in report["declared_brc"][t]
            ),
        )
    save(OUT / "folded.json", results)


def ant_violation(pairs, out, inc):
    for x, z in pairs:
        if not out[x].isdisjoint(inc[z]):
            return True
    return False


def compare_ant():
    for n in range(5):
        possible = list(product(range(n), repeat=2))
        for bits in product((False, True), repeat=n * n):
            pairs = {p for p, flag in zip(possible, bits) if flag}
            adj, _, _ = index_pairs(pairs)
            inc = defaultdict(set)
            for x, z in pairs:
                inc[z].add(x)
            assert ant_violation(pairs, adj, inc) == walk_check(adj, True)[0]
    rows = []
    for k in (10, 30, 100, 300, 1000, 2000, 3000):
        for high in (False, True):
            pairs = layered(k, high)
            adj, _, w = index_pairs(pairs)
            inc = defaultdict(set)
            for x, z in pairs:
                inc[z].add(x)
            probes = sum(min(len(adj[x]), len(inc[z])) for x, z in pairs)
            times = samples(
                {
                    "walk": (lambda: walk_check(adj, True), (False, w)),
                    "intersection": (lambda: ant_violation(pairs, adj, inc), False),
                },
                15,
                3,
            )
            print(k, w, probes, *(round(t["median"] * 1000, 4) for t in times.values()))
            rows.append(dict(k=k, walks=w, probes=probes, times=times))
    save(OUT / "ant.json", rows)


def checks():
    ds = load(BASE / "endpoint-guarantees.json")["datasets"]
    counts = Counter()
    for graph, types in ds.items():
        data = load(BASE / "profiles" / (graph + ".json"))
        for name, item in types.items():
            for p, ok in data["declared_brc"].get(name, {}).items():
                counts[p, p in item["guaranteed_declared"], item["walks"] > 0, ok] += 1
    print(counts)
    print("Total", sum(counts.values()))


def time_acc(uri):
    """Use a fresh, empty benchmark database. Leaves the 100-node cycle in place."""
    from neo4j import GraphDatabase

    with GraphDatabase.driver(uri, auth=None) as d, d.session(database="neo4j") as s:
        if s.run("MATCH (n) RETURN count(n)").single()[0]:
            raise ValueError("ACC test requires an empty database")
        print(
            s.run("CALL dbms.components() YIELD versions RETURN versions").single()[0]
        )
        q = "RETURN NOT EXISTS { MATCH (x)-[:T*1..]->(x) } AS acyclic"

        def check():
            return s.run(q).single(strict=True)[0]

        assert check()
        s.run("UNWIND range(0,99) AS i CREATE (:V {id:i})").consume()
        s.run("MATCH (a:V),(b:V) WHERE a.id+1=b.id CREATE (a)-[:T]->(b)").consume()
        data = {"query": q, "path": samples({"ACC": (check, True)}, 15, 3)}
        s.run("MATCH (a:V {id:99}),(b:V {id:0}) CREATE (a)-[:T]->(b)").consume()
        data["cycle"] = samples({"ACC": (check, False)}, 15, 3)
        print(data)
        save(OUT / "acc.json", data)


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--neo4j", help="Optional empty test database for ACC (creates a cycle)"
    )
    parser.add_argument("out", nargs="?", type=Path, default=BASE)
    args = parser.parse_args()
    BASE = args.out
    OUT = BASE / "checks"
    checks()
    wordnet()
    compare_ant()
    if args.neo4j:
        time_acc(args.neo4j)
