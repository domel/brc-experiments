#!/usr/bin/env bash
set -euo pipefail
out=${1:-results}
mkdir -p "$out/profiles"
for ds in hetio mb6 fib25 icij cord19 twitch wordnet starwars pole cidoc-crm pygraft owl2bench; do
    echo "$ds"
    python -m experiments.profile_brc "$ds" --schema "experiments/schemas/$ds-brc.pgs" \
        --export-type-hints --count-all-walks > "$out/profiles/$ds.json.tmp"
    mv "$out/profiles/$ds.json.tmp" "$out/profiles/$ds.json"
done
python -m experiments.improvement_analysis "$out" baseline endpoints implications wordnet provenance
