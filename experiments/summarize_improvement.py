"""Aggregate completed measurements without treating absent runs as zero."""

import argparse
from collections import defaultdict
from pathlib import Path

from .benchmark_validation import DATASETS
from .improvement_analysis import load, save, summarize
from .improvement_timing import VARIANTS


def collect(out):
    baseline=load(out/'baseline.json')
    endpoints=load(out/'endpoint-guarantees.json')
    implications=load(out/'observed-implications.json')
    result={'baseline':baseline,'conditions':endpoints['conditions'],
            'disjoint_by_dataset':{d:sum(r['disjoint'] for r in rows.values())
                                   for d,rows in endpoints['datasets'].items()},
            'implications':{k:{n:{a:b for a,b in v.items() if a!='rows'} for n,v in groups.items()}
                            for k,groups in implications.items() if k!='cycle_rule_support'},
            'lean':load(out/'lean-crosscheck.json') if (out/'lean-crosscheck.json').is_file() else None}
    prepared={}
    for path in (out/'equivalence').glob('*.json'):
        d=load(path)
        prepared[d['dataset']]=d['rows']
    result['prepared']={'datasets':sorted(prepared),'sum_of_medians_seconds':{
        mode:{v:sum(r[mode][v]['median'] for d in prepared.values() for r in d.values()) for v in VARIANTS}
        for mode in ('decision','diagnostic')} if prepared else None}

    by_variant=defaultdict(lambda:defaultdict(dict))
    for f in (out/'pipeline').glob('*.json'):
        d=load(f)
        if d['round']:
            by_variant[d['variant']][d['round']][d['dataset']]=d
    total_pairs={ds:sum(r['pairs'] for r in load(out/'profiles'/f'{ds}.json')['edge_types'].values()) for ds in DATASETS}
    rounds={}
    results={}
    for v,group in by_variant.items():
        rounds[v]={r:sum(d['seconds'] for d in rows.values()) for r,rows in group.items() if set(rows)==set(DATASETS)}
        peak=[max(d['rss_mib'] for d in group[r].values()) for r in rounds[v]]
        per_ds={}
        for ds in DATASETS:
            rows=[r[ds] for r in group.values() if ds in r]
            if rows:
                per_ds[ds]={key:summarize([r[key] for r in rows]) for key in
                            ('seconds','planning_seconds','projection_seconds','index_seconds','decision_seconds','rss_mib')}
                per_ds[ds]['peak_bytes_per_input_typed_pair']=per_ds[ds]['rss_mib']['median']*1024**2/total_pairs[ds]
                per_ds[ds]['measurements']=len(rows)
        results[v]=dict(rounds=rounds[v],end_to_end=summarize(list(rounds[v].values())) if peak else None,
                        corpus_peak_rss_mib=summarize(peak) if peak else None,datasets=per_ds)
    for v,rows in rounds.items():
        paired=set(rows).intersection(rounds.get('A',{}))
        results[v]['paired_difference_seconds']={
            r:rows[r]-rounds['A'][r] for r in sorted(paired)
            if set(next(iter(by_variant[v][r].values()))['order']) ==
               set(next(iter(by_variant['A'][r].values()))['order'])
        }
    result['pipeline']=results
    result['backends']={path.stem:{k:{a:b for a,b in v.items() if a!='seconds'} for k,v in load(path)['timings'].items()}
                        for path in sorted((out/'backends').glob('*.json'))}
    result['streams']={}
    for path in (out/'streams').glob('*-[0-9][0-9].json'):
        d=load(path)
        result['streams'].setdefault(d['dataset'],{})[d['seed']]={k:r['total'] for k,r in d['comparison'].items()}
    return result


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('out',type=Path)
    args=parser.parse_args()
    save(args.out/'summary.json',collect(args.out))


if __name__=='__main__':
    main()
