"""Verify the nine BRCs on all relations over at most four labeled vertices."""

import argparse
from concurrent.futures import ProcessPoolExecutor
import csv
from functools import cached_property, partial
from itertools import product
import json
from pathlib import Path
import sys

from brc_classes import PROPERTIES, truth_profile
from .relations import profile

PROPS = tuple(PROPERTIES)
BITS = {prop: 1 << i for i, prop in enumerate(PROPS)}


def cases():
    for size in range(5):
        positions = tuple(product(range(size), repeat=2))
        for mask in range(1 << len(positions)):
            yield size, {(x, y) for i, (x, y) in enumerate(positions) if (mask >> i) & 1}


def reference(size, pairs):
    return sum(BITS[p] for p in truth_profile(range(size), pairs))


def expected_profiles():
    expected = [reference(size, pairs) for size, pairs in cases()]
    return expected


def compare(name, actual, expected, **options):
    if len(actual) != len(expected) or set(actual) != set(range(len(expected))):
        raise ValueError(f"{name}: missing or unexpected relation IDs")
    differences = [{"case": i, "expected": expect, "actual": actual[i]}
                   for i, expect in enumerate(expected) if expect != actual[i]]
    print(json.dumps({"engine": name, **options, "relations": len(expected),
                      "checks": len(expected) * len(PROPS), "differences": differences}, indent=2))
    if differences:
        raise SystemExit(1)


def python_results():
    for i, (_, pairs) in enumerate(cases()):
        flags = profile(pairs)["brc"]
        if any(type(v) is not bool for v in flags.values()):
            raise ValueError(f"Unresolved Python check in case {i}")
        yield i, sum(BITS[p] for p, good in flags.items() if good)


SQL = """
WITH RECURSIVE
 active AS (SELECT cid, x AS v FROM e UNION SELECT cid, y FROM e),
 reciprocal AS (SELECT a.cid,a.x,a.y FROM e a JOIN e b
                ON a.cid=b.cid AND a.x=b.y AND a.y=b.x),
 missing AS (SELECT a.cid FROM e a LEFT JOIN reciprocal b
             ON a.cid=b.cid AND a.x=b.x AND a.y=b.y WHERE b.cid IS NULL),
 walked AS (SELECT DISTINCT a.cid,a.x,b.y FROM e a JOIN e b
            ON a.cid=b.cid AND a.y=b.x),
 open_walk AS (SELECT DISTINCT w.cid FROM walked w LEFT JOIN e s
               ON w.cid=s.cid AND w.x=s.x AND w.y=s.y WHERE s.cid IS NULL),
 closed_walk AS (SELECT DISTINCT w.cid FROM walked w JOIN e s
                 ON w.cid=s.cid AND w.x=s.x AND w.y=s.y),
 reach(cid,x,y) AS (
     SELECT cid,x,y FROM e
     UNION SELECT r.cid,r.x,p.y FROM reach r JOIN e p ON r.cid=p.cid AND r.y=p.x
 ),
 failures AS (
     SELECT a.cid, {REF} AS bit FROM active a LEFT JOIN e s
     ON a.cid=s.cid AND a.v=s.x AND a.v=s.y WHERE s.cid IS NULL
     UNION ALL SELECT cid, {SYM} FROM missing
     UNION ALL SELECT cid, {TRA} FROM open_walk
     UNION ALL SELECT cid, {IRF} FROM e WHERE x=y
     UNION ALL SELECT cid, {ANS} FROM reciprocal WHERE x<>y
     UNION ALL SELECT cid, {ASM} FROM reciprocal
     UNION ALL SELECT cid, {ACC} FROM reach WHERE x=y
     UNION ALL SELECT c.cid, {NTR} FROM c LEFT JOIN open_walk w ON c.cid=w.cid WHERE w.cid IS NULL
     UNION ALL SELECT cid, {ANT} FROM closed_walk
 )
 SELECT c.cid, {full} - coalesce(bit_or(f.bit),0) AS profile
 FROM c LEFT JOIN failures f ON c.cid=f.cid GROUP BY c.cid
"""


