#!/usr/bin/env python3
"""
Match two bots with the OFFICIAL referee (core/referee.py), many games in parallel.

Each Chess960 position is played twice, once with each colour. Reports the score of
bot A, an Elo estimate with a 95% interval, the likelihood that A is stronger (LOS),
how games ended, and per-move thinking times as measured by the referee (which also
counts process overhead, exactly like the arena).

  python tools/match.py --a my_bot --b level2 --games 40
  python tools/match.py --a my_bot --b versions/v1.py --games 300 --jobs 12
  python tools/match.py --a my_bot --b level1 --games 20 --jobs 1 --load 16   # timing under CPU load

--load N starts N busy-looping processes for the duration of the match, to imitate a
slower / busier arena machine.
"""

import argparse
import json
import math
import multiprocessing as mp
import random
import subprocess
import sys
import time
from collections import Counter
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path

KIT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(KIT))

NAMED = {
    "random": KIT / "examples" / "random_bot.py",
    "greedy": KIT / "examples" / "greedy_bot.py",
    "level1": KIT / "house_bots" / "level1.py",
    "level2": KIT / "house_bots" / "level2.py",
    "my_bot": KIT / "my_bot" / "bot.py",
}


def resolve(spec):
    return str(NAMED.get(spec, Path(spec).resolve()))


def play_one(task):
    from core.bot_runner import BotProcess
    from core.referee import play_game
    a_path, b_path, pid, a_white, time_limit, variant = task
    a = BotProcess(a_path, name="A", stderr=subprocess.DEVNULL)
    b = BotProcess(b_path, name="B", stderr=subprocess.DEVNULL)
    white, black = (a, b) if a_white else (b, a)
    r = play_game(white, black, pid, time_limit, variant=variant)
    return {"pid": pid, "a_white": a_white, "result": r.result, "reason": r.reason, "plies": r.plies,
            "score": r.score_for(a_white), "times_a": r.think_times.get("A", []),
            "times_b": r.think_times.get("B", []), "error": r.error, "pgn": r.pgn}


def burn():
    while True:
        pass


def elo(score):
    score = min(max(score, 1e-3), 1 - 1e-3)
    return -400 * math.log10(1 / score - 1)


def summarize(results, time_limit):
    n = len(results)
    w = sum(r["score"] == 1.0 for r in results)
    d = sum(r["score"] == 0.5 for r in results)
    l = n - w - d
    s = (w + 0.5 * d) / n
    var = (w * (1 - s) ** 2 + d * (0.5 - s) ** 2 + l * s ** 2) / n
    se = math.sqrt(var / n) if n > 1 else 0.0
    los = 0.5 * (1 + math.erf((w - l) / math.sqrt(2 * (w + l)))) if w + l else 0.5
    print(f"\nA: +{w} ={d} -{l}  of {n}   score {100 * s:.1f}%   "
          f"Elo {elo(s):+.0f}  [{elo(s - 1.96 * se):+.0f}, {elo(s + 1.96 * se):+.0f}]   LOS {100 * los:.1f}%")
    reasons = Counter(f"{r['reason']} ({'A won' if r['score'] == 1 else 'A lost' if r['score'] == 0 else 'draw'})"
                      for r in results)
    print("Endings:", ", ".join(f"{k}: {v}" for k, v in reasons.most_common()))
    print(f"Average length: {sum(r['plies'] for r in results) / n:.0f} plies")
    for who in ("a", "b"):
        t = sorted(x for r in results for x in r[f"times_{who}"])
        if t:
            p99 = t[min(len(t) - 1, int(0.99 * len(t)))]
            over = sum(x > 0.6 * time_limit for x in t)
            print(f"Think time {who.upper()}: {len(t)} moves, mean {sum(t) / len(t):.3f}s, p99 {p99:.3f}s, "
                  f"max {t[-1]:.3f}s ({100 * t[-1] / time_limit:.0f}% of limit), >60% of limit: {over}")
    bad = [r for r in results if any(k in r["reason"] for k in ("timeout", "illegal", "crash", "invalid", "failed"))]
    for r in bad:
        print(f"!! position {r['pid']} A {'white' if r['a_white'] else 'black'}: {r['reason']}: "
              f"{(r['error'] or '').strip()[-300:]}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--a", default="my_bot")
    ap.add_argument("--b", default="level2")
    ap.add_argument("--games", type=int, default=40)
    ap.add_argument("--time", type=float, default=0.25)
    ap.add_argument("--jobs", type=int, default=12)
    ap.add_argument("--seed", type=int, default=None)
    ap.add_argument("--variant", default="standard")
    ap.add_argument("--load", type=int, default=0, help="busy-loop processes to run alongside")
    ap.add_argument("--save", default=None, help="name for results/<name>.jsonl and .pgn")
    args = ap.parse_args()

    from core.positions import pick_positions
    seed = args.seed if args.seed is not None else random.randrange(10 ** 9)
    positions = pick_positions((args.games + 1) // 2, seed)
    a_path, b_path = resolve(args.a), resolve(args.b)
    tasks = [(a_path, b_path, positions[g // 2], g % 2 == 0, args.time, args.variant) for g in range(args.games)]
    print(f"A = {a_path}\nB = {b_path}\n{args.games} games at {args.time}s/move, seed {seed}, "
          f"{args.jobs} parallel, load {args.load}")

    burners = [mp.Process(target=burn, daemon=True) for _ in range(args.load)]
    for p in burners:
        p.start()
    results = []
    t0 = time.time()
    try:
        with ProcessPoolExecutor(max_workers=args.jobs) as pool:
            futures = [pool.submit(play_one, t) for t in tasks]
            for i, f in enumerate(as_completed(futures), 1):
                r = f.result()
                results.append(r)
                mark = {1.0: "W", 0.5: "D", 0.0: "L"}[r["score"]]
                ta = max(r["times_a"]) if r["times_a"] else 0
                print(f"[{i:>4}/{len(tasks)}] pos {r['pid']:>3} A={'W' if r['a_white'] else 'B'} {mark} "
                      f"{r['reason']}, {r['plies']} plies, A max {ta:.3f}s", flush=True)
    finally:
        for p in burners:
            p.terminate()
    print(f"({time.time() - t0:.0f}s)")
    summarize(results, args.time)

    if args.save:
        out = KIT / "results"
        out.mkdir(exist_ok=True)
        with open(out / f"{args.save}.jsonl", "w", encoding="utf-8") as fh:
            for r in results:
                fh.write(json.dumps({k: v for k, v in r.items() if k != "pgn"}) + "\n")
        (out / f"{args.save}.pgn").write_text("\n\n".join(r["pgn"] for r in results) + "\n", encoding="utf-8")
        print(f"Saved results/{args.save}.jsonl and .pgn")


if __name__ == "__main__":
    main()
