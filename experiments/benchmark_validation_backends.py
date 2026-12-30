"""Compare Boolean tests on the same projected relation in DuckDB and Neo4j.

The Neo4j URI is optional. Supply a fresh disposable database with no existing
BRCRuntime nodes. The loader adds its own nodes, relationships and index.
"""

import argparse
import csv
import json
import os
from pathlib import Path
from random import Random
from time import perf_counter

from .benchmark_validation import INPUT
from .pgs import load_schema
from .profile_brc import EXPORT_TYPE_HINTS, project

CASES = {
    "pole": "FamilyRelType",
    "mb6": "SynapseToType",
    "owl2bench": "Edge_ACA_sharesCourseWith",
    "icij": "OfficerOfType",
}

SQL_NO_REVERSE = """EXISTS (SELECT 1 FROM pairs p JOIN pairs q
                    ON p.x=q.y AND p.y=q.x {filter})"""
SQL_WALK = """SELECT 1 FROM pairs a JOIN pairs b ON a.y=b.x
              WHERE {negation} EXISTS (SELECT 1 FROM pairs c WHERE c.x=a.x AND c.y=b.y)"""
SQL_OPEN, SQL_CLOSED = (SQL_WALK.format(negation=negation) for negation in ("NOT", ""))
SQL = {
    "REF": """SELECT NOT EXISTS (
                SELECT 1 FROM (SELECT x AS v FROM pairs UNION SELECT y FROM pairs) active
                WHERE NOT EXISTS (SELECT 1 FROM pairs WHERE x=v AND y=v))""",
    "IRF": "SELECT NOT EXISTS (SELECT 1 FROM pairs WHERE x=y)",
    "SYM": """SELECT NOT EXISTS (SELECT 1 FROM pairs p WHERE NOT EXISTS
                                  (SELECT 1 FROM pairs q WHERE p.x=q.y AND p.y=q.x))""",
    "ANS": "SELECT NOT " + SQL_NO_REVERSE.format(filter="WHERE p.x<>p.y"),
    "ASM": "SELECT NOT " + SQL_NO_REVERSE.format(filter=""),
    "ACC": """WITH RECURSIVE reach(x,y) AS (
                SELECT x,y FROM pairs
                UNION SELECT r.x,p.y FROM reach r JOIN pairs p ON r.y=p.x
              )
              SELECT NOT EXISTS (SELECT 1 FROM reach WHERE x=y)""",
    "TRA": f"SELECT NOT EXISTS ({SQL_OPEN})",
    "NTR": f"SELECT EXISTS ({SQL_OPEN})",
    "ANT": f"SELECT NOT EXISTS ({SQL_CLOSED})",
}

# The two queries in Section 4.6, with physical type T substituted per projection.
CYPHER = {
    "ASM": """
        MATCH (x)-[:{rel}]->(y)
        WHERE (y)-[:{rel}]->(x)
        RETURN count(*) = 0 AS ok
    """,
    "TRA": """
        MATCH (x)-[:{rel}]->(y)
        MATCH (y)-[:{rel}]->(z)
        WHERE NOT (x)-[:{rel}]->(z)
        RETURN count(*) = 0 AS ok
    """,
}


def timed_queries(queries, run, expected, repeats):
    keys = list(queries)
    rng = Random(42)
    times = {key: [] for key in keys}
    for i in range(repeats + 1):
        rng.shuffle(keys)
        for key in keys:
            start = perf_counter()
            result = run(queries[key])
            elapsed = perf_counter() - start
            if result != expected[key]:
                raise ValueError(f"{key}: expected {expected[key]}, got {result}")
            if i:
                times[key].append(elapsed)
    return times


def sql_benchmark(pairs, expected, repeats):
    import duckdb
    import numpy as np
    import pyarrow as pa

    with duckdb.connect(config={"threads": "1"}) as conn:
        edges = np.array(pairs, dtype=np.int64)
        conn.register("endpoints", pa.table({"x": edges[:, 0], "y": edges[:, 1]}))
        start = perf_counter()
        conn.execute("CREATE TABLE pairs AS SELECT * FROM endpoints")
        setup = perf_counter() - start
        def execute(sql):
            # Evaluate the inexpensive cycle witness query first, without materializing reachability.
            if sql == SQL["ACC"] and not conn.execute(SQL["ASM"]).fetchone()[0]:
                return False
            return conn.execute(sql).fetchone()[0]

        return {"version": duckdb.__version__, "threads": 1, "load_seconds": setup,
                "test_seconds": timed_queries(SQL, execute, expected, repeats)}


