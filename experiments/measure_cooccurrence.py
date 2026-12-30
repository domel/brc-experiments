"""Report all 36 BRC pairs in every corpus graph, with explicit denominators."""

import argparse
import csv
from itertools import combinations
import json
from math import log2
from pathlib import Path

from .benchmark_validation import DATASETS

ORDER = 'REF IRF SYM ANS ASM ACC TRA NTR ANT'.split()


def counts(profiles, a, b):
    n = len(profiles)
    na,nb = (sum(p[key] for p in profiles) for key in (a,b))
    nab = sum(p[a] and p[b] for p in profiles)
    union = na+nb-nab
    return {'A':a, 'B':b, 'n':n, 'n_A':na, 'n_B':nb, 'n_AB':nab,
            'support':nab/n, 'jaccard':nab/union if union else None,
            'pmi':log2(n*nab/(na*nb)) if na and nb and nab else
                  '-infinity' if na and nb else None}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('reports',type=Path)
    parser.add_argument('output',type=Path)
    args = parser.parse_args()
    result = []
    for dataset in DATASETS:
        report = json.loads((args.reports/f'{dataset}.json').read_text())
        profiles = [r['brc'] for r in report['edge_types'].values() if r['pairs']]
        assert all(type(p[k]) is bool for p in profiles for k in ORDER)
        result.extend({'dataset':dataset, **counts(profiles,a,b)} for a,b in combinations(ORDER,2))
    args.output.write_text(json.dumps(result,indent=2)+'\n')
    with args.output.with_suffix('.csv').open('w',newline='') as f:
        writer = csv.DictWriter(f,fieldnames=list(result[0]))
        writer.writeheader()
        writer.writerows(result)


if __name__ == '__main__':
    main()
