"""Equivalent workload comparisons and controlled relation scaling."""

import argparse
from collections import Counter, defaultdict
from pathlib import Path
from random import Random
from time import perf_counter

from .benchmark_validation import INPUT, checks_for, index_pairs, peak_mib, walk_check
from .improvement_analysis import load, save, summarize
from .pgs import load_schema
from .profile_brc import EXPORT_TYPE_HINTS, project
from .relations import profile


CASES = {
    "pole": "FamilyRelType",
    "mb6": "SynapseToType",
    "owl2bench": "Edge_ACA_sharesCourseWith",
    "icij": "OfficerOfType",
}

SQL_OPEN = """SELECT 1 FROM pairs a JOIN pairs b ON a.y=b.x
              WHERE NOT EXISTS (SELECT 1 FROM pairs c WHERE c.x=a.x AND c.y=b.y)"""


def samples(tasks, reps, warmups):
    rng=Random(42)
    values=defaultdict(list)
    for rep in range(reps+warmups):
        order=list(tasks)
        rng.shuffle(order)
        for key in order:
            run, expected=tasks[key]
            start=perf_counter()
            got=run()
            elapsed=perf_counter()-start
            assert type(got) is type(expected) and got==expected,(key,got,expected)
            if rep>=warmups:
                values[key].append(elapsed)
    return {k:summarize(v)|{'seconds':v} for k,v in values.items()}


def count_violations(pairs, out, prop):
    if prop=='ASM':
        return sum((y,x) in pairs for x,y in pairs)
    return sum(z not in target for target in out.values() for y in target for z in out.get(y,()))


def cypher_load(session, ds, pairs):
    rel=f"BENCH_{ds.upper()}"
    start=perf_counter()
    session.run('CREATE INDEX improvement_node IF NOT EXISTS FOR (n:Improvement) ON (n.dataset,n.vertex)').consume()
    session.run('CALL db.awaitIndexes()').consume()
    vertices=sorted({v for e in pairs for v in e})
    for i in range(0,len(vertices),20000):
        session.run('UNWIND $ids AS v CREATE (:Improvement {dataset:$ds,vertex:v})',
                    ds=ds,ids=vertices[i:i+20000]).consume()
    for i in range(0,len(pairs),10000):
        session.run(f'UNWIND $pairs AS p MATCH (a:Improvement {{dataset:$ds,vertex:p[0]}}) '
                    f'MATCH (b:Improvement {{dataset:$ds,vertex:p[1]}}) CREATE (a)-[:{rel}]->(b)',
                    ds=ds,pairs=pairs[i:i+10000]).consume()
    return perf_counter()-start


def backends(out, uri):
    from neo4j import GraphDatabase
    import duckdb
    import numpy as np
    import pyarrow as pa
    with GraphDatabase.driver(uri) as driver, driver.session(database='neo4j') as session:
        for ds,n in {'empty':None,'small':None,**CASES}.items():
            path=out/'backends'/f'{ds}.json'
            if path.exists():
                continue
            if ds=='empty':
                pairs=set()
            elif ds=='small':
                pairs=set([(0,0),(0,0),(1,2),(2,1),(3,4),(4,6),(3,5),(5,6)])
            else:
                schema=load_schema(INPUT/f'{ds}-brc.pgs')
                _,_,relations,_,_,_,_=project(schema,INPUT/f'{ds}-all.csv',EXPORT_TYPE_HINTS.get(ds,{}),retain_types={n})
                pairs=relations[n]
            ordered=sorted(pairs)
            outgoing,active,walks=index_pairs(pairs)
            checks=checks_for(pairs,outgoing,active)
            p=profile(pairs,count_all_walks=True)
            expected={'ASM':p['loops']+2*p['reciprocal_distinct_node_pairs'],'TRA':p['open_walks']}
            sql={'ASM': 'SELECT 1 FROM pairs p JOIN pairs q ON p.x=q.y AND p.y=q.x','TRA':SQL_OPEN}
            rel=f'BENCH_{ds.upper()}'
            pattern={'ASM':f'MATCH (x)-[:{rel}]->(y) WHERE (y)-[:{rel}]->(x)',
                     'TRA':f'MATCH (x)-[:{rel}]->(y) MATCH (y)-[:{rel}]->(z) WHERE NOT (x)-[:{rel}]->(z)'}
            sql_queries={}
            cypher={}
            timing={}
            plans={}
            # A previous interrupted load is confined to this dedicated database.
            if session.run('MATCH (n:Improvement {dataset:$ds}) RETURN count(n)',ds=ds).single()[0]:
                session.run('MATCH (n:Improvement {dataset:$ds}) CALL (n) { DETACH DELETE n } IN TRANSACTIONS OF 10000 ROWS',ds=ds).consume()
            timing['neo4j_load']=cypher_load(session,ds,ordered)
            db_pairs={(r[0],r[1]) for r in session.run(f'MATCH (x)-[:{rel}]->(y) RETURN x.vertex,y.vertex')}
            assert db_pairs==pairs
            del db_pairs
            with duckdb.connect(config={'threads':'1'}) as conn:
                xy=np.array(ordered,dtype=np.int64).reshape(-1,2)
                conn.register('endpoints',pa.table({'x':xy[:,0],'y':xy[:,1]}))
                start=perf_counter()
                conn.execute('CREATE TABLE pairs AS FROM endpoints')
                timing['duckdb_load']=perf_counter()-start
                assert set(conn.execute('SELECT x,y FROM pairs').fetchall())==pairs
                tasks={}
                for prop,num in expected.items():
                    for mode in ('decision','count'):
                        suffix=f'{prop}/{mode}'
                        if mode=='decision':
                            query=f'SELECT NOT EXISTS ({sql[prop]})'
                            cq=f'RETURN NOT EXISTS {{ {pattern[prop]} }} AS result'
                            py=lambda prop=prop: checks[prop]()[0]
                            value=num==0
                        else:
                            query=f'SELECT count(*) FROM ({sql[prop]}) violations'
                            cq=f'{pattern[prop]} RETURN count(*) AS result'
                            py=lambda prop=prop: count_violations(pairs,outgoing,prop)
                            value=num
                        sql_queries[suffix]=query
                        cypher[suffix]=cq
                        tasks['python/'+suffix]=(py,value)
                        tasks['duckdb/'+suffix]=(lambda q=query:conn.execute(q).fetchone()[0],value)
                        tasks['neo4j/'+suffix]=(lambda q=cq:session.run(q).single(strict=True)[0],value)
                measured=samples(tasks,15 if n else 1,3 if n else 0)
                for key,query in sql_queries.items():
                    plans['duckdb/'+key]=conn.execute('EXPLAIN '+query).fetchall()
                for key,query in cypher.items():
                    plans['neo4j/'+key]=session.run('EXPLAIN '+query).consume().plan
            save(path,dict(dataset=ds,type=n,pairs=len(pairs),walks=walks,counts=expected,
                           setup=timing,timings=measured,plans=plans,sql=sql_queries,cypher=cypher,
                           duckdb=duckdb.__version__,neo4j=driver.execute_query(
                               "CALL dbms.components() YIELD versions RETURN versions[0] AS version"
                           ).records[0]["version"]))
            print('backend',ds,flush=True)


