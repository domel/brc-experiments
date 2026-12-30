"""Corpus controls and finite-profile analyses for the revised evaluation."""

import argparse
from collections import Counter
from functools import cache
from hashlib import sha256
from itertools import product
import json
from pathlib import Path
from statistics import median, quantiles

from brc_classes import EMPTY_PROFILE, PROPERTIES, truth_profile
from .benchmark_equivalence import PROFILES, minimal
from .benchmark_validation import DATASETS, INPUT
from .crosscheck_brc import cases
from .pgs import load_schema
from .profile_brc import project
from .relations import profile
from .reproduce_comparisons import DATASET_GROUPS
from .reproduce_wordnet import csv_pairs, normalize_suffix

GUARANTEED = frozenset('IRF ANS ASM ACC TRA ANT'.split())
DECLARATIONS = tuple(frozenset(p for p, bit in zip(PROPERTIES, bits) if bit)
                     for bits in product((False, True), repeat=9))
REFERENCE = Path(__file__).with_name('reference.json')


def load(path):
    return json.loads(path.read_text())


def save(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, sort_keys=True) + '\n')


@cache
def witnesses():
    result = {}
    for size, pairs in cases():
        flags = truth_profile(range(size), pairs)
        result.setdefault(flags, (size, sorted(pairs)))
    assert len(result) == 23
    return result


def models(declaration, universe):
    return frozenset(p for p in universe if declaration <= p)


@cache
def minima():
    universe = PROFILES
    result = {}
    # Stable sort keeps Lean's false-before-true enumeration for ties.
    for d in sorted(DECLARATIONS, key=len):
        result.setdefault(models(d, universe), d)
    return {d: result[models(d, universe)] for d in DECLARATIONS}


def labels_overlap(a, b):
    if a.open_labels and b.open_labels:
        return True
    if a.open_labels:
        return a.labels <= b.labels
    if b.open_labels:
        return b.labels <= a.labels
    return a.labels == b.labels


def endpoint_disjoint(ends):
    sources, _, targets = ends
    return not any(labels_overlap(a, b) for a, b in product(sources, targets))


def plans(schema, name):
    original = schema.declarations.get(name, frozenset())
    smaller = minimal(original)
    global_min = minima()[original]
    guaranteed = GUARANTEED if endpoint_disjoint(schema.edges[name]) else frozenset()
    return dict(A=original, B=smaller, C=smaller, W=smaller, G=global_min,
                T=original-guaranteed, BT=smaller-guaranteed,
                GT=global_min-guaranteed, GS=global_min-guaranteed)


def fingerprint(report):
    data = {k: report[k] for k in ('coverage', 'graph_mode', 'declared_brc',
                                   'base_conformance', 'extended_conformance')}
    fields = ('pairs', 'active_nodes', 'walks', 'brc', 'matched_edges')
    data['edge_types'] = {name: {k: row[k] for k in fields}
                          for name, row in report['edge_types'].items()}
    return sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()


def baseline(out):
    expected = load(REFERENCE)['digests']
    counts = Counter()
    changes = []
    for ds in DATASETS:
        new = load(out/'profiles'/f'{ds}.json')
        if fingerprint(new) != expected[ds]:
            changes.append(ds)
        for name, row in new['edge_types'].items():
            assert row['open_walks'] + row['closed_walks'] == row['walks']
            assert all(type(v) is bool for v in row['brc'].values())
            decl = new['declared_brc'].get(name, [])
            counts.update(conditions=len(decl), passed=sum(row['brc'][p] for p in decl),
                          annotated=bool(decl), passing_types=bool(decl) and all(row['brc'][p] for p in decl),
                          types=bool(row['pairs']), values=len(row['brc']))
        counts.update(nodes=new['coverage']['nodes'], edges=new['coverage']['edges'],
                      graphs=1, conforming=new['extended_conformance'], node_types=new['declared_node_types'])
    save(out/'baseline.json', {'totals': dict(counts), 'differences': changes})
    assert not changes and counts['conditions']==218 and counts['passed']==213


