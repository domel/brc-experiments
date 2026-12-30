"""Compare equivalent declarations, with separate decision and diagnostic costs."""

import argparse
from itertools import combinations, product
import json
from pathlib import Path
from random import Random
from statistics import median, quantiles
from time import perf_counter

from brc_classes import PROPERTIES, satisfies_necessary_conditions
from .benchmark_validation import DATASETS, INPUT, checks_for, index_pairs
from .pgs import load_schema
from .profile_brc import EXPORT_TYPE_HINTS, project
from .relations import profile

ORDER = 'REF IRF SYM ANS ASM ACC TRA NTR ANT'.split()
PROFILES = [frozenset(p for p, bit in zip(PROPERTIES, bits) if bit)
            for bits in product((False, True), repeat=9)
            if satisfies_necessary_conditions(frozenset(p for p, bit in zip(PROPERTIES, bits) if bit))]


def minimal(declaration):
    signature = [declaration <= p for p in PROFILES]
    ordered = [p for p in ORDER if p in declaration]
    for size in range(len(ordered) + 1):
        for candidate in combinations(ordered, size):
            subset = frozenset(candidate)
            if [subset <= p for p in PROFILES] == signature:
                return subset
    raise AssertionError(declaration)


def execute(original, reduced, variant, checks, outgoing, incoming_nodes, diagnostic, cached_walks=None):
    declaration = original if variant == 'A' else reduced
    results, calls, visited = {}, 0, 0
    fuse = variant in ('C', 'W') and {'TRA', 'ANT'} <= declaration
    for prop in ORDER:
        if prop not in declaration or prop in results:
            continue
        calls += 1
        if fuse and prop in ('TRA', 'ANT'):
            # Existence only: no cached W from preparation is used.
            zero = (cached_walks == 0 if variant == 'W'
                    else not any(outgoing.get(middle) for middle in incoming_nodes))
            if zero:
                results.update(TRA=True, ANT=True)
            elif diagnostic:
                # Resolve the two failures individually and stop when both witnesses exist.
                opened = closed = False
                for targets in outgoing.values():
                    for middle in targets:
                        for end in outgoing.get(middle, ()):
                            visited += 1
                            if end in targets:
                                closed = True
                            else:
                                opened = True
                            if opened and closed:
                                break
                        if opened and closed:
                            break
                    if opened and closed:
                        break
                results.update(TRA=not opened, ANT=not closed)
            else:
                return False, calls, visited
        else:
            result, walks = checks[prop]()
            visited += walks or 0
            results[prop] = result
        if not diagnostic and not all(results.values()):
            return False, calls, visited
    if not diagnostic:
        return True, calls, visited
    if not all(results.values()):
        for prop in ORDER:
            if prop in original and prop not in results:
                calls += 1
                results[prop], walks = checks[prop]()
                visited += walks or 0
    return sorted(p for p, ok in results.items() if p in original and not ok), calls, visited


def stats(samples):
    q1, _, q3 = quantiles(samples, n=4, method='inclusive')
    return {'median_seconds': median(samples), 'iqr_seconds': q3-q1, 'seconds': samples}


def measure(pairs, original, rng, repeats, warmups):
    start = perf_counter()
    reduced = minimal(original)
    simplify = perf_counter() - start
    start = perf_counter()
    outgoing, active, walks = index_pairs(pairs)
    incoming_nodes = {y for _, y in pairs}
    index_time = perf_counter()-start
    checks = checks_for(pairs, outgoing, active)
    expected = profile(pairs)['brc']
    failures = sorted(p for p in original if not expected[p])
    result = {'original': sorted(original), 'reduced': sorted(reduced), 'pairs': len(pairs),
              'walks': walks, 'failures': failures, 'simplify_seconds': simplify,
              'index_seconds': index_time, 'modes': {}}
    for diagnostic in (False, True):
        samples = {v: [] for v in 'ABC'}
        work = {}
        for repeat in range(warmups + repeats):
            order = list('ABC')
            rng.shuffle(order)
            for variant in order:
                start = perf_counter()
                verdict, calls, visited = execute(original, reduced, variant, checks, outgoing, incoming_nodes, diagnostic)
                elapsed = perf_counter()-start
                assert verdict == (failures if diagnostic else not failures), (variant, failures, verdict)
                work[variant] = {'tests': calls, 'visited_walks': visited}
                if repeat >= warmups:
                    samples[variant].append(elapsed)
        result['modes']['diagnostic' if diagnostic else 'decision'] = {
            v: {**stats(samples[v]), **work[v]} for v in 'ABC'}
    return result


