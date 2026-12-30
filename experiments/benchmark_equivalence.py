"""Compare equivalent declarations, with separate decision and diagnostic costs."""

from itertools import combinations, product
from statistics import median, quantiles
from time import perf_counter

from brc_classes import PROPERTIES, satisfies_necessary_conditions
from .benchmark_validation import checks_for, index_pairs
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