def layered(k, high):
    a,b=k+1,k+2
    pairs={(i,a if i<k else b) for i in range(k+1)}
    heavy,light=(a,b) if high else (b,a)
    pairs.update((heavy,i) for i in range(k+3,2*k+3))
    pairs.add((light,2*k+3))
    return pairs


def ordered_walks(outgoing, order, want_shortcut, stop):
    count=0
    visited=0
    for start in order:
        targets=outgoing[start]
        for middle in targets:
            for end in outgoing.get(middle,()):
                visited+=1
                if (end in targets)==want_shortcut:
                    count+=1
                    if stop:
                        return count,visited
    return count,visited


def scaling(out, reps=15):
    result={'S1':[],'S2':[],'S3':[]}
    for k in (100,1000,10000,100000):
        pairs={(3*i+j,3*i+j+1) for i in range(k) for j in (0,1)}
        adj,active,w=index_pairs(pairs)
        assert (len(active),len(pairs),w)==(3*k,2*k,k)
        checks=checks_for(pairs,adj,active)
        tasks={'index':(lambda:index_pairs(pairs)[2],k),
               'ASM':(lambda:checks['ASM']()[0],True),
               'ACC':(lambda:checks['ACC']()[0],True),
               'ANT':(lambda:walk_check(adj,True),(False,k))}
        result['S1'].append(dict(k=k,pairs=len(pairs),nodes=len(active),walks=w,rss_mib=peak_mib(),
                                 times=samples(tasks,reps,3)))
    for k in (10,30,100,300,1000,2000,3000):
        histograms=[]
        for high in (False,True):
            pairs=layered(k,high)
            adj,active,w=index_pairs(pairs)
            degrees=[Counter(p[i] for p in pairs) for i in (0,1)]
            histograms.append([Counter(degree[v] for v in active) for degree in degrees])
            assert (len(active),len(pairs),w)==(2*k+4,2*k+2,k*k+1 if high else 2*k)
            corrected=lambda: count_violations(pairs,adj,'TRA')
            times=samples({'ANT':(lambda:walk_check(adj,True),(False,w)),'TRA_count':(corrected,w)},reps,3)
            result['S2'].append(dict(k=k,high=high,pairs=len(pairs),nodes=len(active),walks=w,
                                     degrees=histograms[-1],times=times))
        assert histograms[0]==histograms[1]
    k=30000
    for prop in ('TRA','ANT'):
        blocks=[]
        pairs=set()
        for i in range(k):
            a=3*i
            closed=(i!=0) if prop=='TRA' else (i==0)
            pairs.update(((a,a+1),(a+1,a+2)))
            if closed:
                pairs.add((a,a+2))
            blocks.append(a)
        adj,active,w=index_pairs(pairs)
        assert w==k and walk_check(adj,prop=='ANT')[0]
        for position in (0,k//2,k-1):
            order=blocks[1:]
            order.insert(position,blocks[0])
            assert Counter(order)==Counter(blocks)
            order=[v for a in order for v in (a,a+1)]
            tasks={'decision':(lambda:ordered_walks(adj,order,prop=='ANT',True),(1,position+1)),
                   'count':(lambda:ordered_walks(adj,order,prop=='ANT',False),(1,k))}
            result['S3'].append(dict(property=prop,position=position+1,pairs=len(pairs),walks=k,
                                     times=samples(tasks,reps,3)))
    save(out/'scaling'/'series.json',result)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('task',choices=('backends','scaling'))
    parser.add_argument('out',type=Path)
    parser.add_argument('--neo4j',default='bolt://127.0.0.1:17687')
    args=parser.parse_args()
    if args.task=='backends':
        backends(args.out,args.neo4j)
    else:
        scaling(args.out)


if __name__=='__main__':
    main()
