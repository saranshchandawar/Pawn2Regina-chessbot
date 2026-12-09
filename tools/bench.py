#!/usr/bin/env python3
"""
Speed and depth benchmark, run in-process on a fixed set of positions.

  python tools/bench.py                    # timed: nodes/s and depth at 0.25 s/move
  python tools/bench.py --time 1.0
  python tools/bench.py --depth 4          # fixed depth: total node count is a
                                           # "signature" - a pure speed-up must not change it
  python tools/bench.py versions/v1.py

The positions are Chess960 starts followed by 8-40 seeded random plies, so the set
is identical on every run.
"""

import argparse
import gc
import importlib.util
import random
import sys
import time
from pathlib import Path

KIT = Path(__file__).resolve().parent.parent
import chess  # noqa: E402


def positions(n=30, seed=2026):
    rng = random.Random(seed)
    out = []
    while len(out) < n:
        b = chess.Board.from_chess960_pos(rng.randrange(960))
        for _ in range(rng.randrange(8, 40)):
            moves = list(b.legal_moves)
            if not moves:
                break
            b.push(rng.choice(moves))
        if not b.is_game_over() and b.legal_moves.count() > 1:
            out.append(b)
    return out


def load(path):
    spec = importlib.util.spec_from_file_location(f"bench_bot_{random.randrange(10**9)}", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("bot", nargs="?", default=str(KIT / "my_bot" / "bot.py"))
    ap.add_argument("--time", type=float, default=0.25)
    ap.add_argument("--depth", type=int, default=0)
    ap.add_argument("--n", type=int, default=30)
    ap.add_argument("--profile", action="store_true", help="cProfile the whole run")
    args = ap.parse_args()
    mod = load(args.bot)
    gc.disable()                                  # like get_move does during search
    pos = positions(args.n)

    def run():
        nodes = total_t = 0
        depths = []
        for b in pos:
            mod._SEARCHER = mod.Searcher()           # fresh state: comparable runs
            t0 = time.perf_counter()
            if args.depth:
                mod._SEARCHER.think(b.copy(), 1e9, max_depth=args.depth)
            else:
                mod.get_move(b.copy(), args.time)
            total_t += time.perf_counter() - t0
            info = mod._SEARCHER.info
            nodes += info.get("nodes", 0)
            depths.append(info.get("depth", 0))
        return nodes, total_t, depths

    if args.profile:
        import cProfile
        import pstats
        prof = cProfile.Profile()
        prof.enable()
        nodes, total_t, depths = run()
        prof.disable()
        pstats.Stats(prof).sort_stats("tottime").print_stats(25)
    else:
        nodes, total_t, depths = run()
    mode = f"depth {args.depth}" if args.depth else f"{args.time}s/move"
    print(f"{Path(args.bot).name}: {len(pos)} positions, {mode}: nodes {nodes}, time {total_t:.2f}s, "
          f"nps {nodes / total_t:.0f}, depth avg {sum(depths) / len(depths):.2f} "
          f"min {min(depths)} max {max(depths)}")


if __name__ == "__main__":
    main()
