"""Compile the PG-Types syntax used by the experimental schemas."""

from dataclasses import dataclass, replace
from functools import cache
from itertools import product
import re


TOKEN = re.compile(r'\s+|--[^\n]*|"(?:[^"\\]|\\.)*"|->|[A-Za-z_]\w*|[():;{}\[\],&|?/@<>\-]')
BRC = frozenset("REF SYM TRA IRF ANS ASM ACC NTR ANT".split())
ALIASES = {"INTEGER": "INT", "LONG": "INT", "DOUBLE": "FLOAT",
           "BOOL": "BOOLEAN"}
SCALARS = {"STRING", "INT", "FLOAT", "BOOLEAN", "DATE", "DATETIME", "POINT", "ANY"}


def property_type(value):
    value = value.upper()
    if value.endswith("[]"):
        value = f"LIST<{value[:-2]}>"
    if value.startswith("LIST<") and value.endswith(">"):
        return f"LIST<{property_type(value[5:-1])}>"
    value = ALIASES.get(value, value)
    if value not in SCALARS:
        raise ValueError(f"unsupported property type {value}")
    return value


@dataclass(frozen=True)
class Shape:
    labels: frozenset = frozenset()
    properties: frozenset = frozenset()
    open_labels: bool = False
    open_properties: bool = False

    def merge(self, other):
        return Shape(self.labels | other.labels, self.properties | other.properties,
                     self.open_labels or other.open_labels,
                     self.open_properties or other.open_properties)

    def matches(self, labels, record):
        if not (self.labels <= labels if self.open_labels else self.labels == labels):
            return False
        # The corpus uses compatible declarations when composing property types.
        allowed = {name for name, _, _ in self.properties}
        if not self.open_properties and record.keys() - allowed:
            return False
        for name, expected, required in self.properties:
            actual = record.get(name)
            if actual is None:
                if required:
                    return False
            elif expected != "ANY" and actual != expected:
                return False
        return True


@dataclass
class Schema:
    name: str
    mode: str
    nodes: dict
    edges: dict
    declarations: dict


