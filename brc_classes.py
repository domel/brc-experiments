#!/usr/bin/env python3
"""Verify the truth profiles and print the two tables in Appendix B as LaTeX."""

from collections import defaultdict
from itertools import product
from typing import FrozenSet

PROPERTIES = "REF SYM TRA IRF ANS ASM ACC NTR ANT".split()
Profile = FrozenSet[str]
EMPTY_PROFILE = frozenset(PROPERTIES) - {"NTR"}


def truth_profile(nodes, pairs) -> Profile:
    active = {node for pair in pairs for node in pair}
    diagonal = {(node, node) for node in active}
    converse = {(target, source) for source, target in pairs}
    composed = {(x, z) for x, y in pairs for u, z in pairs if y == u}
    reachable = set(pairs)
    for middle in nodes:
        reachable |= {
            (source, target)
            for source in nodes
            for target in nodes
            if (source, middle) in reachable and (middle, target) in reachable
        }
    flags = (
        diagonal <= pairs,
        pairs == converse,
        composed <= pairs,
        not (diagonal & pairs),
        (pairs & converse) <= diagonal,
        not (pairs & converse),
        not (diagonal & reachable),
        not composed <= pairs,
        not (composed & pairs),
    )
    return frozenset(name for name, holds in zip(PROPERTIES, flags) if holds)


def satisfies_necessary_conditions(profile: Profile) -> bool:
    if profile == EMPTY_PROFILE:
        return True

    ref, sym, tra, irf, ans, asm, acc, ntr, ant = (
        name in profile for name in PROPERTIES
    )
    return (
        ntr != tra
        and asm == (irf and ans)
        and (not acc or asm)
        and (not (tra and irf) or acc)
        and (not ant or irf)
        and (not (sym and ans) or tra)
        and (not (sym and tra) or ref)
        and not (sym and asm)
        and not (ref and irf)
    )


def order(properties):
    return len(properties), tuple(i for i, p in enumerate(PROPERTIES) if p in properties)


def describe(properties):
    return ", ".join(p for p in PROPERTIES if p in properties) or r"$\varnothing$"


def print_tables(witnesses, classes):
    print(r"""\begin{table}[htbp]
\centering\small
\begin{tabular}{@{}ll@{}}
\toprule
True properties & Pairs in a witness \\
\midrule""")
    for profile in sorted(witnesses, key=order):
        pairs = witnesses[profile]
        relation = ",".join(f"{x}{y}" for x, y in sorted(pairs)) or r"\varnothing"
        print(f"{describe(profile)} & ${relation}$ " + r"\\")
    print(r"""\bottomrule
\end{tabular}
\caption{All realizable profiles. A token $xy$ denotes the pair $(x,y)$.
Each carrier consists of the displayed endpoints.}
\label{tab:profile-witnesses}
\end{table}

\begin{table}[tbp]
\centering\small
\begin{tabular}{@{}r l r@{}}
\toprule
Class & Semantic closure & Size \\
\midrule""")
    entries = []
    for supporting_profiles, declarations in classes.items():
        closure = frozenset.intersection(*supporting_profiles) if supporting_profiles else None
        entries.append((closure, len(declarations)))
    entries.sort(key=lambda entry: order(entry[0]) if entry[0] is not None else (10, ()))
    for i, (closure, count) in enumerate(entries, start=1):
        name = describe(closure) if closure is not None else "Unsatisfiable"
        print(f"{i} & {name} & {count} " + r"\\")
    print(r"""\bottomrule
\end{tabular}
\caption{The 38 equivalence classes. Each satisfiable class is identified by
its closure. The last column counts declarations in that class.}
\label{tab:class-closures}
\end{table}""")


def main():
    subsets = [
        frozenset(name for name, bit in zip(PROPERTIES, bits) if bit)
        for bits in product((False, True), repeat=len(PROPERTIES))
    ]
    candidates = {p for p in subsets if satisfies_necessary_conditions(p)}

    witnesses = {}
    for size in range(5):
        nodes = range(1, size + 1)
        potential_pairs = list(product(nodes, repeat=2))
        for bits in product((False, True), repeat=len(potential_pairs)):
            pairs = {pair for pair, bit in zip(potential_pairs, bits) if bit}
            witnesses.setdefault(truth_profile(nodes, pairs), pairs)
    assert candidates == witnesses.keys()
    assert len(witnesses) == 23

    classes = defaultdict(list)
    for declaration in subsets:
        signature = frozenset(p for p in witnesses if declaration <= p)
        classes[signature].append(declaration)
    assert len(classes) == 38
    assert len(classes[frozenset()]) == 217
    print_tables(witnesses, classes)


if __name__ == "__main__":
    main()
