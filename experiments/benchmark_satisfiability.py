"""Reproduce the finite-schema satisfiability experiments in Section 6."""

import argparse
import csv
from dataclasses import asdict
from itertools import combinations, product
import json
from pathlib import Path
import platform
from random import Random
import sys
from tempfile import TemporaryDirectory
from time import perf_counter

from .benchmark_validation import DATASETS, INPUT
from .pgs import load_schema
from .profile_brc import run
from .satisfiability import FiniteSchema, brute_force, ntr_types, solve_bounded, solve_smt, validate_witness


def measure(schema, brute=False, expected=None):
    result = {"targets": {}, "cnf_seconds": 0., "smt_seconds": 0.}
    for target in ntr_types(schema):
        start = perf_counter()
        cnf, layouts = solve_bounded(schema, target)
        result["cnf_seconds"] += perf_counter() - start
        start = perf_counter()
        smt = solve_smt(schema, target)
        result["smt_seconds"] += perf_counter() - start
        answers = [cnf, smt]
        if brute:
            answers.append(brute_force(schema, target))
        if any((v is None) != (cnf is None) for v in answers):
            raise ValueError(f"Solvers disagree on witness for {target}")
        if any(v is not None and not validate_witness(schema, target, v) for v in answers):
            raise ValueError(f"Invalid model for {target}")
        result["targets"][target] = {"witness": None if cnf is None else asdict(cnf), "layouts": layouts}
    result["sat"] = all(v["witness"] is not None for v in result["targets"].values())
    if expected is not None and result["sat"] != expected:
        raise ValueError("The graph reduction disagrees with the independently solved formula")
    return result


def shape_key(shape):
    return (tuple(sorted(shape.labels)), tuple(sorted(shape.properties)))


def compile_closed_schema(schema):
    """Compile the exact labelled, closed records needed for corpus NTR cases."""
    vertices = set().union(*schema.nodes.values())
    ends = {s for a, _, b in schema.edges.values() for s in (*a, *b)}
    if schema.mode == "LOOSE":
        vertices |= ends
    shapes = vertices | ends | {e for _, middle, _ in schema.edges.values() for e in middle}
    if any(s.open_labels or s.open_properties or
           any(t == "ANY" or not required for _, t, required in s.properties) for s in shapes):
        raise ValueError("This exact-signature compiler requires closed records with required concrete keys")
    # Exact complete signatures are either identical or have disjoint sets of matches.
    ns = {s: f"n{i}" for i, s in enumerate(sorted(vertices, key=shape_key))}
    edge_shapes = sorted({e for _, elems, _ in schema.edges.values() for e in elems}, key=shape_key)
    es = {s: f"e{i}" for i, s in enumerate(edge_shapes)}
    types = {name: {(ns[x], es[e], ns[y]) for x, e, y in product(a, mid, b)
                    if x in ns and y in ns} for name, (a, mid, b) in schema.edges.items()}
    signatures = {name: shape_key(s) for table in (ns, es) for s, name in table.items()}
    return FiniteSchema(tuple(ns.values()), types, schema.declarations), signatures


def corpus():
    reports = {}
    for name in DATASETS:
        schema = load_schema(INPUT / f"{name}-brc.pgs")
        labels = [set().union(*(shape.labels for shape in group)) for _, group, _ in schema.edges.values()]
        exact = {shape.labels for _, group, _ in schema.edges.values() for shape in group}
        if any(s.open_labels for _, e, _ in schema.edges.values() for s in e) or any(len(x) != 1 for x in exact):
            raise ValueError(f"Unexpected edge-label fragment in {name}")
        ntrs = [name for name, props in schema.declarations.items() if "NTR" in props]
        report = {"mode": schema.mode, "ntr": ntrs, "disjoint_edge_labels": sum(map(len, labels)) == len(set().union(*labels)),
                  "has_record_properties": any(s.properties for group in schema.nodes.values() for s in group)}
        if ntrs:
            finite, signatures = compile_closed_schema(schema)
            report.update(measure(finite), signatures=signatures)
        else:
            report.update(sat=True, empty_model=True)
        reports[name] = report
    return reports


