"""Controlled changes in typed relations, exchange checks and occurrence witnesses."""

import argparse
from collections import Counter, defaultdict, deque
import csv
from pathlib import Path
from random import Random
import sys
from tempfile import TemporaryDirectory
from time import perf_counter

from .benchmark_mutations import cycle_edges, topological
from .benchmark_validation import DATASETS, INPUT
from .improvement_analysis import GUARANTEED, load, save
from .pgs import load_schema
from .profile_brc import EXPORT_TYPE_HINTS, column_types, project
from .relations import profile


def relation(ds, name):
    schema=load_schema(INPUT/f'{ds}-brc.pgs')
    return project(schema,INPUT/f'{ds}-all.csv',EXPORT_TYPE_HINTS.get(ds,{}),retain_types={name})[2][name]


def cycle_trial(pairs, path, source):
    edge=(path[-1],path[0])
    assert edge not in pairs and edge[::-1] not in pairs
    edited=pairs|{edge}
    found=cycle_edges(edited)
    initial,changed=profile(pairs),profile(edited)
    assert initial['brc']['ACC'] and changed['brc']['ASM'] and not changed['brc']['ACC']
    assert topological(edited) is None and edge in found
    order=topological(pairs)
    position={v:i for i,v in enumerate(order)}
    control=next(((x,z) for x in path for z in reversed(path)
                  if position[x]<position[z] and (x,z) not in pairs),None)
    assert control is not None and topological(pairs|{control}) is not None
    return dict(source=source,path=path,length=len(path),inserted=edge,control=control,
                reports=len(found),recovered=1,precision=1/len(found),
                cycle=changed['witnesses']['ACC_cycle'])


def extended_mutations(out):
    pairs=relation('wordnet','HyponymType')
    adjacency=defaultdict(set)
    for x,y in pairs:
        adjacency[x].add(y)
    lengths=(3,5,10,50)
    candidates=defaultdict(list)
    rng=Random(42)
    roots=rng.sample(sorted(adjacency),min(5000,len(adjacency)))
    for root in roots:
        route={root:(root,)}
        queue=deque([root])
        while queue:
            x=queue.popleft()
            if len(route[x])>=max(lengths):
                continue
            for y in sorted(adjacency[x]):
                if y in route:
                    continue
                route[y]=route[x]+(y,)
                queue.append(y)
                length=len(route[y])
                if length in lengths and len(candidates[length])<5 and (root,y) not in pairs:
                    candidates[length].append(route[y])
        if all(len(candidates[k])==5 for k in lengths):
            break
    acc=[]
    for k in lengths:
        p=set(zip(range(k-1),range(1,k)))
        acc.append(cycle_trial(p,tuple(range(k)),'synthetic'))
        acc.extend(cycle_trial(pairs,c,'wordnet') for c in candidates[k])
    ntr=[]
    for key,base in [('last',{(0,1),(1,2)}),('one_of_two',{(0,1),(1,2),(3,4),(4,5)}),
                     ('several_middle_nodes',{(0,1),(1,2),(0,3),(3,2)})]:
        old,new=(profile(r,count_all_walks=True) for r in (base,base|{(0,2)}))
        assert old['brc']['NTR'] and new['brc']['NTR']==(key=='one_of_two')
        ntr.append(dict(case=key,original=sorted(base),inserted=(0,2),before=old,after=new))
    save(out/'mutations-extended'/'controls.json',dict(seed=42,root_budget=len(roots),acc=acc,ntr=ntr))


