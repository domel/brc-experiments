"""Round-trip every CSV cell through an explicit RDF edge-resource mapping.

N-Triples contains a header literal carrying the CSV column/type declarations,
one resource per node/edge row, IRI-valued identifiers and endpoints, and literal
values for labels and properties. Row ordinals retain parallel edge identity.
The decoder streams grouped triples and uses a disk-backed sort for arbitrary
triple order. Lossy export omits every 100th edge row.
"""

import argparse
import csv
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
import sys
from tempfile import TemporaryDirectory
from urllib.parse import quote, unquote

from pyoxigraph import parse, RdfFormat, NamedNode

from .benchmark_validation import DATASETS, INPUT
from .pgs import load_schema
from .profile_brc import EXPORT_TYPE_HINTS, identifier_field, project
from .relations import profile

BASE = 'urn:brc:roundtrip:'


def binary_hash(path):
    digest = sha256()
    with path.open('rb') as stream:
        for block in iter(lambda: stream.read(1024*1024), b''):
            digest.update(block)
    return digest.hexdigest()


def encode(source, destination):
    csv.field_size_limit(sys.maxsize)
    with source.open(encoding='utf-8-sig',newline='') as f, destination.open('w') as out:
        reader = csv.reader(f)
        header = next(reader)
        fields = [identifier_field(c) for c in header]
        identifiers = {i for i,key in enumerate(fields) if key in ('_id','_start','_end')}
        out.write(f'<{BASE}schema> <{BASE}header> {json.dumps(json.dumps(header),ensure_ascii=False)} .\n')
        rows = 0
        for ordinal,row in enumerate(reader):
            if not row:
                continue
            subject = f'<{BASE}row:{ordinal}>'
            for i,value in enumerate(row):
                if not value:
                    continue
                obj = (f'<{BASE}id:{quote(value,safe="")}>' if i in identifiers
                       else json.dumps(value,ensure_ascii=False))
                out.write(f'{subject} <{BASE}column:{i}> {obj} .\n')
            rows += 1
    return rows


class UnorderedRDF(Exception):
    pass


def decode_ordered(source, lossless, lossy):
    with lossless.open('w',newline='') as complete, lossy.open('w',newline='') as filtered:
        writers = (csv.writer(complete),csv.writer(filtered))
        row, current, edge_count, dropped = None, None, 0, 0
        header, last_ordinal = None, -1
        def flush():
            nonlocal edge_count,dropped
            if row is None:
                return
            writers[0].writerow(row)
            if not row[node_column]:
                edge_count += 1
                if edge_count % 100 == 0:
                    dropped += 1
                    return
            writers[1].writerow(row)
        for triple in parse(path=str(source),format=RdfFormat.N_TRIPLES):
            if triple.predicate.value == BASE+'header':
                if current is not None:
                    raise UnorderedRDF()
                header = json.loads(triple.object.value)
                node_column = [identifier_field(c) for c in header].index('_id')
                for writer in writers:
                    writer.writerow(header)
                continue
            if header is None:
                raise UnorderedRDF()
            if triple.subject != current:
                ordinal = int(triple.subject.value.removeprefix(BASE+'row:'))
                if ordinal <= last_ordinal:
                    raise UnorderedRDF()
                last_ordinal = ordinal
                flush()
                current, row = triple.subject, ['']*len(header)
            col = int(triple.predicate.value.removeprefix(BASE+'column:'))
            obj = triple.object
            row[col] = unquote(obj.value.removeprefix(BASE+'id:')) if isinstance(obj,NamedNode) else obj.value
        flush()
    return dropped


