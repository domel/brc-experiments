import csv
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from .pgs import Parser
from .profile_brc import run
from .relations import profile


SCHEMA = """
CREATE NODE TYPE (PersonType : Person { value INT });
CREATE NODE TYPE (GroupType : Group);
CREATE EDGE TYPE
  (: @PersonType)-[Friendship : KNOWS | MEETS]->(: @PersonType);
CREATE EDGE TYPE
  (: @PersonType)-[OnlyKnows : KNOWS]->(: @PersonType);
CREATE EDGE TYPE
  (: @GroupType)-[Empty : BELONGS]->(: @GroupType);
CREATE GRAPH TYPE Test STRICT {PersonType, GroupType, Friendship, OnlyKnows, Empty};
"""


class ProfileTests(unittest.TestCase):
    def test_endpoint_label_and_type_reference(self):
        graph = Parser("""CREATE GRAPH TYPE G LOOSE {
            (:A)-[E : p / IRF]->(:@A), (A : B)
        };""").parse({})
        left, _, right = graph.edges["E"]
        self.assertEqual(left[0].labels, {"A"})
        self.assertEqual(right[0].labels, {"B"})


    def test_walks_include_repeated_vertices_and_respect_budget(self):
        relation = {(0, 0), (1, 2), (2, 3)}
        bounded = profile(relation, walk_limit=0)
        self.assertEqual(bounded["walks"], 2)
        self.assertIsNone(bounded["brc"]["TRA"])
        self.assertIsNone(bounded["brc"]["NTR"])
        self.assertIsNone(bounded["brc"]["ANT"])
        result = profile(relation, count_all_walks=True)
        self.assertEqual(result["open_walks"], 1)
        self.assertEqual(result["closed_walks"], 1)
        self.assertEqual(result["witnesses"]["ACC_cycle"], [0, 0])
        self.assertEqual(result["witnesses"]["TRA_open_walk"], (1, 2, 3))
        self.assertFalse(result["brc"]["REF"])
        self.assertFalse(result["brc"]["TRA"])
        self.assertTrue(result["brc"]["NTR"])

    def test_open_reference_and_union_keep_record_requirements(self):
        schema = Parser("""
          CREATE NODE TYPE (A : A {prop STRING});
          CREATE GRAPH TYPE G LOOSE {
            A,
            (B : @A & B OPEN {OPTIONAL extra INT, OPEN})
          };
        """).parse({})
        shape, = schema.nodes["B"]
        self.assertTrue(shape.matches({"A", "B", "Extra"}, {"prop": "STRING", "other": "DATE"}))
        self.assertFalse(shape.matches({"A", "B"}, {"extra": "INT"}))
        self.assertFalse(shape.matches({"A", "B"}, {"prop": "STRING", "extra": "STRING"}))

    def test_projection_overlap_duplicates_empty_and_controlled_deletion(self):
        with TemporaryDirectory() as directory:
            schema = Path(directory) / "test.pgs"
            graph = Path(directory) / "test.csv"
            schema.write_text(SCHEMA)
            with graph.open("w", newline="") as stream:
                csv.writer(stream).writerows([
                    ["_id:id", "_labels:label", "value:int", "_start:id", "_end:id", "_type:label"],
                    ["a", ":Person", "1", "", "", ""],
                    ["b", ":Person", "2", "", "", ""],
                    ["isolated", ":Group", "", "", "", ""],
                    ["", "", "", "a", "b", "KNOWS"],
                    ["", "", "", "a", "b", "KNOWS"],
                    ["", "", "", "b", "a", "MEETS"],
                ])
            def assess(drops=()):
                return run(schema, graph, {}, {}, None, True, {"Friendship": {"SYM"}}, drops)

            original = assess()
            self.assertTrue(original["extended_conformance"])
            self.assertEqual(original["coverage"]["multi_match_edges"], 2)
            self.assertEqual(original["edge_types"]["Friendship"]["matched_edges"], 3)
            self.assertEqual(original["edge_types"]["Friendship"]["pairs"], 2)
            self.assertTrue(original["edge_types"]["Empty"]["brc"]["REF"])
            self.assertFalse(original["edge_types"]["Empty"]["brc"]["NTR"])

            copy = assess([("a", "b", "KNOWS")])
            self.assertTrue(copy["base_conformance"])
            self.assertFalse(copy["extended_conformance"])
            self.assertEqual(copy["controlled_edge_deletions"][0]["rows_removed"], 2)
            self.assertEqual(copy["edge_types"]["Friendship"]["witnesses"]["SYM_missing_reverse_of"], ["b", "a"])


if __name__ == "__main__":
    unittest.main()
