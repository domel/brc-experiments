"""Compare the WordNet 3.1 dictionary, the archived RDF releases, and the paper's CSV."""

import argparse
import csv
import gzip
import json
import re
import tarfile
from pathlib import Path

from .relations import profile


WN = "http://wordnet-rdf.princeton.edu/"
PREDICATES = ("similar", "verb_group", "hyponym")
SYNSET_2014 = re.compile(re.escape(WN) + r"wn31/[1-5](\d{8})-([nvasrNVASR])")
SYNSET_2022 = re.compile(re.escape(WN) + r"id/(\d{8})-([avs])")
# The snapshots serialize these properties as N-Triples with IRI terms.
RDF_PAIR = re.compile(
    rb"^\s*<([^>]+)>\s+<http://wordnet-rdf\.princeton\.edu/ontology#"
    rb"(similar|verb_group|hyponym)>\s+<([^>]+)>\s*\."
)


def dictionary_id(offset, pos):
    """The satellite and head adjectives share the byte offsets of data.adj."""
    return (offset, "a" if pos.lower() == "s" else pos.lower())


def dictionary_pairs(path):
    pointers = {
        "adj": {"&": "similar"},
        "verb": {"$": "verb_group", "~": "hyponym"},
        "noun": {"~": "hyponym"},
    }
    relations = {p: set() for p in PREDICATES}
    with tarfile.open(path, "r:gz") as archive:
        for extension, selected in pointers.items():
            with archive.extractfile(f"dict/data.{extension}") as source:
                for line in source:
                    if not line[:1].isdigit():
                        continue
                    fields = line.partition(b"|")[0].decode("ascii").split()
                    start = dictionary_id(fields[0], fields[2])
                    # Each word occupies two fields after the hexadecimal word count.
                    pointer_count_at = 4 + 2 * int(fields[3], 16)
                    pointer_count = int(fields[pointer_count_at])
                    for i in range(pointer_count):
                        index = pointer_count_at + 1 + 4 * i
                        symbol, offset, pos, words = fields[index:index + 4]
                        if words == "0000" and symbol in selected:
                            relations[selected[symbol]].add((start, dictionary_id(offset, pos)))
    return relations


def rdf_pairs(path, predicates):
    relations = {p: set() for p in predicates}
    opener = gzip.open if path.suffix == ".gz" else open
    with opener(path, "rb") as source:
        for line in source:
            if b"/ontology#" not in line:
                continue
            match = RDF_PAIR.match(line)
            if match:
                start, predicate, end = (value.decode("utf-8") for value in match.groups())
                if predicate in relations:
                    relations[predicate].add((start, end))
    missing = [name for name, relation in relations.items() if not relation]
    if missing:
        raise ValueError(f"{path}: no IRI pairs for {', '.join(missing)}")
    return relations


def csv_pairs(path):
    uris = {}
    edges = {p: set() for p in PREDICATES}
    with path.open(encoding="utf-8-sig", newline="") as source:
        for row in csv.DictReader(source):
            node = row["_id"]
            if node:
                if node in uris:
                    raise ValueError(f"duplicate node ID in {path}: {node}")
                uris[node] = row["uri"]
            elif row["_type"] in edges:
                edges[row["_type"]].add((row["_start"], row["_end"]))
    return {p: {(uris[x], uris[y]) for x, y in pairs} for p, pairs in edges.items()}


def normalize_suffix(iri):
    return iri[:-1] + iri[-1].lower() if SYNSET_2014.fullmatch(iri) else iri


def map_synsets(relation, pattern):
    mapped = set()
    other = set()
    for start, end in relation:
        a, b = pattern.fullmatch(start), pattern.fullmatch(end)
        if a and b:
            mapped.add((dictionary_id(*a.groups()), dictionary_id(*b.groups())))
        else:
            other.add((start, end))
    return mapped, other


def reciprocal_counts(pairs):
    return {"pairs": len(pairs), "missing_reverse": sum((y, x) not in pairs for x, y in pairs)}


