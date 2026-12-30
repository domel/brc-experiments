"""Measure permanent edits and multiple type matches on controlled inputs."""

import argparse
from collections import Counter
import csv
from dataclasses import replace
from pathlib import Path
from random import Random
import sys
from tempfile import TemporaryDirectory
from time import perf_counter

from .benchmark_incremental import Incremental
from .benchmark_validation import INPUT, checks_for, index_pairs, peak_mib
from .improvement_analysis import endpoint_disjoint, load, save, summarize
from .pgs import load_schema
from .profile_brc import EXPORT_TYPE_HINTS, column_types, project
from .relations import profile

STREAMS={'pole':'FamilyRelType','wordnet':'HyponymType','owl2bench':'Edge_ACA_sameProgrammeAs'}
OVERLAP={'pole':'FamilyRelType','mb6':'SynapseToType'}


def read_relation(ds, name):
    schema=load_schema(INPUT/f'{ds}-brc.pgs')
    return project(schema,INPUT/f'{ds}-all.csv',EXPORT_TYPE_HINTS.get(ds,{}),retain_types={name})[2][name]


def generate(pairs, count, seed):
    rng=Random(seed)
    current=Counter(pairs)
    base=sorted(pairs)
    novel=max(v for p in pairs for v in p)+1
    edited=[]
    for i in range(count):
        mode=i%5
        if mode in (0,1):
            # Fresh source nodes avoid forcing dense closure while still increasing the active domain.
            a,b=rng.choice(base)
            p=(novel,b) if mode==0 else (a,novel)
            novel+=1
            delta=1
        else:
            p=rng.choice(base)
            while p not in current:
                p=rng.choice(base)
            if mode==2:
                delta=-1
            elif mode==3 or current[p]==1:
                delta=1
            else:
                delta=-1
        current[p]+=delta
        if not current[p]:
            del current[p]
        edited.append((p,delta))
    return edited,current


def full_flags(pairs):
    outgoing,active,_=index_pairs(pairs)
    return {p:f()[0] for p,f in checks_for(pairs,outgoing,active).items()}


def streams(out,count,seeds, selected=None):
    for ds,name in STREAMS.items():
        if selected and ds!=selected:
            continue
        pairs=read_relation(ds,name)
        for seed in seeds:
            file=out/'streams'/f'{ds}-{seed}.json'
            if file.exists():
                continue
            edits, final=generate(pairs,count,seed)
            reference=Counter(pairs)
            state=Incremental(pairs)
            outcomes=[]
            changes=Counter()
            active_counts=[]
            for pair,delta in edits:
                changed,_=state.update(pair,delta)
                changes['pair' if changed else 'multiplicity']+=1
                changes['insert_or_add' if delta>0 else 'delete_or_remove']+=1
                active_counts.append(len(state.active))
                reference[pair]+=delta
                if reference[pair]==0:
                    del reference[pair]
                assert state.counts==reference and state.pairs==reference.keys()
                outcomes.append(state.flags())
            assert state.counts==final and set(final)!=pairs
            # Full batches of size one compare every independent state and decision.
            rows={}
            for size in (1,10,100,1000):
                modes=('inc','full','full-reuse') if size==1 and seed==42 else ('inc','full')
                for name in modes:
                    start=perf_counter()
                    state=Incremental(pairs) if name=='inc' else Counter(pairs)
                    setup=perf_counter()-start
                    timings=[]
                    recycles=0
                    candidates=0
                    flags=None
                    for i in range(0,len(edits),size):
                        begin=perf_counter()
                        rebuild=False
                        for pair,delta in edits[i:i+size]:
                            if name=='inc':
                                cyclic=state.cyclic
                                changed,n=state.update(pair,delta)
                                candidates+=n
                                recycles+=bool(cyclic and changed and delta<0)
                            else:
                                old=state[pair]
                                state[pair]+=delta
                                rebuild|=bool(old)!=bool(state[pair])
                                if not state[pair]:
                                    del state[pair]
                        if name=='inc':
                            flags=state.flags()
                        elif name=='full' or rebuild or flags is None:
                            flags=full_flags(set(state))
                        timings.append(perf_counter()-begin)
                        assert flags==outcomes[min(i+size,len(edits))-1]
                    rows[f'{size}/{name}']=dict(measurements=timings,setup=setup,
                            total=setup+sum(timings),batch=summarize(timings),recycles=recycles,candidates=candidates)
            save(file,dict(dataset=ds,seed=seed,edits=edits,initial=len(pairs),final=len(final),
                           decisions=outcomes,comparison=rows,process_rss_mib=peak_mib(),
                           arrangement=dict(changes),active_range=[min(active_counts),max(active_counts)],
                           cyclic_states=sum(not flags['ACC'] for flags in outcomes)))
            print('stream',ds,seed,flush=True)