def decode_unordered(source, lossless, lossy):
    """RDF graph order is immaterial; row ordinals restore the CSV ordering."""
    with TemporaryDirectory(prefix='brc-rdf-sort-') as work, sqlite3.connect(str(Path(work)/'cells.db')) as conn:
        conn.execute('CREATE TABLE cells (r INTEGER, c INTEGER, value TEXT, PRIMARY KEY(r,c)) WITHOUT ROWID')
        pending, header = [], None
        for triple in parse(path=str(source),format=RdfFormat.N_TRIPLES):
            if triple.predicate.value == BASE+'header':
                header = json.loads(triple.object.value)
                continue
            ordinal = int(triple.subject.value.removeprefix(BASE+'row:'))
            col = int(triple.predicate.value.removeprefix(BASE+'column:'))
            obj = triple.object
            value = unquote(obj.value.removeprefix(BASE+'id:')) if isinstance(obj,NamedNode) else obj.value
            pending.append((ordinal,col,value))
            if len(pending) >= 10000:
                conn.executemany('INSERT OR REPLACE INTO cells VALUES (?,?,?)',pending)
                pending.clear()
        conn.executemany('INSERT OR REPLACE INTO cells VALUES (?,?,?)',pending)
        if header is None:
            raise ValueError('Missing RDF column declarations')
        node_column = [identifier_field(c) for c in header].index('_id')
        with lossless.open('w',newline='') as complete, lossy.open('w',newline='') as filtered:
            writers = (csv.writer(complete),csv.writer(filtered))
            for writer in writers:
                writer.writerow(header)
            current, row, edge_count, dropped = None, None, 0, 0
            def flush():
                nonlocal edge_count, dropped
                if row is None:
                    return
                writers[0].writerow(row)
                if not row[node_column]:
                    edge_count += 1
                    if edge_count % 100 == 0:
                        dropped += 1
                        return
                writers[1].writerow(row)
            for ordinal,col,value in conn.execute('SELECT r,c,value FROM cells ORDER BY r,c'):
                if ordinal != current:
                    flush()
                    current, row = ordinal, ['']*len(header)
                row[col] = value
            flush()
        return dropped


def decode(source, lossless, lossy):
    try:
        return decode_ordered(source,lossless,lossy)
    except UnorderedRDF:
        return decode_unordered(source,lossless,lossy)


def canonical_hash(path):
    digest = sha256()
    with path.open(encoding='utf-8-sig',newline='') as f:
        for row in csv.reader(f):
            if row:
                digest.update(json.dumps(row,ensure_ascii=False,separators=(',',':')).encode())
                digest.update(b'\n')
    return digest.hexdigest()


def benchmark(dataset):
    source = INPUT/f'{dataset}-all.csv'
    schema = load_schema(INPUT/f'{dataset}-brc.pgs')
    overrides = EXPORT_TYPE_HINTS.get(dataset,{})
    with TemporaryDirectory(prefix='brc-rdf-') as work:
        work = Path(work)
        rdf, complete, lossy = (work/name for name in ('graph.nt','complete.csv','lossy.csv'))
        rows = encode(source,rdf)
        rdf_bytes = rdf.stat().st_size
        rdf_sha256 = binary_hash(rdf)
        dropped = decode(rdf,complete,lossy)
        original_hash, restored_hash = canonical_hash(source),canonical_hash(complete)
        assert original_hash == restored_hash
        original = project(schema,source,overrides)
        restored = project(schema,complete,overrides)
        assert original[:6] == restored[:6]
        restored_flags = {name: profile(pairs)['brc'] for name,pairs in restored[2].items()}
        del restored
        filtered = project(schema,lossy,overrides)
        assert original[5] == filtered[5]  # Injection is the identity on node IDs.
        assert filtered[0]['unmatched_nodes'] == filtered[0]['unmatched_edges'] == 0
        results = {}
        for name,pairs in original[2].items():
            smaller = filtered[2][name]
            assert smaller <= pairs
            before,after = profile(pairs)['brc'],profile(smaller)['brc']
            assert restored_flags[name] == before
            for prop in ('IRF','ANS','ASM','ACC','ANT'):
                assert not before[prop] or after[prop], (dataset,name,prop)
            declared = schema.declarations.get(name,())
            results[name] = {'pairs_before':len(pairs),'pairs_lossy':len(smaller),
                'original_brc':before,'lossy_brc':after,'declared':sorted(declared),
                'lost_declared':sorted(p for p in declared if before[p] and not after[p])}
        return {'dataset':dataset,'rows':rows,'rdf_bytes':rdf_bytes,'rdf_sha256':rdf_sha256,
                'csv_cell_sha256':original_hash,
                'roundtrip_sha256':restored_hash,'lossless_coverage':original[0],
                'lossy_coverage':filtered[0],'dropped_edge_rows':dropped,
                'all_identifiers_and_cells_equal':True,'all_type_projections_equal':True,
                'verified_declared_conditions':sum(len(props) for props in schema.declarations.values()),
                'edge_types':results}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('dataset',choices=DATASETS)
    args = parser.parse_args()
    print(json.dumps(benchmark(args.dataset),indent=2))


if __name__ == '__main__':
    main()
