# Binary relation constraints in PG-Schema

This repository contains the experiments for *On Binary Relation Constraints in PG-Schema*. The programs project each edge type onto ordered pairs of nodes and check nine properties of the resulting relation. Parallel edges with the same endpoints contribute one pair.

Two questions can be studied separately. Which combinations of properties can a finite relation satisfy? Which properties hold in the twelve graph exports? The first question requires no downloads beyond the software dependencies. The second uses the [datasets and schemas on Figshare](https://doi.org/10.6084/m9.figshare.35525296).

## Set up the environment

Run the commands from the repository root on Linux with Bash and Python 3.12. Keep Python assertions enabled. The measurement scripts use Linux resource counters.

```bash
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python -m pytest -q
```

## Check the classification without graph exports

```bash
python brc_classes.py
python -m experiments.crosscheck_brc python
python -m experiments.crosscheck_brc sql
```

The first command prints LaTeX tables. Each of the next two checks all nine properties on 66,067 relations with zero to four nodes. Look for an empty `differences` list in each report.

For an independent enumeration through five nodes, use a C++17 compiler.

```bash
mkdir -p results
g++ -O3 -std=c++17 experiments/enumerate_brc_profiles.cpp -o results/enumerate
results/enumerate > results/bitset.json
python -m experiments.crosscheck_brc bitset --bitset-report results/bitset.json
```

The enumeration yields 23 truth profiles. The 512 declarations fall into 38 equivalence classes. Of the 262,144 ordered pairs of declarations, 336 require four nodes for a smallest counterexample.

## Reproduce the corpus results

```bash
python prepare.py
./run.sh profiles
cat results/baseline.json
```

The first command downloads the Figshare archive (about 405 MiB) and verifies all 36 files against the SHA-256 digests in [inputs.json](inputs.json). If you already have the archive, use `python prepare.py /path/to/datasets_and_schemas.zip` instead. The extracted files occupy about 4.3 GiB in `experiments/schemas/`. The installer checks existing files and stops on a mismatch. Git ignores this directory and the generated reports.

The profile run reads 25,530,212 edges across 12 graphs. It checks the following results against reference values.

| Quantity | Expected value |
| --- | ---: |
| Nonempty edge types | 198 |
| Types with declarations | 138 |
| Declared conditions | 218 |
| Conditions satisfied | 213 |
| Conditions guaranteed by disjoint endpoint labels | 54 |
| Graphs satisfying all declarations and structural checks | 9 |

The 213 passing checks describe these exports. Some declarations were chosen after inspecting the data. A passing check can also follow from typing alone.

- `results/profiles/` holds one report per graph. The baseline compares the deterministic fields listed in `fingerprint` in [improvement_analysis.py](experiments/improvement_analysis.py) with [reference.json](experiments/reference.json). That file also records the documented basis for declarations. Missing information remains null in the provenance report.
- `results/endpoint-guarantees.json` compares the original declarations with equivalent plans. Combining global minimization with endpoint checks leaves 133 conditions.
- `results/observed-implications.json` compares implications observed in the exports with those valid on all finite relations.
- `results/cooccurrence.json` gives the counts, support, Jaccard index and pointwise mutual information for every pair of properties in each graph.
- `results/checks/` includes the WordNet normalization analysis. The profile plots appear in `results/figures/`.

## Run individual experiments

After `./run.sh profiles`, choose the groups of interest. Each group writes to `results/` by default. To keep a separate run, pass the same second argument to every command, starting with `./run.sh profiles results/run2`. Some timing scripts reuse completed reports. Use a fresh directory for independent measurements.

| Command | What it measures or checks |
| --- | --- |
| `./run.sh mutations` | Detection and localization of seeded defects, including cycles and missing shortcuts |
| `./run.sh exchange` | RDF round trips, filtering and changes to identifiers |
| `./run.sh sat` | Finite satisfiability, required type occurrences and overlap controls |
| `./run.sh validation` | Projection, indexing, validation, scaling, multiplicity and multiple type matches |
| `./run.sh timing` | Decision and diagnostic costs on prepared relations and separate end-to-end runs |
| `./run.sh updates` | Reversible edits, persistent update streams, latency percentiles and peak memory |
| `./run.sh summary` | Aggregates profile results and available timing reports in `summary.json` |

Run timing groups sequentially on an otherwise idle machine. The timing group uses 30 repetitions on prepared relations and five measured rounds per pipeline variant in two blocks. Compare paired rounds within a block. The exchange group writes temporary RDF and SQLite files. Set `TMPDIR` to a directory with ample free disk space before running it.

## Optional comparisons

### SHACL and Cypher

```bash
python -m experiments.crosscheck_brc shacl --workers 4
python -m experiments.crosscheck_brc neo4j-input --neo4j-dir results/import
```

The SHACL run uses pySHACL for six checks and Oxigraph for the other three. The second command generates the finite cases for Neo4j. Use a **disposable local Neo4j instance** with unauthenticated Bolt restricted to localhost. With the server stopped, import the generated files into a new database, then start the server before running the Cypher check.

```bash
neo4j-admin database import full --nodes="$PWD/results/import/nodes.csv" \
  --relationships="$PWD/results/import/edges.csv" neo4j
# Start the test server on port 17687 before the next command.
python -m experiments.crosscheck_brc cypher --uri bolt://127.0.0.1:17687
```

The finite Cypher check searches for cycles up to length four. To test the unbounded query, run the first command below on an empty test database. Use a separate fresh database for the second command, which compares Python, DuckDB and Neo4j on decisions and violation counts. It creates an index and may delete previously imported `Improvement` nodes and their incident relationships when resuming a run. The measurements used Neo4j Community 5.26.28 with a 2 GiB heap and a 1 GiB page cache.

```bash
python -m experiments.review_checks results --neo4j bolt://127.0.0.1:17687
python -m experiments.improvement_performance backends results --neo4j bolt://127.0.0.1:17687
```

### Lean

With Lean and Lake installed, the following commands compare the Python decisions and minimum declarations with the [formalization](https://github.com/domel/brc-lean) used in the paper.

```bash
mkdir -p results
git clone https://github.com/domel/brc-lean.git brc-lean
git -C brc-lean checkout 96aee711a81ef75c071b383382537ea994828f0e
(cd brc-lean && lake build)
(cd brc-lean && lake env lean --run ../experiments/ExportBRC.lean) > results/lean-results.jsonl
python -m experiments.improvement_analysis results lean_check
```

### WordNet source comparison

The historical comparison needs three additional files. Obtain the [Princeton dictionary](https://wordnetcode.princeton.edu/wn3.1.dict.tar.gz), the [2014 RDF export](https://web.archive.org/web/20160428222618id_/http://gaia.infor.uva.es/hdt/wordnet31.hdt.gz) and the [later RDF snapshot](https://web.archive.org/web/20220119222225id_/http://wordnet-rdf.princeton.edu/static/wordnet.nt.gz). Convert the first RDF export from HDT to N-Triples. Supply the paths to the local copies.

```bash
python -m experiments.reproduce_wordnet --dictionary /path/to/wn3.1.dict.tar.gz \
  --rdf-2014 /path/to/wordnet31.nt --rdf-2022 /path/to/wordnet.nt.gz
```

## License

The [MIT License](LICENSE) covers the software in this repository. The datasets, schemas and external resources retain their respective licenses.