def overlap(out):
    for ds,name in OVERLAP.items():
        schema=load_schema(INPUT/f'{ds}-brc.pgs')
        source=INPUT/f'{ds}-all.csv'
        overrides=EXPORT_TYPE_HINTS.get(ds,{})
        ref=load(out/'profiles'/f'{ds}.json')
        output=[]
        for fixed in (False,True):
            for k in (1,2,4,8):
                edge_types=dict(schema.edges)
                declarations=dict(schema.declarations)
                a,e,b=schema.edges[name]
                for i in range(7 if fixed else k-1):
                    clone=f'Extra{i}'
                    edge_types[clone]=schema.edges[name] if i<k-1 else (
                        a,tuple(replace(x,labels=frozenset({f'Absent{i}'}),open_labels=False) for x in e),b)
                    declarations[clone]=schema.declarations.get(name,frozenset())
                candidate=replace(schema,edges=edge_types,declarations=declarations)
                times=[]
                for run in range(4):
                    start=perf_counter()
                    coverage,_,pairs,matched,_,_,_=project(candidate,source,overrides)
                    projection=perf_counter()-start
                    start=perf_counter()
                    indexes={n:index_pairs(r) for n,r in pairs.items()}
                    index=perf_counter()-start
                    stored_pairs=sum(map(len,pairs.values()))
                    start=perf_counter()
                    flags={n:{p:f()[0] for p,f in checks_for(r,indexes[n][0],indexes[n][1]).items()}
                           for n,r in pairs.items()}
                    decision=perf_counter()-start
                    assert coverage['multi_match_edges']==(ref['edge_types'][name]['matched_edges'] if k>1 else 0)
                    assert {n:flags[n] for n in schema.edges}=={n:r['brc'] for n,r in ref['edge_types'].items()}
                    for n in set(edge_types)-schema.edges.keys():
                        assert pairs[n]==(pairs[name] if matched[n] else set())
                        if matched[n]:
                            assert endpoint_disjoint(edge_types[n])==endpoint_disjoint(schema.edges[name])
                    if run:
                        times.append(dict(projection=projection,index=index,decision=decision))
                    del indexes,pairs
                output.append(dict(fixed=fixed,k=k,coverage=dict(coverage),matched=sum(matched.values()),
                                   pairs=stored_pairs,times=times))
        save(out/'overlap'/f'{ds}.json',output)
        print('overlap',ds,flush=True)


def multiplicity(out):
    schema=load_schema(INPUT/'pole-brc.pgs')
    source=INPUT/'pole-all.csv'
    base=project(schema,source,{})
    result={}
    for k in (1,2,5,10):
        with TemporaryDirectory() as work:
            target=Path(work)/'duplicates.csv'
            with source.open(newline='') as f,target.open('w',newline='') as g:
                r,w=csv.reader(f),csv.writer(g)
                header=next(r)
                w.writerow(header)
                pos,_,_=column_types(header,{})
                for row in r:
                    if row:
                        w.writerows([row]*(1 if row[pos['_id']] else k))
            times=[]
            for i in range(6):
                start=perf_counter()
                p=project(schema,target,{})
                elapsed=perf_counter()-start
                assert p[2]==base[2] and p[0]['edges']==k*base[0]['edges']
                if i:
                    times.append(elapsed)
            result[k]=dict(seconds=times,summary=summarize(times),physical_edges=p[0]['edges'])
    save(out/'scaling'/'multiplicity.json',result)


def memory(out, ds, mode, count, seed):
    pairs=read_relation(ds,STREAMS[ds])
    edits,final=generate(pairs,count,seed)
    del final
    state=Incremental(pairs) if mode=='inc' else Counter(pairs)
    for pair,delta in edits:
        if mode=='inc':
            state.update(pair,delta)
        else:
            state[pair]+=delta
            if state[pair]==0:
                del state[pair]
    result=state.flags() if mode=='inc' else full_flags(set(state))
    save(out/'streams'/f'peak-{ds}-{mode}.json',dict(dataset=ds,seed=seed,mode=mode,
         edits=count,peak_rss_mib=peak_mib(),verdict=result,
         scope='Process high-water mark including projection and one batch. No concurrent reference state.'))


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('out',type=Path)
    parser.add_argument('task',choices=('streams','overlap','multiplicity','memory'))
    parser.add_argument('--seeds',type=int,nargs='+',default=[42,43,44])
    parser.add_argument('--count',type=int,default=1000)
    parser.add_argument('--dataset',choices=STREAMS)
    parser.add_argument('--method',choices=('inc','full'))
    args=parser.parse_args()
    if args.task=='streams':
        streams(args.out,args.count,args.seeds,args.dataset)
    elif args.task=='memory':
        memory(args.out,args.dataset,args.method,args.count,args.seeds[0])
    else:
        globals()[args.task](args.out)


if __name__=='__main__':
    main()