def benchmark(dataset, repeats, warmups):
    start = perf_counter()
    schema = load_schema(INPUT / f'{dataset}-brc.pgs')
    schema_seconds = perf_counter()-start
    start = perf_counter()
    _, _, pair_sets, _, _, _, _ = project(schema, INPUT / f'{dataset}-all.csv', EXPORT_TYPE_HINTS.get(dataset, {}))
    projection = perf_counter()-start
    rng = Random(42)
    rows = {name: measure(pair_sets[name], props, rng, repeats, warmups)
            for name, props in schema.declarations.items() if props}
    # Additive estimates, not separately timed full pipeline repetitions.
    preparation = schema_seconds + projection + sum(r['index_seconds'] for r in rows.values())
    totals = {mode: {v: preparation + sum(r['modes'][mode][v]['median_seconds'] +
              (r['simplify_seconds'] if v != 'A' else 0) for r in rows.values())
              for v in 'ABC'} for mode in ('decision', 'diagnostic')}
    del pair_sets
    pipeline = {}
    order = list('ABC')
    rng.shuffle(order)
    for variant in order:
        start = perf_counter()
        whole_schema = load_schema(INPUT / f'{dataset}-brc.pgs')
        declarations = {name: (props if variant == 'A' else minimal(props))
                        for name, props in whole_schema.declarations.items() if props}
        _, _, whole_pairs, _, _, _, _ = project(
            whole_schema, INPUT / f'{dataset}-all.csv', EXPORT_TYPE_HINTS.get(dataset, {}))
        verdicts = {}
        for name, declaration in declarations.items():
            pairs = whole_pairs[name]
            outgoing, active, _ = index_pairs(pairs)
            incoming_nodes = {y for _, y in pairs}
            checks = checks_for(pairs, outgoing, active)
            verdicts[name] = execute(whole_schema.declarations[name], declaration, variant,
                                     checks, outgoing, incoming_nodes, False)[0]
        pipeline[variant] = {'seconds': perf_counter()-start, 'verdicts': verdicts}
        assert verdicts == {name: not r['failures'] for name,r in rows.items()}
        del whole_pairs
    return {'dataset': dataset, 'repeats': repeats, 'warmups': warmups, 'seed': 42,
            'projection_seconds': projection, 'schema_seconds': schema_seconds,
            'additive_pipeline_seconds': totals, 'measured_pipeline_once': pipeline,
            'pipeline_order': order, 'edge_types': rows}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('dataset', choices=(*DATASETS, 'controls'))
    parser.add_argument('--repeats', type=int, default=30)
    parser.add_argument('--warmups', type=int, default=5)
    args = parser.parse_args()
    if args.dataset == 'controls':
        cases = {'empty': set(), 'chain': {(0,1),(1,2)}, 'loop': {(3,3)},
                 'both': {(0,1),(1,2),(3,3)}}
        for k in (10,100,1000):
            u,v = k+1,k+2
            sources = {(i,u if i < k else v) for i in range(k+1)}
            targets = set(range(k+3,2*k+4))
            one = max(targets)
            for high in (False,True):
                heavy,light = (u,v) if high else (v,u)
                cases[f'k{k}-'+('high' if high else 'low')] = (
                    sources | {(heavy,t) for t in targets-{one}} | {(light,one)})
        result = {name: measure(pairs, frozenset({'TRA','ANT'}), Random(42), args.repeats, args.warmups)
                  for name, pairs in cases.items()}
        for k in (10,100,1000):
            assert result[f'k{k}-low']['walks'] == 2*k
            assert result[f'k{k}-high']['walks'] == k*k+1
            assert result[f'k{k}-low']['pairs'] == result[f'k{k}-high']['pairs'] == 2*k+2
    else:
        result = benchmark(args.dataset, args.repeats, args.warmups)
    print(json.dumps(result, indent=2))


if __name__ == '__main__':
    main()
