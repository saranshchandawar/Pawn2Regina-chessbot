"""Paired comparison of two match logs played on the same positions (same --seed).

Each game (position, colour) appears in both logs, so we compare game by game: the
difference in our score per game has much less noise than two separate totals.

  python tools/paired.py results/RUN1.jsonl results/RUN2.jsonl
"""

import json
import math
import sys


def scores(path):
    out = {}
    for line in open(path):
        r = json.loads(line)
        out[(r["pid"], r["a_white"])] = r["score"]
    return out


def main():
    a, b = scores(sys.argv[1]), scores(sys.argv[2])
    keys = sorted(set(a) & set(b))
    diffs = [b[k] - a[k] for k in keys]
    n = len(diffs)
    mean = sum(diffs) / n
    sd = math.sqrt(sum((d - mean) ** 2 for d in diffs) / (n - 1))
    se = sd / math.sqrt(n)
    sa, sb = sum(a[k] for k in keys) / n, sum(b[k] for k in keys) / n
    print(f"{n} paired games: first {100 * sa:.1f}%, second {100 * sb:.1f}%, "
          f"difference {100 * mean:+.1f} points (95%: {100 * (mean - 1.96 * se):+.1f} to "
          f"{100 * (mean + 1.96 * se):+.1f})")


if __name__ == "__main__":
    main()