def exchange(out):
    # Reuse the archived physical round trip and check additional operations on projections.
    base={ds:load(out/'roundtrip'/f'{ds}.json') for ds in DATASETS}
    assert all(r['all_type_projections_equal'] and r['all_identifiers_and_cells_equal'] for r in base.values())
    schema=load_schema(INPUT/'pole-brc.pgs')
    _,_,relations,_,_,_,_=project(schema,INPUT/'pole-all.csv',{})
    variants={}
    for name,pairs in relations.items():
        rng=Random(42)
        before=profile(pairs,count_all_walks=True)
        nodes=sorted({x for p in pairs for x in p})
        reverse=dict(zip(nodes,reversed(nodes)))
        renamed={(reverse[x],reverse[y]) for x,y in pairs}
        assert {(reverse[x],reverse[y]) for x,y in renamed}==pairs
        selected=set(rng.sample(nodes,len(nodes)//2))
        tests={'rename':renamed,'without_loops':{(x,y) for x,y in pairs if x!=y},
               'one_direction':{(x,y) for x,y in pairs if x<=y or (y,x) not in pairs},
               'induced':{(x,y) for x,y in pairs if x in selected and y in selected}}
        for seed in (42,43,44):
            ordered=sorted(pairs)
            tests[f'drop_pairs_{seed}']=pairs-set(Random(seed).sample(ordered,len(pairs)//10))
        rows={}
        for key,test in tests.items():
            facts=profile(test,count_all_walks=True)
            if key=='rename':
                assert facts['brc']==before['brc']
            else:
                assert test<=pairs and all(not before['brc'][p] or facts['brc'][p] for p in
                                            ('IRF','ANS','ASM','ACC','ANT'))
            rows[key]=facts
        variants[name]=dict(before=before,after=rows)
    merge_before=profile({(0,1),(1,2)},count_all_walks=True)
    merge_after=profile({(0,1),(1,0)},count_all_walks=True)
    assert all(merge_before['brc'][p] and not merge_after['brc'][p] for p in ('ACC','ASM'))
    save(out/'exchange'/'variants.json',dict(projection_dataset='pole',variants=variants,
             merge={'map':[0,1,0],'before':merge_before,'after':merge_after},
             archived_roundtrip={k:{'dropped':v['dropped_edge_rows'],'types':len(v['edge_types'])} for k,v in base.items()}))


REPAIRS={
    'mb6': {'SYNAPSES_TO':'drop-example'},
    'icij': {'same_id_as':'loop'},
    'wordnet': {'similar':'bidirectional','verb_group':'bidirectional'},
}


def repaired_export(ds, target):
    edits=Counter()
    emitted=set()
    with (INPUT/f'{ds}-all.csv').open(newline='',encoding='utf-8-sig') as source, target.open('w',newline='') as dest:
        csv.field_size_limit(sys.maxsize)
        reader=csv.reader(source)
        header=next(reader)
        ix,_,_=column_types(header,EXPORT_TYPE_HINTS.get(ds,{}))
        writer=csv.writer(dest)
        writer.writerow(header)
        for row in reader:
            if not row:
                continue
            label=row[ix['_type']]
            rule=REPAIRS[ds].get(label)
            a,b=(row[ix[p]] for p in ('_start','_end'))
            if rule is None or rule=='drop-example' and (a,b)!=('456355','456320'):
                writer.writerow(row)
            else:
                edits['removed']+=1
                if rule=='drop-example' or label in emitted or a==b:
                    continue
                revised=list(row)
                if rule=='loop':
                    revised[ix['_end']]=a
                    writer.writerow(revised)
                    edits['added']+=1
                else:
                    writer.writerow(row)
                    revised[ix['_start']],revised[ix['_end']]=b,a
                    writer.writerow(revised)
                    edits['added']+=2
                emitted.add(label)
    return dict(edits)


def compact_witnesses(ds, schema, graph, relations, ids, out):
    """Build disjoint unions of small induced subgraphs of a checked model."""
    annotated={n for n,d in schema.declarations.items() if d}
    ntr={n for n,d in schema.declarations.items() if 'NTR' in d}
    required=[ntr, ntr or {next(iter(relations))}, annotated, set(relations)]
    components={}
    membership=defaultdict(set)
    for name,pairs in relations.items():
        witness=profile(pairs)['witnesses']['TRA_open_walk'] if name in ntr else min(pairs)
        vertices={ids[v] for v in witness}
        components[name]=dict(nodes=[],edges={})
        for v in vertices:
            membership[v].add(name)
    overrides=EXPORT_TYPE_HINTS.get(ds,{})
    with graph.open(newline='') as source:
        r=csv.reader(source)
        header=next(r)
        ix,_,_=column_types(header,overrides)
        for record in r:
            vertex=record[ix['_id']]
            if vertex:
                for name in membership.get(vertex,()):
                    node=record.copy()
                    node[ix['_id']]=f'{name}/{vertex}'
                    components[name]['nodes'].append(node)
            else:
                x,y,label=(record[ix[key]] for key in ('_start','_end','_type'))
                if x not in membership or y not in membership:
                    continue
                for name in membership[x] & membership[y]:
                    edge=record.copy()
                    edge[ix['_start']]=f'{name}/{x}'
                    edge[ix['_end']]=f'{name}/{y}'
                    components[name]['edges'].setdefault((x,y,label),edge)
    result=[]
    for mode,names in enumerate(required):
        target=out/'satisfiability-occurrence'/f'{ds}-SAT-{mode}.csv'
        target.parent.mkdir(parents=True,exist_ok=True)
        started=perf_counter()
        with target.open('w',newline='') as dest:
            w=csv.writer(dest)
            w.writerow(header)
            for name in sorted(names):
                w.writerows(components[name]['nodes'])
            for name in sorted(names):
                w.writerows(components[name]['edges'].values())
        cov,_,projections,*_=project(schema,target,overrides)
        assert not (cov['unmatched_edges'] or cov['unmatched_nodes'])
        assert all(projections[name] for name in names)
        assert all(d<={p for p,v in profile(projections[n])['brc'].items() if v}
                   for n,d in schema.declarations.items())
        r=len(ntr)
        q=len(names-ntr)
        assert cov['nodes']<=3*r+2*q and cov['edges']<=(9*r+4*q)*len(relations)
        result.append(dict(mode=mode,required=sorted(names),coverage=dict(cov),
                           verification_seconds=perf_counter()-started,
                           csv=target.name,typed_occurrences=sorted(n for n,v in projections.items() if v)))
    return result


def occurrences(out):
    old=load(out/'satisfiability'/'satisfiability.json')
    result={}
    for ds in DATASETS:
        prior=load(out/'profiles'/f'{ds}.json')
        t=perf_counter()
        compact=None
        if prior['extended_conformance']:
            method='original export'
            coverage=prior['coverage']
            sizes={name:r['pairs'] for name,r in prior['edge_types'].items()}
            edits={}
            model_flags={name:r['brc'] for name,r in prior['edge_types'].items()}
        else:
            method='constructed export variant'
            schema=load_schema(INPUT/f'{ds}-brc.pgs')
            with TemporaryDirectory() as work:
                graph=Path(work)/'witness.csv'
                edits=repaired_export(ds,graph)
                coverage,_,rows,_,_,ids,_=project(schema,graph,EXPORT_TYPE_HINTS.get(ds,{}))
                sizes={name:len(r) for name,r in rows.items()}
                model_flags={name:profile(r)['brc'] for name,r in rows.items()}
                assert not (coverage['unmatched_edges'] or coverage['unmatched_nodes'])
                assert all(model_flags[n][p] for n,decl in schema.declarations.items() for p in decl)
                compact=compact_witnesses(ds,schema,graph,rows,ids,out)
        assert all(sizes.values())
        required=sorted(n for n,v in prior['declared_brc'].items() if v)
        result[ds]=dict(seconds=perf_counter()-t,method=method,coverage=dict(coverage),sizes=sizes,
                        edits=edits,profiles=model_flags,required=required,compact=compact,
                        sat=[old['corpus'][ds]['sat'], True, True, True],all_types=sorted(sizes))
        save(out/'satisfiability-occurrence'/'corpus.json',result)


def occurrence_controls(out):
    from dataclasses import asdict
    from .satisfiability import FiniteSchema, brute_force, solve_bounded, solve_smt, validate_witness
    a=('A','p','B')
    cases={
        'empty_only_type':FiniteSchema(('A','B'),{'required':{a},'free':{('A','q','B')}},
                                     {'required':{'SYM','ASM'}}),
        'overlapping_conflict':FiniteSchema(('A','B'),{'walk':{a,('B','p','A')},'closure':{a,('B','p','A')}},
                                          {'walk':{'TRA'},'closure':{'NTR'}}),
        'disjoint_witnesses':FiniteSchema(('A','B','C','D'),
            {'first':{a,('B','p','A')},'second':{('C','q','D'),('D','q','C')}},
            {'first':{'NTR'},'second':{'NTR'}}),
        'required_loop':FiniteSchema(('A',),{'required':{('A','p','A')}},{'required':{'REF','SYM'}}),
    }
    result={}
    for key,schema in cases.items():
        rows=[]
        for name in schema.types:
            occurrence='NTR' not in schema.declarations.get(name,())
            cv,n=solve_bounded(schema,name,occurrence)
            sv=solve_smt(schema,name,occurrence)
            bv=brute_force(schema,name,occurrence)
            assert bool(cv)==bool(sv)==bool(bv)
            assert all(v is None or validate_witness(schema,name,v,occurrence) for v in (cv,sv,bv))
            rows.append(dict(target=name,occurrence=occurrence,layouts=n,witness=asdict(cv) if cv else None))
        result[key]=rows
    assert [r['witness'] is not None for r in result['empty_only_type']]==[False,True]
    assert result['overlapping_conflict'][1]['witness'] is None
    assert all(r['witness'] for r in result['disjoint_witnesses'])
    from .benchmark_satisfiability import compile_closed_schema
    from .satisfiability import ntr_types
    original,_=compile_closed_schema(load_schema(INPUT/'wordnet-brc.pgs'))
    types=original.types | {'GeneralLexicalLink':original.types['SimilarType'] | original.types['VerbGroupType']}
    wordnet={}
    for prop in ('IRF','ACC'):
        declarations=original.declarations | {'GeneralLexicalLink':{prop}}
        variant=FiniteSchema(original.nodes,types,declarations)
        checks={}
        for name in ntr_types(variant):
            cnf,_=solve_bounded(variant,name)
            smt=solve_smt(variant,name)
            assert bool(cnf)==bool(smt)
            assert all(w is None or validate_witness(variant,name,w) for w in (cnf,smt))
            checks[name]=cnf is not None
        wordnet[prop]=checks
    assert all(wordnet['IRF'].values()) and not wordnet['ACC']['VerbGroupType']
    result['wordnet_generic_type']=wordnet
    save(out/'satisfiability-occurrence'/'controls.json',result)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('out',type=Path)
    parser.add_argument('task',choices=('extended_mutations','exchange','occurrences','occurrence_controls'))
    args=parser.parse_args()
    globals()[args.task](args.out)


if __name__=='__main__':
    main()