def walk_counts(pairs):
    result = profile(pairs, count_all_walks=True)
    counts = {k: result[k] for k in ("pairs", "active_nodes", "walks", "open_walks", "closed_walks")}
    counts["zero_indegree"] = len({x for x, _ in pairs} - {y for _, y in pairs})
    return counts


def compare(dictionary, archived, exported, later):
    results = {}
    for predicate in PREDICATES:
        raw, source, csv_relation = archived[predicate], dictionary[predicate], exported[predicate]
        normalized = {(normalize_suffix(x), normalize_suffix(y)) for x, y in raw}
        mapped, other = map_synsets(normalized, SYNSET_2014)
        results[predicate] = {
            "dictionary_synsets": reciprocal_counts(source),
            "rdf_2014_exact": reciprocal_counts(raw),
            "csv": reciprocal_counts(csv_relation),
            "rdf_only_vs_csv": len(raw - csv_relation),
            "csv_only_vs_rdf": len(csv_relation - raw),
            "rdf_2014_normalized": reciprocal_counts(normalized),
            "pairs_collapsed": len(raw) - len(normalized),
            "synset_pairs_only_in_rdf": len(mapped - source),
            "synset_pairs_only_in_dictionary": len(source - mapped),
            "other_endpoint_pairs": sorted(other),
        }
        if predicate == "hyponym":
            results[predicate].update({
                "uppercase_to_lowercase": sum(x[-1].isupper() and y[-1].islower() for x, y in raw),
                "exact_walks": walk_counts(raw),
                "normalized_walks": walk_counts(normalized),
            })

    # Test the specific asymmetry witness cited in the paper's experiment.
    first = WN + "wn31/300522139-a"
    second = WN + "wn31/300522835-s"
    adjective_pair = (dictionary_id("00522139", "a"), dictionary_id("00522835", "s"))
    results["similar"]["example"] = {
        "forward_in_rdf": (first, second) in archived["similar"],
        "literal_reverse_in_rdf": (second, first) in archived["similar"],
        "upper_S_reverse_in_rdf": (second[:-1] + "S", first) in archived["similar"],
        "both_directions_in_dictionary": (
            adjective_pair in dictionary["similar"] and adjective_pair[::-1] in dictionary["similar"]
        ),
    }

    numeric = {(a, b) for a, b in later if SYNSET_2022.fullmatch(a) and SYNSET_2022.fullmatch(b)}
    mapped, _ = map_synsets(numeric, SYNSET_2022)
    expected = dictionary["similar"] | dictionary["verb_group"]
    results["similar_2022"] = {
        "exact_adjective_and_verb_synset_iris": reciprocal_counts(numeric),
        "dictionary_union": len(expected),
        "mapped_synset_pairs": len(mapped),
        "only_in_rdf": len(mapped - expected),
        "only_in_dictionary": len(expected - mapped),
    }
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dictionary", type=Path, required=True, help="Princeton wn3.1.dict.tar.gz")
    parser.add_argument("--rdf-2014", type=Path, required=True, help="2014 HDT converted to .nt or .nt.gz")
    parser.add_argument("--rdf-2022", type=Path, required=True, help="2022 capture in .nt or .nt.gz")
    parser.add_argument("--csv", type=Path, default=Path(__file__).with_name("schemas") / "wordnet-all.csv")
    args = parser.parse_args()
    results = compare(
        dictionary_pairs(args.dictionary),
        rdf_pairs(args.rdf_2014, PREDICATES),
        csv_pairs(args.csv),
        rdf_pairs(args.rdf_2022, ("similar",))["similar"],
    )
    print(json.dumps(results, indent=2))
    if any(results[p]["rdf_only_vs_csv"] or results[p]["csv_only_vs_rdf"] for p in PREDICATES):
        raise SystemExit("The 2014 RDF and CSV differ for the selected predicates.")
    check = results["similar_2022"]
    if check["only_in_rdf"] or check["only_in_dictionary"]:
        raise SystemExit("The 2022 synset pairs differ from the dictionary union.")


if __name__ == "__main__":
    main()
