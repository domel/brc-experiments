"""Profile the directed endpoint relations of a CSV export against a PG-Types file."""

import argparse
from collections import Counter, defaultdict
import csv
from datetime import date, datetime
from functools import lru_cache
import json
from pathlib import Path
import sys
from time import perf_counter

from .pgs import BRC, load_schema, property_type
from .relations import compare_walk_scans, profile


SCHEMA_FIXES = {
    "starwars": {"AppearedInType": "AppreadInType"},
    "cord19": {"PAPER_HAS_ABSTRACTCOLLECTIO_TYPE": "PAPER_HAS_ABSTRACTCOLLECTION_TYPE"},
}
DATASETS = (
    "starwars", "pole", "hetio", "mb6", "fib25", "icij", "cord19",
    "twitch", "gwiki", "wordnet", "cidoc-crm", "pygraft", "owl2bench", "brc_demo",
)
RESERVED = {"_id", "_labels", "_start", "_end", "_type"}

# These are explicit decoding hypotheses for columns exported without type suffixes.
EXPORT_TYPE_HINTS = {
    "hetio": {
        "edge.unbiased": "BOOLEAN",
        **{f"edge.{key}": "LIST<STRING>" for key in ("actions", "pubmed_ids", "sources", "subtypes", "urls")},
    },
    "mb6": {
        **{f"node.{key}": "BOOLEAN" for key in ("alpha1", "alpha2", "alpha3", "cropped")},
        **{f"node.{key}": "LIST<STRING>" for key in ("primaryRois", "superLevelRois")},
    },
    "fib25": {
        **{f"node.{key}": "BOOLEAN" for key in ("distal", "proximal", "cropped")},
        **{f"node.{key}": "LIST<STRING>" for key in ("primaryRois", "superLevelRois")},
    },
}


def identifier_field(name):
    return name.split(":", 1)[0]


def column_types(header, overrides):
    positions = {}
    for index, column in enumerate(header):
        key = identifier_field(column)
        if key in RESERVED:
            if key in positions:
                raise ValueError(f"duplicate metadata column {key}")
            positions[key] = index
    if missing := RESERVED - positions.keys():
        raise ValueError(f"missing CSV metadata columns: {', '.join(sorted(missing))}")

    node_columns, edge_columns = [], []
    seen = set()
    for index, column in enumerate(header):
        key, _, declared = column.partition(":")
        if index in positions.values():
            continue
        kind = "node" if index < positions["_start"] else "edge"
        override = f"{kind}.{key}"
        if override in seen:
            raise ValueError(f"duplicate property column {override}")
        seen.add(override)
        value_type = property_type(overrides.get(override, declared or "STRING"))
        (node_columns if kind == "node" else edge_columns).append((index, key, value_type))
    if unknown := overrides.keys() - seen:
        raise ValueError(f"unknown property overrides: {', '.join(sorted(unknown))}")
    return positions, node_columns, edge_columns


def valid_value(value, value_type):
    if value_type.startswith("LIST<"):
        items = json.loads(value) if isinstance(value, str) else value
        child_type = value_type[5:-1]
        return isinstance(items, list) and all(valid_value(item, child_type) for item in items)
    if value_type == "STRING":
        return isinstance(value, str)
    if value_type == "INT":
        if isinstance(value, bool):
            return False
        int(str(value))
    elif value_type == "FLOAT":
        if isinstance(value, bool):
            return False
        float(value)
    elif value_type == "BOOLEAN":
        return str(value).casefold() in {"true", "false"}
    elif value_type == "DATE":
        date.fromisoformat(value)
    elif value_type == "DATETIME":
        datetime.fromisoformat(value.replace("Z", "+00:00"))
    elif value_type == "POINT":
        raise ValueError("POINT decoding requires an explicit export convention")
    return True


def signature(row, columns, line):
    record = []
    for index, key, value_type in columns:
        value = row[index]
        if value == "":
            continue
        if value_type != "STRING":
            try:
                accepts = valid_value(value, value_type)
            except (ValueError, TypeError) as error:
                raise ValueError(f"CSV line {line}: cannot decode {key} as {value_type}") from error
            if not accepts:
                raise ValueError(f"CSV line {line}: cannot decode {key} as {value_type}")
        record.append((key, value_type))
    return tuple(record)


