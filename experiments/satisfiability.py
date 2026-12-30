"""Finite-schema satisfiability using witnesses from the paper's three-node bound."""

from collections import defaultdict
from dataclasses import dataclass
from itertools import combinations_with_replacement, product

from brc_classes import truth_profile


@dataclass
class FiniteSchema:
    nodes: tuple
    types: dict
    declarations: dict


@dataclass
class Witness:
    nodes: tuple
    edges: tuple


def ntr_types(schema):
    return [name for name, props in schema.declarations.items() if "NTR" in props]


def required(schema, target, name):
    props = schema.declarations.get(name, frozenset())
    return props if name == target else props - {"NTR"}


def candidates(schema, labels):
    by_triple = defaultdict(list)
    for name, triples in schema.types.items():
        for triple in triples:
            by_triple[triple].append(name)
    return {
        (i, j, label): names for i, j in product(range(len(labels)), repeat=2)
        for (source, label, dest), names in by_triple.items()
        if (source, dest) == (labels[i], labels[j])
    }


def validate_witness(schema, target, witness, occurrence=False):
    if any(label not in schema.nodes for label in witness.nodes):
        return False
    matched = candidates(schema, witness.nodes)
    pairs = {name: set() for name in schema.types}
    for i, j, label in witness.edges:
        if (i, j, label) not in matched:
            return False
        for name in matched[i, j, label]:
            pairs[name].add((i, j))
    if occurrence and not pairs[target]:
        return False
    return all(required(schema, None if occurrence else target, name) <= truth_profile(range(len(witness.nodes)), relation)
               for name, relation in pairs.items())


class CNF:
    def __init__(self):
        self.variables = 1
        self.clauses = [[1]]

    def new(self):
        self.variables += 1
        return self.variables

    def either(self, literals):
        choices = sorted(set(literals))
        if not choices:
            return -1
        if len(choices) == 1:
            return choices[0]
        result = self.new()
        self.clauses.append([-result, *choices])
        self.clauses.extend([result, -lit] for lit in choices)
        return result

    def both(self, *literals):
        return -self.either(-lit for lit in literals)


def encode_cnf(schema, target, labels, choices, occurrence=False):
    cnf = CNF()
    edges = {edge: cnf.new() for edge in choices}
    memberships = defaultdict(list)
    for (i, j, label), names in choices.items():
        for name in names:
            memberships[name, i, j].append(edges[i, j, label])
    if occurrence:
        cnf.clauses.append([edges[e] for e,names in choices.items() if target in names])
    vertices = range(len(labels))
    for name in schema.types:
        props = required(schema, None if occurrence else target, name)
        if not props:
            continue
        r = {(i, j): cnf.either(memberships[name, i, j]) for i, j in product(vertices, repeat=2)}
        for i, j in product(vertices, repeat=2):
            edge = r[i, j]
            reverse = r[j, i]
            if "REF" in props:
                cnf.clauses.extend(([-edge, r[i, i]], [-edge, r[j, j]]))
            if "SYM" in props:
                cnf.clauses.append([-edge, reverse])
            if (("ANS" in props and i != j) or "ASM" in props or "ACC" in props):
                cnf.clauses.append([-edge, -reverse])
            if "IRF" in props and i == j:
                cnf.clauses.append([-edge])
        open_walks = []
        for i, j, k in product(vertices, repeat=3):
            walk = [-r[i, j], -r[j, k]]
            if "TRA" in props:
                cnf.clauses.append([*walk, r[i, k]])
            if "ANT" in props:
                cnf.clauses.append([*walk, -r[i, k]])
            if "ACC" in props and len({i, j, k}) == 3:
                cnf.clauses.append([*walk, -r[k, i]])
            if "NTR" in props:
                open_walks.append(cnf.both(r[i, j], r[j, k], -r[i, k]))
        if "NTR" in props:
            cnf.clauses.append(open_walks)
    return cnf.clauses, edges


def solve_bounded(schema, target, occurrence=False):
    from pysat.solvers import Solver

    layouts = 0
    for size in ((1, 2) if occurrence else (2, 3)):
        for labels in combinations_with_replacement(schema.nodes, size):
            choices = candidates(schema, labels)
            possible = {(i, j) for (i, j, _), names in choices.items() if target in names}
            if occurrence:
                if not possible:
                    continue
            elif not any((i, j) in possible and (j, k) in possible and j != i and j != k
                         for i, j, k in product(range(size), repeat=3)):
                continue
            clauses, edges = encode_cnf(schema, target, labels, choices, occurrence)
            layouts += 1
            with Solver(name="g4", bootstrap_with=clauses) as solver:
                if solver.solve():
                    model = set(solver.get_model())
                    return Witness(labels, tuple(e for e, var in edges.items() if var in model)), layouts
    return None, layouts


