"""Independent finite checks for the incremental updates and declaration rewrites."""

from itertools import product
from random import Random

from brc_classes import truth_profile, PROPERTIES
from .benchmark_equivalence import PROFILES, minimal, measure
from .benchmark_incremental import Incremental
from .benchmark_roundtrip import encode, decode, canonical_hash
from .benchmark_mutations import cycle_edges


def test_every_single_pair_transition_on_three_vertices():
    potential = list(product(range(3),repeat=2))
    for bits in product((False,True),repeat=9):
        pairs = {p for p,bit in zip(potential,bits) if bit}
        state = Incremental(pairs)
        for pair in potential:
            delta = -1 if pair in pairs else 1
            state.update(pair,delta)
            expected = truth_profile(range(3),state.pairs)
            assert state.flags() == {p:p in expected for p in PROPERTIES}
            walks = [(a,b,c) for a,b in state.pairs for u,c in state.pairs if b == u]
            assert state.opened == sum((a,c) not in state.pairs for a,b,c in walks)
            assert state.closed == sum((a,c) in state.pairs for a,b,c in walks)
            state.update(pair,-delta)
            assert state.pairs == pairs
        if pairs:
            pair = min(pairs)
            before = state.flags()
            assert not state.update(pair,1)[0]
            assert not state.update(pair,-1)[0]
            assert state.flags() == before


def test_all_conjunctive_reductions_preserve_profiles():
    for bits in product((False,True),repeat=9):
        declaration = frozenset(p for p,bit in zip(PROPERTIES,bits) if bit)
        reduced = minimal(declaration)
        assert reduced <= declaration
        assert all((declaration <= p) == (reduced <= p) for p in PROFILES)


def test_fused_diagnostics_distinguish_open_and_closed_walks():
    for pairs in (set(), {(0,1),(1,2)}, {(3,3)}, {(0,1),(1,2),(3,3)}):
        measure(pairs,frozenset({'TRA','ANT'}),Random(42),2,1)


def test_rdf_roundtrip_preserves_lexical_values_and_parallel_edges(tmp_path):
    import csv
    source, rdf, complete, lossy = (tmp_path/name for name in ('input.csv','data.nt','out.csv','lossy.csv'))
    with source.open('w',newline='') as f:
        csv.writer(f).writerows([
            ['_id','_labels','_start','_end','_type','description:string'],
            ['a /ą','Node','','','','quoted "value", line\nnext\tcell'],
            ['b%20','Node','','','',''],
            ['','','a /ą','b%20','REL','a\\b'],
            ['','','a /ą','b%20','REL','a\\b'],
        ])
    assert encode(source,rdf) == 4
    assert decode(rdf,complete,lossy) == 0
    assert canonical_hash(source) == canonical_hash(complete) == canonical_hash(lossy)
    # RDF triples have no graph-level ordering; the inverse must use row IDs.
    rdf.write_text(''.join(reversed(rdf.read_text().splitlines(keepends=True))))
    assert decode(rdf,complete,lossy) == 0
    assert canonical_hash(source) == canonical_hash(complete) == canonical_hash(lossy)


def test_cycle_localization_on_all_three_vertex_relations():
    potential = list(product(range(3),repeat=2))
    for bits in product((False,True),repeat=9):
        pairs = {p for p,bit in zip(potential,bits) if bit}
        expected = set()
        for x,y in pairs:
            reached = {y}
            while True:
                expanded = reached | {v for u,v in pairs if u in reached}
                if expanded == reached:
                    break
                reached = expanded
            if x in reached:
                expected.add((x,y))
        assert set(cycle_edges(pairs)) == expected
