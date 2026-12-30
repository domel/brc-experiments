"""Regression cases for endpoint optimization, occurrence and shared projections."""

from dataclasses import replace
from itertools import product

from .improvement_analysis import DECLARATIONS, endpoint_disjoint, labels_overlap, minima, witnesses
from .improvement_timing import check, prepare
from .pgs import Schema, Shape
from .profile_brc import project
from .relations import profile


def test_endpoint_overlap_is_conservative():
    a=Shape(frozenset({'A'}))
    b=Shape(frozenset({'B'}))
    ab=Shape(frozenset({'A','B'}))
    open_a=replace(a,open_labels=True)
    assert not labels_overlap(a,b)
    assert not labels_overlap(a,ab)
    assert labels_overlap(open_a,ab)
    assert not endpoint_disjoint(((a,b),(a,),(b,)))
    assert endpoint_disjoint(((a,),(a,),(b,)))


def test_global_minimum_preserves_original_diagnostics():
    for original in DECLARATIONS:
        chosen=minima()[original]
        for flags, (_,pairs) in witnesses().items():
            prepared=prepare(set(pairs))
            assert check(original,chosen,'G',prepared,False)[0]==(original<=flags)
            assert check(original,chosen,'G',prepared,True)[0]==sorted(original-flags)


def test_project_shared_edges_and_selective_retention(tmp_path):
    a=Shape(frozenset({'A'}))
    ao=replace(a,open_labels=True)
    edge=Shape(frozenset({'EDGE'}))
    edge_open=replace(edge,open_labels=True)
    types={'tra':((a,),(edge,edge_open),(a,)),
           'ntr':((ao,),(edge,),(a,))}
    schema=Schema('share','STRICT',{'nodes':(a,)},types,
                  {'tra':frozenset({'TRA'}),'ntr':frozenset({'NTR'})})
    rows='0,A,,,\n1,A,,,\n2,A,,,\n,,0,1,EDGE\n,,1,2,EDGE\n'
    f=tmp_path/'graph.csv'
    for shortcut in (False,True):
        f.write_text('_id,_labels,_start,_end,_type\n'+rows+(',,0,2,EDGE\n' if shortcut else ''))
        coverage,_,rel,matched,*_=project(schema,f,{})
        sc,_,sel,sm,*_=project(schema,f,{},retain_types={'tra'})
        assert coverage==sc and matched==sm and sel=={'tra':rel['tra']}
        assert coverage['multi_match_edges']==2+shortcut
        assert matched['tra']==matched['ntr']==2+shortcut
        assert rel['tra']==rel['ntr']
        assert profile(rel['tra'])['brc']['TRA']==shortcut
        assert profile(rel['ntr'])['brc']['NTR']!=shortcut

    # The open endpoint type includes the additional label at vertex 2.
    schema=Schema('subset','STRICT',{'nodes':(ao,)},
                  {'general':((ao,),(edge,),(ao,)),
                   'narrow':((a,),(edge,),(a,))},{})
    f.write_text('_id,_labels,_start,_end,_type\n0,A,,,\n1,A,,,\n2,A:B,,,\n,,0,1,EDGE\n,,1,2,EDGE\n')
    coverage,_,rel,matched,*_=project(schema,f,{})
    assert coverage['multi_match_edges']==1 and coverage['unmatched_edges']==0
    assert matched['general']==2 and matched['narrow']==1
    assert rel=={'general':{(0,1),(1,2)},'narrow':{(0,1)}}
