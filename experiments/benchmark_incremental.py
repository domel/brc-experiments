"""Maintain all nine BRC decisions under a deterministic multigraph edit stream."""

import argparse
from collections import Counter, defaultdict
import json
from random import Random
from statistics import median, quantiles
from time import perf_counter

from .benchmark_validation import INPUT, checks_for, index_pairs
from .pgs import load_schema
from .profile_brc import project
from .relations import find_cycle, profile


class Incremental:
    def __init__(self, pairs):
        self.counts = Counter({p: 1 for p in pairs})
        self.pairs = set(pairs)
        self.out = defaultdict(set)
        self.inc = defaultdict(set)
        for x, y in pairs:
            self.out[x].add(y)
            self.inc[y].add(x)
        data = profile(pairs, count_all_walks=True)
        self.opened, self.closed = data['open_walks'], data['closed_walks']
        self.loops, self.opposite = data['loops'], data['reciprocal_distinct_node_pairs']
        self.missing = data['missing_reverse_pairs']
        self.active = {x for p in pairs for x in p}
        self.cyclic = not data['brc']['ACC']

    def reachable(self, source, target):
        pending, seen = [source], {source}
        while pending:
            x = pending.pop()
            if x == target:
                return True
            for y in self.out.get(x, ()):
                if y not in seen:
                    pending.append(y)
                    seen.add(y)
        return False

    def flags(self):
        return {'REF': len(self.active) == self.loops, 'IRF': self.loops == 0,
                'SYM': self.missing == 0, 'ANS': self.opposite == 0,
                'ASM': self.loops == self.opposite == 0, 'ACC': not self.cyclic,
                'TRA': self.opened == 0, 'NTR': self.opened != 0, 'ANT': self.closed == 0}

    def update(self, pair, delta):
        x, y = pair
        old = self.counts[pair]
        assert old + delta >= 0
        self.counts[pair] += delta
        if self.counts[pair] == 0:
            del self.counts[pair]
        if bool(old) == bool(old+delta):
            return False, 0
        sign = 1 if delta > 0 else -1
        # Every affected walk uses the edited pair as first edge, second edge,
        # or shortcut. A set removes overlap for loops and repeated vertices.
        candidates = {(x,y,z) for z in self.out.get(y, ())}
        candidates |= {(z,x,y) for z in self.inc.get(x, ())}
        candidates |= {(x,z,y) for z in self.out.get(x, set()) & self.inc.get(y, set())}
        candidates |= {(x,y,y), (x,x,y), (x,x,x), (y,y,y)}

        def counts():
            opened = closed = 0
            for a,b,c in candidates:
                if (a,b) in self.pairs and (b,c) in self.pairs:
                    if (a,c) in self.pairs:
                        closed += 1
                    else:
                        opened += 1
            return opened, closed

        before = counts()
        reverse = (y,x) in self.pairs
        if x == y:
            self.loops += sign
        elif reverse:
            self.opposite += sign
            self.missing -= sign
        else:
            self.missing += sign
        if sign > 0:
            if not self.cyclic:
                self.cyclic = self.reachable(y,x)
            self.pairs.add(pair)
            self.out[x].add(y)
            self.inc[y].add(x)
        else:
            self.pairs.remove(pair)
            self.out[x].remove(y)
            self.inc[y].remove(x)
        after = counts()
        self.opened += after[0]-before[0]
        self.closed += after[1]-before[1]
        for v in (x,y):
            if self.out.get(v) or self.inc.get(v):
                self.active.add(v)
            else:
                self.active.discard(v)
        if sign < 0 and self.cyclic:
            self.cyclic = find_cycle(self.out, self.active) is not None
        return True, len(candidates)


def summarize(samples):
    q1, _, q3 = quantiles(samples, n=4, method='inclusive')
    return {'median_seconds': median(samples), 'iqr_seconds': q3-q1, 'total_seconds': sum(samples)}


def experiment(pairs, events, seed, independent=True):
    start = perf_counter()
    state = Incremental(pairs)
    setup = perf_counter()-start
    rng = Random(seed)
    reference = Counter(pairs) if independent else None
    pool = sorted(pairs)
    log, inc_times, full_times = [], [], []
    # Six-event blocks: a parallel copy, its removal, a deletion, restoration,
    # a new reverse/loop, then its removal. Every block returns to the input.
    for block in range(events//6):
        pair = rng.choice(pool)
        x,y = pair
        novel = (y,x) if block % 2 else (x,x)
        if novel in state.pairs:
            novel = (max(state.active)+1, x)
        for p, delta in ((pair,1),(pair,-1),(pair,-1),(pair,1),(novel,1),(novel,-1)):
            start = perf_counter()
            changed, candidates = state.update(p,delta)
            actual = state.flags()
            inc_times.append(perf_counter()-start)
            if reference is None:
                reference_pairs = state.pairs
            else:
                # Maintain the reference multiset outside both timers.
                reference[p] += delta
                if reference[p] == 0:
                    del reference[p]
                reference_pairs = set(reference)
                assert reference == state.counts and reference_pairs == state.pairs
            start = perf_counter()
            outgoing, active, _ = index_pairs(reference_pairs)
            expected = {code: check()[0] for code,check in checks_for(reference_pairs,outgoing,active).items()}
            full_times.append(perf_counter()-start)
            assert actual == expected, (p,delta,actual,expected)
            log.append({'pair':p, 'delta':delta, 'pair_changed':changed,
                        'affected_walk_candidates':candidates, 'brc':actual,
                        'incremental_seconds':inc_times[-1], 'full_seconds':full_times[-1]})
    assert state.pairs == pairs and all(n == 1 for n in state.counts.values())
    return {'independent_reference': independent, 'pairs':len(pairs), 'seed':seed, 'events':len(log), 'setup_seconds':setup,
            'pair_changes':sum(r['pair_changed'] for r in log),
            'incremental':summarize(inc_times), 'full':summarize(full_times),
            'changed_only': {method:summarize([row[method+'_seconds'] for row in log if row['pair_changed']])
                             for method in ('incremental','full')},
            'multiplicity_only': {method:summarize([row[method+'_seconds'] for row in log if not row['pair_changed']])
                                  for method in ('incremental','full')}, 'log':log}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--events',type=int,default=240)
    parser.add_argument('--seed',type=int,default=42)
    parser.add_argument('--timing-protocol', action='store_true',
                        help='Reproduce the original timings using the maintained pair set')
    args = parser.parse_args()
    cases = [('pole','FamilyRelType'),('wordnet','HyponymType'),('owl2bench','Edge_ACA_sameProgrammeAs')]
    results = {}
    for dataset,name in cases:
        schema = load_schema(INPUT/f'{dataset}-brc.pgs')
        _,_,relations,_,_,_,_ = project(schema,INPUT/f'{dataset}-all.csv',{})
        results[dataset] = {'edge_type':name, **experiment(relations[name], args.events, args.seed, independent=not args.timing_protocol)}
    print(json.dumps(results,indent=2))


if __name__ == '__main__':
    main()