def solve_smt(schema, target, occurrence=False):
    """Use symbolic vertex signatures and reachability rather than layout-specific CNF."""
    import z3

    if not schema.nodes:
        return None
    indices = {name: key for key, name in enumerate(schema.nodes)}
    size = 2 if occurrence else 3
    labels = [z3.Int(f"node_{i}") for i in range(size)]
    positions = tuple(product(range(size), repeat=2))
    steps = tuple(product(range(size), repeat=3))
    solver = z3.Solver()
    solver.add(*(z3.And(0 <= label, label < len(indices)) for label in labels))
    allowed = defaultdict(list)
    projections = {}
    for name, triples in schema.types.items():
        by_position = defaultdict(list)
        for i, j in positions:
            for start, value, end in sorted(triples):
                match = z3.And(labels[i] == indices[start], labels[j] == indices[end])
                edge = (i, j, value)
                allowed[edge].append(match)
                by_position[i, j].append((edge, match))
        projections[name] = by_position
    edge_vars = {key: z3.Bool(f"physical_{i}") for i, key in enumerate(allowed)}
    for key, memberships in allowed.items():
        solver.add(z3.Implies(edge_vars[key], z3.Or(memberships)))

    if occurrence:
        solver.add(z3.Or([z3.And(edge_vars[e],match)
                          for members in projections[target].values() for e,match in members]))

    for name, props in schema.declarations.items():
        props = required(schema, None if occurrence else target, name)
        r = {ij: z3.Or([z3.And(edge_vars[edge], match)
                        for edge, match in projections[name][ij]]) for ij in positions}
        if "REF" in props:
            solver.add(*(z3.Implies(r[i, j], z3.And(r[i, i], r[j, j])) for i, j in positions))
        if "IRF" in props:
            solver.add(*(z3.Not(r[i, i]) for i in range(size)))
        if "SYM" in props:
            solver.add(*(r[i, j] == r[j, i] for i, j in positions))
        if "ANS" in props or "ASM" in props:
            solver.add(*(z3.Not(z3.And(r[i, j], r[j, i]))
                         for i, j in positions if i != j or "ASM" in props))
        if "ACC" in props:
            reach = r
            for k in range(size):
                reach = {(i, j): z3.Or(reach[i, j], z3.And(reach[i, k], reach[k, j]))
                         for i, j in positions}
            solver.add(*(z3.Not(reach[i, i]) for i in range(size)))
        if "TRA" in props or "NTR" in props:
            open_walk = z3.Or([z3.And(r[i, j], r[j, k], z3.Not(r[i, k])) for i, j, k in steps])
            if "TRA" in props:
                solver.add(z3.Not(open_walk))
            if "NTR" in props:
                solver.add(open_walk)
        if "ANT" in props:
            solver.add(*(z3.Not(z3.And(r[i, j], r[j, k], r[i, k])) for i, j, k in steps))

    verdict = solver.check()
    if verdict == z3.unsat:
        return None
    if verdict != z3.sat:
        raise ValueError(f"SMT solver did not decide {target}: {verdict}")
    model = solver.model()
    return Witness(tuple(schema.nodes[model.eval(label).as_long()] for label in labels),
                   tuple(edge for edge, var in edge_vars.items() if z3.is_true(model.eval(var))))


def brute_force(schema, target, occurrence=False):
    """Independent small oracle, enumerate all allowed physical graphs."""
    triples = set().union(*schema.types.values())
    labels = sorted({rel for _, rel, _ in triples})
    for size in ((1, 2) if occurrence else (1, 2, 3)):
        for nodes in product(schema.nodes, repeat=size):
            edges = [(i, j, label) for i, j in product(range(size), repeat=2) for label in labels
                     if (nodes[i], label, nodes[j]) in triples]
            for bits in product((False, True), repeat=len(edges)):
                witness = Witness(nodes, tuple(edge for edge, keep in zip(edges, bits) if keep))
                if validate_witness(schema, target, witness, occurrence):
                    return witness
    return None