def endpoints(out):
    report = {}
    for ds in DATASETS:
        schema = load_schema(INPUT/f'{ds}-brc.pgs')
        data = load(out/'profiles'/f'{ds}.json')
        result = {}
        for name, ends in schema.edges.items():
            disjoint = endpoint_disjoint(ends)
            row = data['edge_types'][name]
            if disjoint:
                assert row['walks']==0 and all(row['brc'][p] for p in GUARANTEED)
            original = schema.declarations.get(name, frozenset())
            result[name] = {'disjoint':disjoint, 'walks':row['walks'],
                            'guaranteed_declared':sorted(original & GUARANTEED) if disjoint else [],
                            'source_label_shapes':sorted((sorted(a.labels),a.open_labels) for a in ends[0]),
                            'target_label_shapes':sorted((sorted(a.labels),a.open_labels) for a in ends[2]),
                            'plans':{v:sorted(p) for v,p in plans(schema,name).items()}}
        report[ds] = result
    totals = Counter()
    for rows in report.values():
        for row in rows.values():
            totals.update({v:len(p) for v,p in row['plans'].items()})
    assert dict(totals)==dict(A=218,B=190,C=190,W=190,G=187,T=164,BT=136,GT=133,GS=133)
    save(out/'endpoint-guarantees.json', {'datasets': report,'conditions':dict(totals)})


def implication_report(observed, representatives, universe):
    frequencies = Counter(observed)
    semantic = {d:models(d, universe) for d in representatives}
    masks = {d:s.intersection(frequencies) for d,s in semantic.items()}
    supports = {d:sum(frequencies[p] for p in m) for d,m in masks.items()}
    found = []
    for a,b in product(representatives, repeat=2):
        if a==b or not masks[a] or not masks[a]<=masks[b]:
            continue
        failures = semantic[a] - semantic[b]
        witness = min((universe[p] for p in failures), default=None)
        if witness is not None:
            n, pairs = witness
            flags = truth_profile(range(n), set(pairs))
            assert a<=flags and not b<=flags
        found.append(dict(lhs=sorted(a),rhs=sorted(b),support=supports[a],valid=not failures,
                          counterexample=witness))
    return dict(types=len(observed),profiles=len(frequencies),classes=len(representatives),
                observed_classes=len(set(masks.values())),unsupported=sum(not v for v in supports.values()),
                implications=len(found),invalid=sum(not row['valid'] for row in found),rows=found)


def implications(out):
    full = witnesses()
    single = [frozenset({p}) for p in PROPERTIES]
    observed = {}
    for group, datasets in DATASET_GROUPS.items():
        observed[group] = [frozenset(p for p,v in r['brc'].items() if v)
                           for ds in datasets for r in load(out/'profiles'/f'{ds}.json')['edge_types'].values()
                           if r['pairs']]
    observed['all'] = [p for rows in observed.values() for p in rows]
    single_results = {k:implication_report(v,single,full) for k,v in observed.items()}
    conjunctive = {}
    for key in ('all','nonempty'):
        universe = {p:w for p,w in full.items() if key=='all' or p!=EMPTY_PROFILE}
        reps = {}
        for d in sorted(DECLARATIONS,key=len):
            reps.setdefault(models(d,universe),d)
        conjunctive[key] = implication_report(observed['all'],list(reps.values()),universe)
    support = {k:sum({'ASM','ANT'}<=p for p in v) for k,v in observed.items()}
    assert support['all']==152
    assert all('ACC' in p for p in observed['all'] if {'ASM','ANT'}<=p)
    assert conjunctive['all']['invalid']==24 and conjunctive['nonempty']['invalid']==9
    save(out/'observed-implications.json',dict(single=single_results,conjunctive=conjunctive,cycle_rule_support=support))