class Parser:
    def __init__(self, source):
        self.tokens = []
        position = 0
        while position < len(source):
            match = TOKEN.match(source, position)
            if not match:
                line = source.count("\n", 0, position) + 1
                raise ValueError(f"unsupported PG-Types syntax on line {line}: {source[position:position+30]!r}")
            value = match[0]
            if not value.isspace() and not value.startswith("--"):
                self.tokens.append(value)
            position = match.end()
        self.tokens.append("<EOF>")
        self.index = 0

    def peek(self):
        return self.tokens[self.index]

    def take(self, expected):
        if self.peek().upper() == expected:
            self.index += 1
            return True
        return False

    def require(self, expected):
        if not self.take(expected):
            raise ValueError(f"expected {expected}, got {self.peek()!r}")

    def name(self):
        value = self.peek()
        if value.startswith('"'):
            # Quoted identifiers in these input files use ordinary double quotes.
            if "\\" in value:
                raise ValueError(f"unsupported escaped identifier {value!r}")
            value = value[1:-1]
        elif not re.fullmatch(r"[A-Za-z_]\w*", value):
            raise ValueError(f"expected an identifier, got {value!r}")
        self.index += 1
        return value

    def expression(self):
        branches = [self.conjunction()]
        while self.take("|"):
            branches.append(self.conjunction())
        return branches[0] if len(branches) == 1 else ("or", *branches)

    def conjunction(self):
        members = [self.atom()]
        while self.take("&"):
            members.append(self.atom())
        return members[0] if len(members) == 1 else ("and", *members)

    def atom(self):
        if self.take("("):
            value = self.expression()
            self.require(")")
        else:
            value = ("ref" if self.take("@") else "label", self.name())
        return ("optional", value) if self.take("?") else value

    def value_type(self):
        name = self.name()
        if name.upper() == "LIST":
            self.require("<")
            name = f"LIST<{self.value_type()}>"
            self.require(">")
        return property_type(name)

    def item(self, opening, closing):
        self.require(opening)
        name = None
        if self.peek().upper() not in {":", "OPEN", "{", closing}:
            name = self.name()
        labels = self.expression() if self.take(":") else ("empty",)
        open_labels = self.take("OPEN")
        declarations = set()
        if closing == "]" and self.take("/"):
            while self.peek() not in {"{", "]", "<EOF>"}:
                keyword = self.name().upper()
                if keyword not in BRC:
                    raise ValueError(f"unknown BRC {keyword}")
                if keyword in declarations:
                    raise ValueError(f"duplicate BRC {keyword}")
                declarations.add(keyword)
            if not declarations:
                raise ValueError("expected a BRC after '/'")
        properties = set()
        open_properties = False
        if self.take("{"):
            while not self.take("}"):
                if self.take("OPEN"):
                    open_properties = True
                else:
                    required = not self.take("OPTIONAL")
                    properties.add((self.name(), self.value_type(), required))
                if not self.take(","):
                    self.require("}")
                    break
        self.require(closing)
        return name, (labels, open_labels, frozenset(properties), open_properties), frozenset(declarations)

    def element(self):
        name, source, _ = self.item("(", ")")
        if not self.take("-"):
            if name is None:
                raise ValueError("node type declaration requires a name")
            return name, source, False
        edge_name, body, declarations = self.item("[", "]")
        self.require("->")
        target_name, target, _ = self.item("(", ")")
        if edge_name is None or name is not None or target_name is not None:
            raise ValueError("expected a named edge and anonymous endpoints")
        return edge_name, (source, body, target, declarations), True

    def parse(self, aliases):
        nodes, edges = {}, {}
        graph = None

        def add(name, spec, is_edge):
            if name in nodes or name in edges:
                raise ValueError(f"duplicate type declaration {name}")
            (edges if is_edge else nodes)[name] = spec

        while self.peek() != "<EOF>":
            self.require("CREATE")
            if self.take("GRAPH"):
                self.require("TYPE")
                if graph:
                    raise ValueError("expected one graph type per file")
                name, mode = self.name(), self.name().upper()
                if mode not in {"STRICT", "LOOSE"}:
                    raise ValueError(f"invalid graph mode {mode}")
                self.require("{")
                members = []
                while not self.take("}"):
                    if self.peek() == "(":
                        element_name, spec, is_edge = self.element()
                        add(element_name, spec, is_edge)
                    else:
                        element_name = self.name()
                    members.append(element_name)
                    if not self.take(","):
                        self.require("}")
                        break
                graph = name, mode, members
            else:
                is_edge = self.take("EDGE")
                if not is_edge:
                    self.require("NODE")
                self.require("TYPE")
                element_name, spec, parsed_as_edge = self.element()
                if is_edge != parsed_as_edge:
                    raise ValueError(f"wrong declaration kind for {element_name}")
                add(element_name, spec, is_edge)
            self.take(";")
        if graph is None:
            raise ValueError("missing graph type declaration")
        name, mode, members = graph
        unknown = set(members) - nodes.keys() - edges.keys()
        if set(aliases) - unknown:
            raise ValueError("member aliases must refer to unresolved graph members")
        resolved = {member: aliases.get(member, member) for member in members}
        missing = set(resolved.values()) - nodes.keys() - edges.keys()
        if missing:
            raise ValueError(f"undefined graph members: {', '.join(sorted(missing))}")
        if len(set(resolved.values())) != len(members):
            raise ValueError("duplicate graph members after resolution")

        @cache
        def compile_node(node, stack=()):
            if node not in nodes or node in stack:
                raise ValueError(f"invalid node reference {' -> '.join((*stack, node))}")
            return compile_item(nodes[node], (*stack, node))

        def compile_expression(expression, stack):
            kind, *arguments = expression
            if kind == "label":
                return [Shape(frozenset(arguments))]
            if kind == "ref":
                return compile_node(arguments[0], stack)
            if kind == "empty":
                return [Shape()]
            variants = [compile_expression(arg, stack) for arg in arguments]
            if kind == "optional":
                return [Shape(), *variants[0]]
            if kind == "or":
                return [shape for group in variants for shape in group]
            merged = [Shape()]
            for group in variants:
                merged = [a.merge(b) for a, b in product(merged, group)]
            return merged

        def compile_item(item, stack):
            labels, open_labels, props, open_props = item
            compiled = []
            for shape in compile_expression(labels, stack):
                result = replace(shape.merge(Shape(properties=props, open_properties=open_props)),
                                 open_labels=shape.open_labels or open_labels)
                types = {}
                for key, value_type, _ in result.properties:
                    if key in types and types[key] != value_type:
                        raise ValueError(f"unsupported conflicting types for property {key}")
                    types[key] = value_type
                compiled.append(result)
            return tuple(dict.fromkeys(compiled))

        names = resolved.values()
        compiled_edges, declarations = {}, {}
        for edge in (n for n in names if n in edges):
            source, body, target, required = edges[edge]
            compiled_edges[edge] = (compile_item(source, ()), compile_item(body, ()),
                                    compile_item(target, ()))
            if required:
                declarations[edge] = required
        return Schema(name, mode, {n: compile_node(n) for n in names if n in nodes},
                      compiled_edges, declarations)



def load_schema(path, aliases=None):
    return Parser(path.read_text(encoding="utf-8-sig")).parse(aliases or {})