def validate_wordnet(report):
    """Instantiate the component witnesses and check their union with PG-Types."""
    rows = []
    edges = []
    for entry in report["targets"].values():
        part = entry["witness"]
        offset = len(rows)
        for i, name in enumerate(part["nodes"], offset):
            labels, fields = report["signatures"][name]
            if tuple(labels) != ("Resource",) or [tuple(field) for field in fields] != [("uri", "STRING", True)]:
                raise ValueError("Unexpected WordNet witness node signature")
            rows.append((i, ":Resource", f"https://example.org/resource/{i}", "", "", ""))
        for start, end, name in part["edges"]:
            (label,), fields = report["signatures"][name]
            if fields:
                raise ValueError("Unexpected WordNet witness edge properties")
            edges.append(("", "", "", start + offset, end + offset, label))
    with TemporaryDirectory() as temp:
        path = Path(temp) / "witness.csv"
        with path.open("w", newline="") as f:
            writer = csv.writer(f)
            writer.writerow(["_id", "_labels", "uri", "_start", "_end", "_type"])
            writer.writerows(rows)
            writer.writerows(edges)
        result = run(INPUT / "wordnet-brc.pgs", path, {}, {}, None, True)
    if not result["extended_conformance"] or not result["strict_coverage"]:
        raise ValueError("The WordNet witness union must conform in strict mode")
    return result["coverage"]


def small_cases(random):
    # Cross-check explicit counterexamples and random schemas against graph enumeration.
    a, b = ("A", "p", "B"), ("B", "p", "A")
    yield FiniteSchema(("A", "B"), {"w": {a, b}, "t": {a, b}}, {"w": {"NTR"}, "t": {"TRA"}}), False
    yield FiniteSchema(("A", "B"), {"w": {a, b}}, {"w": {"NTR", "SYM"}}), True
    yield FiniteSchema(("A", "B"), {"w": {a}, "v": {b}}, {"w": {"NTR"}}), False
    yield FiniteSchema(("A", "B", "C", "D"),
                       {"w": {a, b}, "v": {("C", "q", "D"), ("D", "q", "C")}},
                       {"w": {"NTR", "SYM"}, "v": {"NTR", "SYM"}}), True
    props = ("REF", "IRF", "SYM", "ANS", "ASM", "ACC", "TRA", "ANT")
    # One physical label per equal-label pair keeps brute-force layouts below 2^10.
    universe = tuple(triple for triple in product(("A", "B"), ("p", "q"), ("A", "B"))
                     if triple[0] != triple[2] or triple[1] == "p")
    for _ in range(120):
        chosen = random.sample(universe, 3)
        types = {t: set(random.sample(chosen, random.randint(1, 3))) for t in ("w", "v", "t")}
        decl = {t: {random.choice(props)} for t in ("w", "v", "t")}
        for t in random.sample(("w", "v"), random.randint(1, 2)):
            decl[t].add("NTR")
        yield FiniteSchema(("A", "B"), types, decl), None


def overlap_case(random, nlabels, overlap):
    labels = tuple(f"e{i}" for i in range(nlabels))
    # Each physical label permits a three-layer chain plus its shortcut.
    layer_pairs = ("AB", "BC", "AC")
    triples = [(pair[0], label, pair[1]) for label in labels for pair in layer_pairs]
    kinds = ("walk", "t1", "t2", "t3")
    types = {kind: set() for kind in kinds}
    for triple in triples:
        owner = random.choice(kinds)
        for kind in kinds:
            if kind == owner or random.random() < overlap:
                types[kind].add(triple)
    decl = {"walk": {"NTR"}, "t1": {"TRA"}, "t2": {"ANT"}, "t3": {"SYM"}}
    shared = sum(sum(t in members for members in types.values()) > 1 for t in triples)
    return FiniteSchema(("A", "B", "C"), types, decl), shared