def wordnet(out):
    path=INPUT/'wordnet-all.csv'
    source=csv_pairs(path)
    schema=load_schema(INPUT/'wordnet-brc.pgs')
    _,_,projection,_,_,ids,_=project(schema,path,{})
    import csv
    with path.open(newline='') as stream:
        uris={r['_id']:r['uri'] for r in csv.DictReader(stream) if r['_id']}
    results={}
    for predicate,name in [('similar','SimilarType'),('verb_group','VerbGroupType'),('hyponym','HyponymType')]:
        original=source[predicate]
        assert original=={(uris[ids[x]],uris[ids[y]]) for x,y in projection[name]}
        folded={(normalize_suffix(x),normalize_suffix(y)) for x,y in original}
        assert folded=={(normalize_suffix(x),normalize_suffix(y)) for x,y in folded}
        before,after=(profile(p,count_all_walks=True) for p in (original,folded))
        results[predicate]={'original':before,'folded':after}
    save(out/'wordnet-profiles.json',results)


def summarize(xs):
    a, _, b = quantiles(xs,n=4,method='inclusive') if len(xs)>1 else [xs[0]]*3
    return dict(median=median(xs),iqr=b-a,p95=quantiles(xs,n=100,method='inclusive')[94] if len(xs)>1 else xs[0],
                maximum=max(xs))


def tails(out):
    raw=load(out/'incremental/incremental.json')
    result={name:{str(changed):{v:summarize([e[v+'_seconds']*1000 for e in row['log']
                                           if e['pair_changed']==changed])
                               for v in ('incremental','full')}
                  for changed in (True,False)} for name,row in raw.items()}
    save(out/'incremental-tail.json', result)


def provenance(out):
    """Keep author notes distinct from guarantees inferred for this run."""
    captured=load(REFERENCE)['basis']
    rows=[]
    for ds,types in load(out/'endpoint-guarantees.json')['datasets'].items():
        for name,value in types.items():
            for prop in value['plans']['A']:
                basis={'basis_in_notes':captured.get(ds,{}).get(name,{}).get(prop)}
                rows.append(dict(dataset=ds,type=name,property=prop,**basis,
                                 guaranteed_by_typing=prop in value['guaranteed_declared'],
                                 selection_before_inspection=None))
    assert len(rows)==218 and sum(r['guaranteed_by_typing'] for r in rows)==54
    save(out/'declaration-provenance.json',{'conditions':rows,
         'scope':'Type-level author notes may apply to several conditions. Null marks undocumented timing or basis.'})


def lean_check(out):
    witness = witnesses()
    table = [models(d,witness) for d in DECLARATIONS]
    minima_expected = minima()
    seen, seen_min, errors, counts = set(),set(),[],Counter()
    bad_sizes = Counter()
    @cache
    def from_lean(pairs):
        return truth_profile(range(4), set(pairs))
    with (out/'lean-results.jsonl').open() as stream:
        for line in stream:
            row = json.loads(line)
            if 'minimum' in row:
                i=row['lhs']
                assert i not in seen_min
                seen_min.add(i)
                if DECLARATIONS[row['minimum']] != minima_expected[DECLARATIONS[i]]:
                    errors.append(row)
                continue
            i,j=row['lhs'],row['rhs']
            assert (i,j) not in seen
            seen.add((i,j))
            diff=table[i]-table[j]
            expected=not diff
            counts['valid' if expected else 'invalid']+=1
            if diff:
                bad_sizes[min(witness[q][0] for q in diff)]+=1
            pairs=row['witness']
            if row['valid'] != expected or (pairs is None)!=expected:
                errors.append(row)
            elif pairs is not None:
                flags=from_lean(tuple(tuple(p) for p in pairs))
                if not DECLARATIONS[i]<=flags or DECLARATIONS[j]<=flags:
                    errors.append(row)
    result=dict(pairs=len(seen),minima=len(seen_min),errors=errors,validity=counts,minimum_witness_sizes=bad_sizes)
    save(out/'lean-crosscheck.json',result)
    assert len(seen)==512**2 and len(seen_min)==512 and not errors


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('out',type=Path)
    parser.add_argument('tasks',nargs='+',choices=['baseline','endpoints','implications','wordnet','tails','provenance','lean_check'])
    args=parser.parse_args()
    for name in args.tasks:
        globals()[name](args.out)


if __name__=='__main__':
    main()
