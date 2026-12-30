#!/usr/bin/env bash
set -euo pipefail

out=${2:-results}
mkdir -p "$out/figures"
module() { python -m "experiments.$1" "${@:2}"; }

case "${1:-}" in
  profiles)
    ./profiles.sh "$out"
    module reproduce_comparisons "$out/profiles" > "$out/comparison.json"
    module measure_cooccurrence "$out/profiles" "$out/cooccurrence.json"
    module plot_evaluation "$out/profiles" --output-dir "$out/figures"
    module review_checks "$out"
    ;;
  mutations)
    module benchmark_mutations | gzip -n > "$out/mutations.json.gz"
    module reproduce_mutations > "$out/edits.json"
    module improvement_controls "$out" extended_mutations
    ;;
  exchange)
    mkdir -p "$out/roundtrip"
    for f in "$out"/profiles/*.json; do
      ds=$(basename "$f" .json)
      module benchmark_roundtrip "$ds" > "$out/roundtrip/$ds.json"
    done
    module improvement_controls "$out" exchange
    ;;
  sat)
    mkdir -p "$out/satisfiability"
    module benchmark_satisfiability > "$out/satisfiability/satisfiability.json"
    module benchmark_satisfiability --transition-only --seed 43 > "$out/satisfiability/transition.json"
    module improvement_controls "$out" occurrence_controls
    module improvement_controls "$out" occurrences
    ;;
  validation)
    mkdir -p "$out/validation"
    for f in "$out"/profiles/*.json; do
      ds=$(basename "$f" .json)
      module benchmark_validation "$ds" > "$out/validation/$ds.json"
    done
    module plot_validation_runtime "$out/validation" "$out/figures/runtime.pdf" --counts
    module improvement_performance scaling "$out"
    module plot_improvement_scaling "$out/scaling/series.json" "$out/figures/scaling.pdf"
    module improvement_updates "$out" multiplicity
    module improvement_updates "$out" overlap
    ;;
  timing)
    module improvement_timing prepared "$out" 30
    module improvement_timing pipeline "$out" 5 A GS
    module improvement_timing pipeline "$out" 5 B C G GT
    ;;
  updates)
    mkdir -p "$out/incremental"
    module benchmark_incremental --timing-protocol > "$out/incremental/incremental.json"
    module improvement_analysis "$out" tails
    module improvement_updates "$out" streams --seeds 42 43 44
    for ds in pole wordnet owl2bench; do
      for method in inc full; do
        module improvement_updates "$out" memory --dataset "$ds" --method "$method"
      done
    done
    ;;
  summary) module summarize_improvement "$out" ;;
  *) echo "Usage: $0 {profiles|mutations|exchange|sat|validation|timing|updates|summary} [output-directory]" >&2; exit 2 ;;
esac