def project(schema, csv_path, overrides, drop_edges=(), retain_types=None):
    """Read a combined, nodes-first CSV export and retain only node IDs and typed pairs."""
    all_node_shapes = tuple(dict.fromkeys(
        shape for variants in schema.nodes.values() for shape in variants
    ))
    endpoint_shapes = tuple(dict.fromkeys((
        *all_node_shapes,
        *(shape for source, _, target in schema.edges.values() for group in (source, target) for shape in group),
    )))
    shape_bits = {shape: 1 << index for index, shape in enumerate(endpoint_shapes)}

    def mask(shapes):
        return sum(shape_bits[shape] for shape in shapes)

    node_masks = tuple(mask(variants) for variants in schema.nodes.values())
    edge_candidates = defaultdict(list)
    open_candidates = []
    for name, (source, edge, target) in schema.edges.items():
        source_mask, target_mask = mask(source), mask(target)
        for shape in edge:
            entry = name, shape, source_mask, target_mask
            if shape.open_labels:
                open_candidates.append(entry)
            else:
                edge_candidates[shape.labels].append(entry)

    @lru_cache(maxsize=4096)
    def node_matches(labels, record):
        rd = dict(record)
        bits = sum(shape_bits[shape] for shape in endpoint_shapes if shape.matches(labels, rd))
        return bits, sum(bool(bits & type_mask) for type_mask in node_masks)

    @lru_cache(maxsize=32768)
    def edge_matches(label, record, source, target):
        labels = frozenset({label})
        rd = dict(record)
        candidates = (*edge_candidates.get(labels, ()), *open_candidates)
        return tuple(dict.fromkeys(
            name for name, shape, source_mask, target_mask in candidates
            if source & source_mask and target & target_mask and shape.matches(labels, rd)
        ))

    ids, node_match_bits = {}, []
    pair_sets = {name: set() for name in schema.edges
                 if retain_types is None or name in retain_types}
    matched = Counter()
    observed_labels = {name: Counter() for name in schema.edges}
    physical = Counter()
    coverage = Counter(nodes=0, edges=0, unmatched_nodes=0, unmatched_edges=0,
                       multi_match_nodes=0, multi_match_edges=0)
    requested_drops = set(drop_edges)
    removed = Counter()
    csv.field_size_limit(sys.maxsize)
    with csv_path.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.reader(stream, strict=True)
        header = next(reader, None)
        if not header:
            raise ValueError("empty CSV file")
        fields, node_columns, edge_columns = column_types(header, overrides)
        for row in reader:
            if not row:
                continue
            line = reader.line_num
            if len(row) != len(header):
                raise ValueError(f"CSV line {line}: expected {len(header)} columns, got {len(row)}")
            node_id = row[fields["_id"]]
            start, end, label = (row[fields[key]] for key in ("_start", "_end", "_type"))
            if node_id:
                if start or end or label or coverage["edges"] or node_id in ids:
                    raise ValueError(f"CSV line {line}: invalid, late or duplicate node row")
                labels = frozenset(filter(None, row[fields["_labels"]].split(":")))
                bits, count = node_matches(labels, signature(row, node_columns, line))
                ids[node_id] = len(node_match_bits)
                node_match_bits.append(bits)
                coverage["nodes"] += 1
                coverage["unmatched_nodes"] += count == 0
                coverage["multi_match_nodes"] += count > 1
                continue
            if not label or start not in ids or end not in ids:
                raise ValueError(f"CSV line {line}: missing edge label or unknown endpoint")
            if (start, end, label) in requested_drops:
                removed[(start, end, label)] += 1
                continue
            x, y = ids[start], ids[end]
            names = edge_matches(label, signature(row, edge_columns, line), node_match_bits[x], node_match_bits[y])
            physical[label] += 1
            coverage["edges"] += 1
            coverage["unmatched_edges"] += not names
            coverage["multi_match_edges"] += len(names) > 1
            for name in names:
                matched[name] += 1
                observed_labels[name][label] += 1
                if name in pair_sets:
                    pair_sets[name].add((x, y))
    if requested_drops - removed.keys():
        raise ValueError("at least one requested edge deletion matched no CSV row")
    mutation = [{"source": x, "target": y, "label": label, "rows_removed": count}
                for (x, y, label), count in sorted(removed.items())]
    return coverage, physical, pair_sets, matched, observed_labels, list(ids), mutation