def sql_results():
    import duckdb
    import pyarrow as pa

    left, right, case_ids = [], [], []
    for cid, (_, pairs) in enumerate(cases()):
        for x, y in pairs:
            case_ids.append(cid)
            left.append(x)
            right.append(y)
    with duckdb.connect(config={"threads": "2"}) as con:
        con.register("e", pa.table({"cid": case_ids, "x": left, "y": right}))
        con.execute(f"CREATE VIEW c AS SELECT range AS cid FROM range({cid+1})")
        return dict(con.execute(SQL.format(full=sum(BITS.values()), **BITS)).fetchall())


def neo4j_input(directory):
    directory.mkdir(parents=True, exist_ok=True)
    with (directory / "nodes.csv").open("w", newline="") as nodes, (
        directory / "edges.csv"
    ).open("w", newline="") as edges:
        n, e = csv.writer(nodes), csv.writer(edges)
        n.writerow(["key:ID", "cid:int", ":LABEL"])
        e.writerow([":START_ID", ":END_ID", ":TYPE"])
        for cid, (size, pairs) in enumerate(cases()):
            root = f"c{cid}"
            n.writerow([root, cid, "RelationCase"])
            n.writerows([f"{root}-{i}", "", "Vertex"] for i in range(size))
            e.writerows([root, f"{root}-{i}", "OWNS"] for i in range(size))
            e.writerows([f"{root}-{x}", f"{root}-{y}", "P"] for x, y in sorted(pairs))


CYPHER_CHECKS = {
    "REF": """NOT EXISTS { MATCH (c)-[:OWNS]->(x)
                 WHERE EXISTS { MATCH (x)-[:P]-() } AND NOT EXISTS { MATCH (x)-[:P]->(x) } }""",
    "SYM": """NOT EXISTS { MATCH (c)-[:OWNS]->(x)-[:P]->(y)
                 WHERE NOT EXISTS { MATCH (y)-[:P]->(x) } }""",
    "TRA": """NOT EXISTS { MATCH (c)-[:OWNS]->(x)-[:P]->(y)
                 MATCH (y)-[:P]->(z) WHERE NOT EXISTS { MATCH (x)-[:P]->(z) } }""",
    "IRF": """NOT EXISTS { MATCH (c)-[:OWNS]->(x)-[:P]->(x) }""",
    "ANS": """NOT EXISTS { MATCH (c)-[:OWNS]->(x)-[:P]->(y)
                 WHERE x<>y AND EXISTS { MATCH (y)-[:P]->(x) } }""",
    "ASM": """NOT EXISTS { MATCH (c)-[:OWNS]->(x)-[:P]->(y)
                 WHERE EXISTS { MATCH (y)-[:P]->(x) } }""",
    "ACC": """NOT EXISTS { MATCH (c)-[:OWNS]->(x) MATCH (x)-[:P*1..4]->(x) }""",
    "NTR": """EXISTS { MATCH (c)-[:OWNS]->(x)-[:P]->(y)
                 MATCH (y)-[:P]->(z) WHERE NOT EXISTS { MATCH (x)-[:P]->(z) } }""",
    "ANT": """NOT EXISTS { MATCH (c)-[:OWNS]->(x)-[:P]->(y)
                 MATCH (y)-[:P]->(z) WHERE EXISTS { MATCH (x)-[:P]->(z) } }""",
}


def cypher_results(uri):
    from neo4j import GraphDatabase

    columns = ",".join(f"{expression} AS {prop}" for prop, expression in CYPHER_CHECKS.items())
    query = "MATCH (c:RelationCase) RETURN c.cid AS cid, " + columns
    with GraphDatabase.driver(uri, auth=None) as driver, driver.session(database="neo4j") as session:
        return {r["cid"]: sum(BITS[p] for p in PROPS if r[p]) for r in session.run(query)}


