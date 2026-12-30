"""Measure simplified declarations and independent end-to-end validations."""

import argparse
from collections import defaultdict
import json
from pathlib import Path
from random import Random
import subprocess
import sys
from time import perf_counter

from .benchmark_equivalence import execute
from .benchmark_validation import DATASETS, INPUT, checks_for, index_pairs, peak_mib
from .improvement_analysis import load, plans, save, summarize
from .pgs import load_schema
from .profile_brc import EXPORT_TYPE_HINTS, project

VARIANTS = ('A','B','C','W','G','T','BT','GT')
PIPELINE = ('A','B','C','G','GT','GS')


def prepare(pairs):
    outgoing, active, walks = index_pairs(pairs)
    incoming = {y for _, y in pairs}
    return outgoing, incoming, walks, checks_for(pairs,outgoing,active)


def check(original, d, variant, prepared, diagnostic):
    out, inc, walks, checks = prepared
    mode = variant if variant in ('A','C','W') else 'B'
    return execute(original,d,mode,checks,out,inc,diagnostic,cached_walks=walks)


def pipeline(ds, variant):
    start=perf_counter()
    schema=load_schema(INPUT/f'{ds}-brc.pgs')
    decl={n:p for n,p in schema.declarations.items() if p}
    if variant in ('A','B','C'):
        from .benchmark_equivalence import minimal
        chosen={n:(p if variant=='A' else minimal(p)) for n,p in decl.items()}
    else:
        chosen={n:plans(schema,n)[variant] for n in decl}
    schema_time=perf_counter()-start
    then=perf_counter()
    coverage,_,rel,_,_,_,_=project(schema,INPUT/f'{ds}-all.csv',EXPORT_TYPE_HINTS.get(ds,{}),
                                    retain_types={n for n,p in chosen.items() if p} if variant=='GS' else None)
    projection=perf_counter()-then
    decisions={}
    index_time=0.
    check_time=0.
    calls=walks=0
    for name,p in decl.items():
        d=chosen[name]
        if variant=='GS' and not d:
            decisions[name]=True
            continue
        then=perf_counter()
        prepared=prepare(rel[name])
        index_time+=perf_counter()-then
        then=perf_counter()
        decisions[name], used, seen=check(p,d,variant,prepared,False)
        check_time+=perf_counter()-then
        calls+=used
        walks+=seen
    seconds=perf_counter()-start
    rss=peak_mib()
    covered=not (coverage['unmatched_edges'] or coverage['unmatched_nodes'])
    verdict=(schema.mode=='LOOSE' or covered) and all(decisions.values())
    return dict(seconds=seconds,planning_seconds=schema_time,projection_seconds=projection,
                index_seconds=index_time,decision_seconds=check_time,rss_mib=rss,coverage=dict(coverage),
                verdict=verdict,decisions=decisions,conditions=sum(map(len,chosen.values())),
                retained_types=len(rel),indices=sum(bool(p) for p in chosen.values()) if variant=='GS' else len(decl),
                calls=calls,walks=walks)


def compare_pipeline(out, rounds, variants):
    rng=Random(42)
    for rep in range(rounds+1):
        for ds in DATASETS:
            order=list(variants)
            rng.shuffle(order)
            ref=load(out/'profiles'/f'{ds}.json')
            decisions={n:all(ref['edge_types'][n]['brc'][p] for p in d)
                       for n,d in ref['declared_brc'].items() if d}
            for variant in order:
                path=out/'pipeline'/f'{rep:02d}-{ds}-{variant}.json'
                if path.exists():
                    continue
                raw=subprocess.check_output([sys.executable,'-B','-m','experiments.improvement_timing',
                                             'single',str(out),ds,variant],text=True)
                row=json.loads(raw)
                assert row['coverage']==ref['coverage'] and row['verdict']==ref['extended_conformance']
                assert row['decisions']==decisions
                save(path,row|dict(round=rep,order=order,dataset=ds,variant=variant))
                print(rep,ds,variant,round(row['seconds'],3),flush=True)


def per_type(out, repeats):
    rng=Random(42)
    for ds in DATASETS:
        path=out/'equivalence'/f'{ds}.json'
        if path.exists():
            continue
        schema=load_schema(INPUT/f'{ds}-brc.pgs')
        _,_,rel,_,_,_,_=project(schema,INPUT/f'{ds}-all.csv',EXPORT_TYPE_HINTS.get(ds,{}))
        ref=load(out/'profiles'/f'{ds}.json')
        result={}
        for name,original in schema.declarations.items():
            if not original:
                continue
            chosen=plans(schema,name)
            prepared=prepare(rel[name])
            expected=sorted(p for p in original if not ref['edge_types'][name]['brc'][p])
            result[name]={'conditions':{v:sorted(chosen[v]) for v in VARIANTS}}
            for mode in ('decision','diagnostic'):
                times=defaultdict(list)
                work={}
                groups=defaultdict(list)
                for v in VARIANTS:
                    fusion=v if v in ('C','W') and {'TRA','ANT'}<=chosen[v] else 'separate'
                    groups[chosen[v],fusion].append(v)
                for rep in range(repeats+5):
                    order=list(groups.values())
                    rng.shuffle(order)
                    for equivalent in order:
                        v=equivalent[0]
                        then=perf_counter()
                        got,calls,walks=check(original,chosen[v],v,prepared,mode=='diagnostic')
                        elapsed=perf_counter()-then
                        assert got==(expected if mode=='diagnostic' else not expected),(ds,name,v,got,expected)
                        for alias in equivalent:
                            if rep>=5:
                                times[alias].append(elapsed)
                            work[alias]=dict(calls=calls,walks=walks,measured_as=v)
                result[name][mode]={v:summarize(times[v])|work[v]|{'seconds':times[v]} for v in VARIANTS}
        save(path,dict(dataset=ds,repeats=repeats,warmups=5,rows=result))
        print('prepared',ds,flush=True)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('mode',choices=('single','pipeline','prepared'))
    parser.add_argument('out',type=Path)
    parser.add_argument('args',nargs='*')
    args=parser.parse_args()
    if args.mode=='single':
        print(json.dumps(pipeline(*args.args)))
    elif args.mode=='pipeline':
        compare_pipeline(args.out,int(args.args[0]),args.args[1:] or PIPELINE)
    else:
        per_type(args.out,int(args.args[0]))


if __name__=='__main__':
    main()
