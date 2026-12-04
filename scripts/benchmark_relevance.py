#!/usr/bin/env python3
"""Measure precomputed set/mask intersection only; not end-to-end retrieval."""
from __future__ import annotations

import argparse
import json
import platform
import random
import statistics
import timeit


def measure(features: int, records: int, repeat: int, number: int, rng: random.Random) -> dict:
    rows = [frozenset(rng.sample(range(features), 2)) for _ in range(records)]
    query = frozenset(rng.sample(range(features), 3))
    masks = [sum(1 << bit for bit in row) for row in rows]
    query_mask = sum(1 << bit for bit in query)
    expected = [not query.isdisjoint(row) for row in rows]
    actual = [bool(query_mask & mask) for mask in masks]
    if expected != actual:
        raise AssertionError('Set/mask selection parity failed')

    def sets():
        return sum(not query.isdisjoint(row) for row in rows)

    def bits():
        return sum(bool(query_mask & mask) for mask in masks)

    # Alternate order to limit systematic timing bias.
    timings = {'set': [], 'mask': []}
    for i in range(repeat):
        methods = [('set', sets), ('mask', bits)]
        if i % 2:
            methods.reverse()
        for name, fn in methods:
            timings[name].append(timeit.timeit(fn, number=number) * 1000 / number)
    set_ms = statistics.median(timings['set'])
    mask_ms = statistics.median(timings['mask'])
    return {'features': features, 'records': records, 'matches': sum(expected),
            'parity': True, 'setMedianMs': round(set_ms, 4),
            'maskMedianMs': round(mask_ms, 4),
            'setToMaskRatio': round(set_ms / mask_ms, 4)}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--records', type=int, default=50000)
    parser.add_argument('--repeat', type=int, default=5)
    parser.add_argument('--number', type=int, default=20)
    parser.add_argument('--seed', type=int, default=20261204)
    args = parser.parse_args()
    if min(args.records, args.repeat, args.number) < 1:
        parser.error('records, repeat and number must be positive')
    rng = random.Random(args.seed)
    print(json.dumps({'python': platform.python_version(), 'seed': args.seed,
                      'repeat': args.repeat, 'number': args.number,
                      'scope': 'precomputed synthetic intersection only',
                      'results': [measure(n, args.records, args.repeat, args.number, rng)
                                  for n in (6, 32, 128, 512)]}, indent=2))


if __name__ == '__main__':
    main()