SHAPES = """
@prefix sh: <http://www.w3.org/ns/shacl#> .
@prefix ex: <urn:brc:> .
ex:REF sh:targetSubjectsOf ex:p ; sh:targetObjectsOf ex:p ;
    sh:path [ sh:zeroOrOnePath ex:p ] ; sh:equals ex:p .
ex:SYM sh:targetSubjectsOf ex:p ; sh:targetObjectsOf ex:p ;
    sh:path [ sh:inversePath ex:p ] ; sh:equals ex:p .
ex:TRA sh:targetSubjectsOf ex:p ; sh:targetObjectsOf ex:p ;
    sh:path [ sh:alternativePath ( ex:p (ex:p ex:p) ) ] ; sh:equals ex:p .
ex:ASM sh:targetSubjectsOf ex:p ; sh:targetObjectsOf ex:p ;
    sh:path [ sh:inversePath ex:p ] ; sh:disjoint ex:p .
ex:ACC sh:targetSubjectsOf ex:p ; sh:targetObjectsOf ex:p ;
    sh:path [ sh:inversePath [ sh:zeroOrMorePath ex:p ] ] ; sh:disjoint ex:p .
ex:ANT sh:targetSubjectsOf ex:p ; sh:targetObjectsOf ex:p ;
    sh:path ( ex:p ex:p ) ; sh:disjoint ex:p .
ex:IRF sh:targetNode ex:batch ; sh:sparql [ sh:select '''
    PREFIX ex: <urn:brc:>
    SELECT DISTINCT $this ?value WHERE {
        $this ex:case ?value . ?value ex:vertex ?x . ?x ex:p ?x
    }''' ] .
ex:ANS sh:targetNode ex:batch ; sh:sparql [ sh:select '''
    PREFIX ex: <urn:brc:>
    SELECT DISTINCT $this ?value WHERE {
        $this ex:case ?value . ?value ex:vertex ?x . ?x ex:p ?y . ?y ex:p ?x .
        FILTER (?x != ?y)
    }''' ] .
ex:NTR sh:targetNode ex:batch ; sh:sparql [ sh:select '''
    PREFIX ex: <urn:brc:>
    SELECT $this ?value WHERE {
        $this ex:case ?value .
        FILTER NOT EXISTS {
            ?value ex:vertex ?x . ?x ex:p ?y . ?y ex:p ?z .
            FILTER NOT EXISTS { ?x ex:p ?z }
        }
    }''' ] .
"""


def rdf_batch(batch, sparql_engine="rdflib"):
    from pyshacl import validate
    from rdflib import Graph, Namespace
    from rdflib.namespace import RDF, SH

    ex = Namespace("urn:brc:")
    if sparql_engine == "oxigraph":
        from pyoxigraph import NamedNode, Quad, Store, Variable
        from rdflib import URIRef
        from rdflib import Variable as RDFVariable
        from rdflib.query import Result

        class QueryGraph(Graph):
            # Only the SPARQL evaluation is delegated. pySHACL still runs
            # the Core constraints and constructs the full validation report.
            @cached_property
            def query_store(self):
                store = Store()
                store.extend(Quad(*(NamedNode(str(term)) for term in triple))
                             for triple in self)
                return store

            def query(self, query_object, *, initBindings):
                rows = self.query_store.query(
                    query_object,
                    substitutions={Variable(str(var)): NamedNode(str(node))
                                   for var, node in initBindings.items()})
                result = Result("SELECT")
                result.vars = [RDFVariable(v.value) for v in rows.variables]
                result.bindings = [{v: URIRef(term.value)
                                    for v, term in zip(result.vars, row) if term is not None}
                                   for row in rows]
                return result

        graph = QueryGraph()
    else:
        graph = Graph()
    source_cases, focus_cases = {}, {}
    for cid, (size, pairs) in batch:
        case = ex[f"c{cid}"]
        nodes = [ex[f"c{cid}-{i}"] for i in range(size)]
        source_cases[case] = cid
        focus_cases.update((node, cid) for node in nodes)
        graph.add((ex.batch, ex.case, case))
        for node in nodes:
            graph.add((case, ex.vertex, node))
        for x, y in pairs:
            graph.add((nodes[x], ex.p, nodes[y]))
    shapes = Graph().parse(data=SHAPES, format="turtle")
    _, validation, _ = validate(graph, shacl_graph=shapes, inference="none", inplace=True)
    violations = {cid: 0 for cid, _ in batch}
    for result in validation.subjects(RDF.type, SH.ValidationResult):
        source = validation.value(result, SH.sourceShape)
        if source is None or str(source)[len(str(ex)):] not in BITS:
            raise ValueError(f"Unexpected SHACL report from {source}")
        prop = str(source)[len(str(ex)):]
        focus = validation.value(result, SH.focusNode)
        cid = (source_cases[validation.value(result, SH.value)] if focus == ex.batch
               else focus_cases[focus])
        violations[cid] |= BITS[prop]
    return {cid: sum(BITS.values()) - mask for cid, mask in violations.items()}