def cypher_benchmark(driver, case, pairs, expected, repeats):
    relation = f"BENCH_{case.upper()}"
    with driver.session(database="neo4j") as session:
        if session.run("MATCH (n:BRCRuntime) WHERE n.case=$case RETURN count(n)", case=case).single()[0]:
            raise ValueError("Use a fresh disposable database for another run")
        session.run("CREATE INDEX brc_runtime IF NOT EXISTS FOR (n:BRCRuntime) ON (n.case,n.v)").consume()
        session.run("CALL db.awaitIndexes()").consume()
        start = perf_counter()
        nodes = sorted({x for pair in pairs for x in pair})
        for offset in range(0, len(nodes), 20_000):
            session.run(
                "UNWIND $nodes AS value CREATE (:BRCRuntime {case:$case,v:value})",
                case=case, nodes=nodes[offset:offset+20_000],
            ).consume()
        for offset in range(0, len(pairs), 10_000):
            session.run(
                f"""UNWIND $pairs AS p
                MATCH (x:BRCRuntime {{case:$case,v:p[0]}})
                MATCH (y:BRCRuntime {{case:$case,v:p[1]}})
                CREATE (x)-[:{relation}]->(y)""",
                case=case, pairs=pairs[offset:offset+10_000],
            ).consume()
        setup = perf_counter() - start
    return cypher_queries(driver, case, len(pairs), expected, repeats) | {
        "load_seconds": setup, "loader": "indexed_properties",
    }


def cypher_queries(driver, case, pair_count, expected, repeats):
    relation = f"BENCH_{case.upper()}"
    queries = {code: cypher.format(rel=relation) for code, cypher in CYPHER.items()}
    with driver.session(database="neo4j") as session:
        count = session.run(f"MATCH ()-[r:{relation}]->() RETURN count(r)").single()[0]
        if count != pair_count:
            raise ValueError("Neo4j import changed the number of pairs")
        return {"version": session.run("CALL dbms.components() YIELD versions RETURN versions[0]").single()[0],
                "test_seconds": timed_queries(
                    queries, lambda cypher: session.run(cypher).single(strict=True)[0], expected, repeats)}


def write_bulk_csv(directory, dataset, pairs):
    directory.mkdir(parents=True, exist_ok=True)
    with (directory / "nodes.csv").open("w", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["node:ID"])
        writer.writerows((node,) for node in sorted({v for pair in pairs for v in pair}))
    with (directory / "pairs.csv").open("w", newline="") as f:
        writer = csv.writer(f)
        writer.writerow([":START_ID", ":END_ID", ":TYPE"])
        writer.writerows((x, y, f"BENCH_{dataset.upper()}") for x, y in pairs)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dataset", choices=CASES)
    parser.add_argument("report", type=Path, help="matching Python full-corpus report")
    parser.add_argument("--neo4j-uri", help="optional disposable Neo4j instance")
    bulk = parser.add_mutually_exclusive_group()
    bulk.add_argument("--prepare-bulk", type=Path, help="write neo4j-admin import CSVs and measure DuckDB")
    bulk.add_argument("--bulk-loaded", action="store_true", help="take a DuckDB result JSON and query the preloaded Neo4j store")
    parser.add_argument("--repeats", type=int, default=5)
    args = parser.parse_args()
    dataset = args.dataset
    report = json.loads(args.report.read_text())
    if report["dataset"] != dataset or args.repeats < 1:
        parser.error("A matching report and a positive repetition count are required")
    case = CASES[dataset]
    if args.bulk_loaded:
        if not args.neo4j_uri or "duckdb" not in report:
            parser.error("--bulk-loaded requires --neo4j-uri and a DuckDB result JSON")
        results = report
    else:
        schema = load_schema(INPUT / f"{dataset}-brc.pgs")
        _, _, projections, _, _, _, _ = project(
            schema, INPUT / f"{dataset}-all.csv", EXPORT_TYPE_HINTS.get(dataset, {}))
        pairs = sorted(projections[case])
        del projections
        row = report["edge_types"][case]
        if row["pairs"] != len(pairs):
            raise ValueError("Projection and report have different numbers of pairs")
        expected = {key: item["passes"] for key, item in row["checks"].items()}
        if args.prepare_bulk:
            if args.neo4j_uri:
                parser.error("--prepare-bulk writes files for an offline import")
            write_bulk_csv(args.prepare_bulk, dataset, pairs)
        results = {"dataset": dataset, "edge_type": case, "pairs": len(pairs), "walks": row["walks"],
                   "expected": expected, "repeats": args.repeats,
                   "duckdb": sql_benchmark(pairs, expected, args.repeats)}
    if args.neo4j_uri:
        from neo4j import GraphDatabase

        auth = ("neo4j", os.environ["BRC_NEO4J_PASSWORD"]) if "BRC_NEO4J_PASSWORD" in os.environ else None
        with GraphDatabase.driver(args.neo4j_uri, auth=auth) as driver:
            if args.bulk_loaded:
                results["neo4j"] = cypher_queries(
                    driver, dataset, results["pairs"], results["expected"], results["repeats"])
                results["neo4j"]["loader"] = "neo4j-admin import full"
            else:
                results["neo4j"] = cypher_benchmark(driver, dataset, pairs, expected, args.repeats)
    print(json.dumps(results, indent=2))


if __name__ == "__main__":
    main()
