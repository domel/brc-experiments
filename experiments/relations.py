"""Exact tests on deduplicated directed pairs, with bounded walk enumeration."""

from collections import Counter, defaultdict
from random import Random
from statistics import median
from time import perf_counter


def find_cycle(outgoing, active):
    colors = {}
    for start in active:
        if start in colors:
            continue
        colors[start] = 1
        stack = [(start, iter(outgoing.get(start, ())))]
        while stack:
            node, neighbors = stack[-1]
            target = next(neighbors, None)
            if target is None:
                colors[node] = 2
                stack.pop()
            elif target not in colors:
                colors[target] = 1
                stack.append((target, iter(outgoing.get(target, ()))))
            elif colors[target] == 1:
                index = len(stack) - 1
                while stack[index][0] != target:
                    index -= 1
                return [vertex for vertex, _ in stack[index:]] + [target]
    return None


def compare_walk_scans(pairs, repeats, seed=0):
    """Compare equal Boolean workloads on a common, already built adjacency index."""
    outgoing = defaultdict(set)
    for x, y in pairs:
        outgoing[x].add(y)

    def shortcuts():
        for targets in outgoing.values():
            for y in targets:
                for z in outgoing.get(y, ()):
                    yield z in targets

    def independent():
        return (all(shortcuts()),
                any(not exists for exists in shortcuts()),
                not any(shortcuts()))

    def shared():
        opened = closed = False
        for shortcut in shortcuts():
            closed |= shortcut
            opened |= not shortcut
            if opened and closed:
                break
        return (not opened, opened, not closed)

    expected = independent()
    if shared() != expected:
        raise ValueError("the independent and shared walk scans disagree")
    variants = [("independent", independent), ("shared", shared)]
    samples = {name: [] for name, _ in variants}
    random = Random(seed)
    for _ in range(repeats):
        random.shuffle(variants)
        for name, scan in variants:
            started = perf_counter()
            outcome = scan()
            samples[name].append(perf_counter() - started)
            if outcome != expected:
                raise ValueError("a benchmark iteration produced a different result")
    return {
        "properties": ["TRA", "NTR", "ANT"], "values": expected,
        "samples_seconds": samples,
        "median_seconds": {name: median(values) for name, values in samples.items()},
    }


def profile(pairs, walk_limit=None, count_all_walks=False):
    incoming = Counter()
    outgoing = defaultdict(set)
    missing_reverse = opposite = loops = 0
    first_missing_reverse = first_opposite = first_loop = None
    for x, y in pairs:
        incoming[y] += 1
        outgoing[x].add(y)
        if x == y:
            loops += 1
            first_loop = (x, y)
        elif (y, x) not in pairs:
            missing_reverse += 1
            first_missing_reverse = (x, y)
        elif x < y:
            opposite += 1
            first_opposite = (x, y)
    active = incoming.keys() | outgoing.keys()
    missing_loop = next((v for v in active if (v, v) not in pairs), None)
    cycle = find_cycle(outgoing, active)
    walks = sum(degree * len(outgoing.get(v, ())) for v, degree in incoming.items())
    opened = closed = visited = 0
    first_open = first_closed = None
    limit = walks if walk_limit is None else min(walk_limit, walks)
    if limit:
        for x, targets in outgoing.items():
            for y in targets:
                for z in outgoing.get(y, ()):
                    visited += 1
                    if z in targets:
                        closed += 1
                        if first_closed is None:
                            first_closed = (x, y, z)
                    else:
                        opened += 1
                        if first_open is None:
                            first_open = (x, y, z)
                    if visited == limit or (not count_all_walks and opened and closed):
                        break
                if visited == limit or (not count_all_walks and opened and closed):
                    break
            if visited == limit or (not count_all_walks and opened and closed):
                break
    complete = visited == walks
    transitive = False if opened else True if complete else None
    flags = {
        "REF": missing_loop is None,
        "SYM": missing_reverse == 0,
        "TRA": transitive,
        "IRF": loops == 0,
        "ANS": opposite == 0,
        "ASM": loops == 0 and opposite == 0,
        "ACC": cycle is None,
        "NTR": None if transitive is None else not transitive,
        "ANT": False if closed else True if complete else None,
    }
    witnesses = {
        "REF_missing_loop_at": None if missing_loop is None else [missing_loop],
        "SYM_missing_reverse_of": first_missing_reverse,
        "IRF_loop": first_loop,
        "ANS_opposite_pair": first_opposite,
        "ACC_cycle": cycle,
        "TRA_open_walk": first_open,
        "ANT_closed_walk": first_closed,
    }
    return {
        "pairs": len(pairs), "active_nodes": len(active), "loops": loops,
        "missing_ref_loops": len(active) - loops,
        "missing_reverse_pairs": missing_reverse, "reciprocal_distinct_node_pairs": opposite,
        "walks": walks, "visited_walks": visited,
        "open_walks": opened if complete else None,
        "closed_walks": closed if complete else None,
        "brc": flags,
        "witnesses": {name: value for name, value in witnesses.items() if value is not None},
    }