def shacl_results(workers, sparql_engine):
    from itertools import islice

    options = enumerate(cases())
    batches = iter(lambda: list(islice(options, 512)), [])
    with ProcessPoolExecutor(max_workers=workers) as pool:
        answer = {}
        worker = partial(rdf_batch, sparql_engine=sparql_engine)
        for index, result in enumerate(pool.map(worker, batches), start=1):
            answer.update(result)
            if index % 32 == 0:
                print(f"SHACL checked {len(answer)} relations", file=sys.stderr)
    return answer


def check_bitset(path, expected):
    report = json.loads(path.read_text())
    sizes = {}
    for size, flags in zip((size for size, _ in cases()), expected, strict=True):
        sizes.setdefault(flags, size)
    if sizes != {w["code"]: w["min_size"] for w in report["profiles"]}:
        raise ValueError("The bitset and Python profile sets or witness bounds differ")
    for witness in report["profiles"]:
        n = witness["min_size"]
        pairs = {(i, j) for i, j in product(range(n), repeat=2)
                 if witness["witness_mask"] & (1 << (i*n+j))}
        if reference(n, pairs) != witness["code"]:
            raise ValueError(f"Invalid bitset witness: {witness}")
    bounds = [0] * 6
    exact = set(sizes)
    keys = [{p for p in exact if p & decl == decl} for decl in range(512)]
    implications = 0
    for left in keys:
        for right in keys:
            difference = left - right
            if difference:
                bounds[min(sizes[p] for p in difference)] += 1
            else:
                implications += 1
    if (implications != report["implications"] or
            bounds != report["smallest_counterexamples_by_size"] or
            max(i for i, count in enumerate(bounds) if count) != report["max_smallest_counterexample"]):
        raise ValueError("The bitset and Python implication matrices differ")
    print(json.dumps({"profiles": len(sizes), "declaration_pairs": 512 ** 2,
                      "declaration_classes": len({frozenset(k) for k in keys}),
                      "matched": True, "implications": implications,
                      "smallest_counterexamples_by_size": bounds}, indent=2))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("backend", choices=("python", "sql", "shacl", "cypher", "neo4j-input", "bitset"))
    parser.add_argument("--uri", default="bolt://127.0.0.1:7687")
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--sparql-engine", choices=("rdflib", "oxigraph"), default="oxigraph")
    parser.add_argument("--neo4j-dir", type=Path)
    parser.add_argument("--bitset-report", type=Path)
    args = parser.parse_args()
    if args.backend == "neo4j-input":
        if not args.neo4j_dir:
            parser.error("--neo4j-dir is required")
        neo4j_input(args.neo4j_dir)
        return
    expected = expected_profiles()
    if args.backend == "bitset":
        if not args.bitset_report:
            parser.error("--bitset-report is required")
        check_bitset(args.bitset_report, expected)
        return
    backends = {"python": lambda: dict(python_results()), "sql": sql_results,
                "shacl": lambda: shacl_results(args.workers, args.sparql_engine),
                "cypher": lambda: cypher_results(args.uri)}
    options = {"sparql_engine": args.sparql_engine} if args.backend == "shacl" else {}
    compare(args.backend, backends[args.backend](), expected, **options)


if __name__ == "__main__":
    main()