def random_monotone(random, n, density):
    triples = tuple(combinations(range(n), 3))
    per_sign = round(n * density / 2)
    return [(positive, clause) for positive in (False, True) for clause in random.sample(triples, per_sign)]


def reduction(n, clauses):
    types = {"Walk": {("A", "g", "B"), ("B", "h", "C")}, "ReverseG": {("A", "g", "B"), ("B", "g", "A")}}
    decl = {"Walk": {"NTR"}, "ReverseG": {"SYM"}}
    for i, (positive, clause) in enumerate(clauses):
        fixed = ("B", "g", "A") if positive else ("A", "g", "B")
        variable = {("A", f"t{v}", "B") if positive else ("B", f"f{v}", "A") for v in clause}
        types[f"C{i}"] = {fixed} | variable
        decl[f"C{i}"] = {"SYM"}
    for i in range(n):
        types[f"V{i}"] = {("A", f"t{i}", "B"), ("B", f"f{i}", "A")}
        decl[f"V{i}"] = {"ASM"}
    return FiniteSchema(("A", "B", "C"), types, decl)


def formula_satisfiability(n, clauses):
    import z3

    variables = [z3.Bool(f"v{i}") for i in range(n)]
    solver = z3.Solver()
    for positive, clause in clauses:
        solver.add(z3.Or([variables[i] if positive else z3.Not(variables[i]) for i in clause]))
    result = solver.check()
    if result == z3.unknown:
        raise ValueError("Z3 could not decide the original CNF")
    return result == z3.sat


def monotone_cases(random, reps, settings):
    rows = []
    for n, density in settings:
        for _ in range(reps):
            clauses = random_monotone(random, n, density)
            expected = formula_satisfiability(n, clauses)
            result = measure(reduction(n, clauses), expected=expected)
            rows.append({"variables": n, "clause_ratio": len(clauses) / n,
                         "clauses": len(clauses), **result})
        print(f"Monotone n={n}, m/n={density} complete", flush=True, file=sys.stderr)
    return rows


def experiment(seed, reps):
    import pysat
    import z3

    random = Random(seed)
    reports = {"seed": seed, "reps": reps, "pysat": pysat.__version__,
               "z3": z3.get_version_string(), "platform": platform.platform(),
               "python": platform.python_version(), "corpus": corpus()}
    reports["wordnet_model"] = validate_wordnet(reports["corpus"]["wordnet"])
    print("Corpus complete", flush=True, file=sys.stderr)
    reports["small"] = [measure(s, brute=True, expected=expected) for s, expected in small_cases(random)]
    print("Small-graph oracle complete", flush=True, file=sys.stderr)
    reports["overlap"] = []
    for labels, overlap in product((3, 6, 12), (0., 0.25, 0.5, 0.75, 1.)):
        for _ in range(reps):
            schema, shared = overlap_case(random, labels, overlap)
            reports["overlap"].append({"labels": labels, "share_probability": overlap,
                                       "shared_triples": shared, **measure(schema)})
    print("Overlap experiment complete", flush=True, file=sys.stderr)
    reports["monotone"] = monotone_cases(random, reps, product((24, 48, 64), (2, 4, 6, 8, 10)))
    return reports


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--reps", type=int, default=12)
    parser.add_argument("--transition-only", action="store_true",
                        help="run the denser sample near the observed SAT/UNSAT transition")
    args = parser.parse_args()
    if args.reps < 1:
        parser.error("Use at least one instance per setting")
    if args.transition_only:
        settings = product((48,), (4.5, 5, 5.5))
        result = {"seed": args.seed, "reps": args.reps,
                  "monotone": monotone_cases(Random(args.seed), args.reps, settings)}
    else:
        result = experiment(args.seed, args.reps)
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