def run(schema_path, data_path, aliases, overrides, walk_limit, count_all_walks,
        declarations=None, drop_edges=(), benchmark_repeats=0):
    declarations = declarations or {}
    start = perf_counter()
    schema = load_schema(schema_path, aliases)
    if missing := declarations.keys() - schema.edges.keys():
        raise ValueError(f"unknown edge types in declarations: {', '.join(sorted(missing))}")
    declarations = {name: schema.declarations.get(name, frozenset()) | declarations.get(name, frozenset())
                    for name in schema.declarations.keys() | declarations.keys()}
    compile_seconds = perf_counter() - start
    start = perf_counter()
    coverage, physical, pair_sets, matched, observed, ids, mutation = project(
        schema, data_path, overrides, drop_edges)
    projection_seconds = perf_counter() - start
    results = {}
    for name, pairs in pair_sets.items():
        start = perf_counter()
        result = profile(pairs, walk_limit, count_all_walks)
        elapsed = perf_counter() - start
        result["witnesses"] = {key: [ids[v] for v in witness] for key, witness in result["witnesses"].items()}
        results[name] = {"matched_edges": matched[name], "matched_labels": observed[name],
                         "test_seconds": elapsed, **result}
        if benchmark_repeats:
            if walk_limit is not None and result["walks"] > walk_limit:
                results[name]["walk_benchmark"] = {"status": "skipped_due_to_walk_budget"}
            else:
                benchmark = compare_walk_scans(pairs, benchmark_repeats)
                if benchmark["values"] != tuple(result["brc"][p] for p in benchmark["properties"]):
                    raise ValueError(f"benchmark disagrees with the profiler for {name}")
                results[name]["walk_benchmark"] = benchmark
    strict_coverage = not (coverage["unmatched_nodes"] or coverage["unmatched_edges"])
    base_conformance = schema.mode == "LOOSE" or strict_coverage
    checks = {name: {prop: results[name]["brc"][prop] for prop in properties}
              for name, properties in declarations.items()}
    decisions = [base_conformance, *(flag for group in checks.values() for flag in group.values())]
    extended_conformance = False if False in decisions else None if None in decisions else True
    return {
        "schema": schema.name, "schema_path": str(schema_path), "csv_path": str(data_path),
        "graph_mode": schema.mode, "declared_node_types": len(schema.nodes),
        "declared_edge_types": len(schema.edges), "coverage": coverage,
        "physical_edge_labels": physical, "strict_coverage": strict_coverage,
        "base_conformance": base_conformance, "extended_conformance": extended_conformance,
        "declared_brc": checks, "controlled_edge_deletions": mutation,
        "schema_member_aliases": aliases, "column_type_overrides": overrides,
        "walk_limit_per_type": walk_limit, "count_all_walks": count_all_walks,
        "benchmark_repeats": benchmark_repeats,
        "compile_seconds": compile_seconds, "projection_seconds": projection_seconds,
        "edge_types": results,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dataset", choices=DATASETS)
    parser.add_argument("--input-dir", type=Path, default=Path(__file__).with_name("schemas"))
    parser.add_argument("--schema", type=Path)
    parser.add_argument("--csv", type=Path)
    parser.add_argument("--known-schema-fixes", action="store_true")
    parser.add_argument("--export-type-hints", action="store_true")
    parser.add_argument("--column-type", action="append", default=[], metavar="node.KEY=TYPE")
    parser.add_argument("--require", action="append", default=[], metavar="EDGE_TYPE=SYM,ACC")
    parser.add_argument("--drop-edge", action="append", default=[], nargs=3, metavar=("SOURCE", "TARGET", "LABEL"))
    parser.add_argument("--walk-limit", type=int)
    parser.add_argument("--count-all-walks", action="store_true")
    parser.add_argument("--benchmark-repeats", type=int, default=0)
    args = parser.parse_args()
    if args.walk_limit is not None and args.walk_limit < 0:
        parser.error("--walk-limit must be nonnegative")
    if args.benchmark_repeats < 0:
        parser.error("--benchmark-repeats must be nonnegative")
    try:
        explicit_overrides = {}
        for override in args.column_type:
            name, sep, value = override.partition("=")
            if not sep or not name or not value or name in explicit_overrides:
                raise ValueError(f"invalid or duplicate column override {override!r}")
            explicit_overrides[name] = value
        hints = EXPORT_TYPE_HINTS.get(args.dataset, {}) if args.export_type_hints else {}
        overrides = hints | explicit_overrides
        schema = args.schema or args.input_dir / f"{args.dataset}.pgs"
        data = args.csv or args.input_dir / f"{args.dataset}-all.csv"
        aliases = SCHEMA_FIXES.get(args.dataset, {}) if args.known_schema_fixes else {}
        if aliases:
            try:
                load_schema(schema)
            except ValueError:
                pass
            else:
                aliases = {}
        declarations = defaultdict(set)
        for declaration in args.require:
            name, sep, properties = declaration.partition("=")
            requested = set(properties.upper().split(","))
            if not sep or not name or requested - BRC:
                raise ValueError(f"invalid BRC declaration {declaration!r}")
            declarations[aliases.get(name, name)].update(requested)
        report = run(schema, data, aliases, overrides, args.walk_limit, args.count_all_walks,
                     declarations, map(tuple, args.drop_edge), args.benchmark_repeats)
    except (OSError, ValueError, csv.Error) as error:
        parser.exit(2, f"{parser.prog}: {error}\n")
    json.dump(report, sys.stdout, indent=2, sort_keys=True)
    print()


if __name__ == "__main__":
    main()
