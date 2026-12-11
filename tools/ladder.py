#!/usr/bin/env python3
"""
Round 1 ladder: our bot against stand-ins for house levels 2 to 7, scored like Round 1
(a win is worth 1 to 6 points by level, a draw half; the real round plays 4 games per
level, so the maximum is 84). Development tool: Stockfish is only a sparring partner.

  python tools/ladder.py --name base                         # 40 games per level
  python tools/ladder.py --bot versions/v6.py --name v6 --compare base
  python tools/ladder.py --name base67 --levels 6,7 --per-level 100

Stand-ins (a guess: the organisers only say that level 3 is about even with Stockfish
1500): level 2 = the kit's real house level 2; levels 3-7 = Stockfish limited to
1500 / 1700 / 1900 / 2100 / 2300 Elo. Change them with --map "3:sf1600,7:sf2500".

The same --seed always gives the same Chess960 positions (both colours) per level, so
two runs can be compared game by game with --compare: much less noise than comparing
two totals.

Arena constraints are enforced: before any game, bot.py must be at most 100 KiB and pass
the arena's static code checks (core/checks.py). During play the official referee times
every move, including process overhead, against the allowance (time limit + 50 ms); a
move over it loses the game, exactly as in the arena, and near-misses are reported.

Output in results/<name>/: games.jsonl, games.pgn, summary.txt, summary.json and
viewer.html (open it in a browser). tools/game_viewer.py --analyse adds Stockfish's
verdict on every move to the viewer.
"""

import argparse
import hashlib
import json
import math
import os
import random
import shutil
import subprocess
import sys
import tempfile
import time
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path

KIT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(KIT))

DEFAULT_MAP = {2: "level2", 3: "sf1500", 4: "sf1700", 5: "sf1900", 6: "sf2100", 7: "sf2300"}
DEFAULT_SF = Path("C:/chess_quant/stockfish_dl/stockfish/stockfish-windows-x86-64-universal.exe")
NAMED = {
    "level1": KIT / "house_bots" / "level1.py",
    "level2": KIT / "house_bots" / "level2.py",
    "greedy": KIT / "examples" / "greedy_bot.py",
    "random": KIT / "examples" / "random_bot.py",
    "my_bot": KIT / "my_bot" / "bot.py",
}
FAIL_WORDS = ("timeout", "illegal", "crash", "invalid", "failed")
STALL_SECONDS = 5.0      # a "move" this long means the machine stalled (sleep, hiccup), not a bot


def invalid(r):
    """Games left out of the statistics: the opponent failed, or the machine stalled."""
    return r["b_failed"] or max(r["times_a"] or [0]) > STALL_SECONDS or r.get("max_b", 0) > STALL_SECONDS


def points_weight(level):
    return level - 1                       # level 2 -> 1 point per win ... level 7 -> 6


def opponent_label(opp):
    return f"Stockfish {opp[2:]}" if opp.startswith("sf") else opp


def resolve(spec):
    return str(NAMED.get(spec, Path(spec).resolve()))


# ----------------------------------------------------------------- arena checks
def arena_checks(bot_file):
    """bot.py <= 100 KiB and the arena's static code checks. Returns (size, sha, errors)."""
    from core import checks, config
    data = Path(bot_file).read_bytes()
    errors = []
    if len(data) > config.MAX_SUBMISSION_BYTES:
        errors.append(f"bot.py is {len(data)} bytes, over the {config.MAX_SUBMISSION_BYTES}-byte (100 KiB) limit")
    with tempfile.TemporaryDirectory() as d:
        shutil.copy(bot_file, Path(d) / "bot.py")
        errs, warns = checks.scan(d)
    errors += errs
    for w in warns:
        print(f"  warning: {w}")
    return len(data), hashlib.sha256(data).hexdigest()[:12], errors


# ----------------------------------------------------------------- one game
def play_one(task):
    from core.bot_runner import BotProcess
    from core.referee import play_game
    level, opp, a_path, pid, a_white, time_limit = task
    if opp.startswith("sf"):
        os.environ["SF_ELO"] = opp[2:]              # read by practice/stockfish_elo.py
        b_path = str(KIT / "practice" / "stockfish_elo.py")
    else:
        b_path = resolve(opp)
    a = BotProcess(a_path, name="A", stderr=subprocess.DEVNULL)
    b = BotProcess(b_path, name="B", stderr=subprocess.DEVNULL)
    white, black = (a, b) if a_white else (b, a)
    r = play_game(white, black, pid, time_limit)
    side_a = "White" if a_white else "Black"
    failed = [w for w in FAIL_WORDS if w in r.reason]
    return {"level": level, "opp": opp, "pid": pid, "a_white": a_white, "result": r.result,
            "reason": r.reason, "plies": r.plies, "score": r.score_for(a_white),
            "a_failed": bool(failed) and side_a in r.reason,
            "b_failed": bool(failed) and side_a not in r.reason,
            "times_a": [round(t, 4) for t in r.think_times.get("A", [])],
            "max_b": round(max(r.think_times.get("B", []) or [0]), 4),
            "error": r.error, "pgn": r.pgn}


# ----------------------------------------------------------------- statistics
def elo(score):
    score = min(max(score, 1e-3), 1 - 1e-3)
    return -400 * math.log10(1 / score - 1)


def level_stats(games):
    n = len(games)
    w = sum(g["score"] == 1.0 for g in games)
    d = sum(g["score"] == 0.5 for g in games)
    s = (w + 0.5 * d) / n
    var = sum((g["score"] - s) ** 2 for g in games) / n
    return {"n": n, "w": w, "d": d, "l": n - w - d, "score": s, "var": var,
            "se": math.sqrt(var / n) if n > 1 else 0.0}


def summarize(results, levels, time_limit, header):
    from core import config
    allowance = time_limit + config.TIME_TOLERANCE
    lines = [header, ""]
    by_level = defaultdict(list)
    for r in results:
        if not invalid(r):
            by_level[r["level"]].append(r)
    opp_fail = [r for r in results if invalid(r)]

    lines.append(f"{'Level':<6}{'Stand-in':<16}{'Games':>6}{'  W-D-L':>12}{'Score':>8}{'95% CI':>15}"
                 f"{'Perf.':>8}{'R1 pts (of max)':>18}")
    total_pts, total_var, per_level = 0.0, 0.0, {}
    for level in levels:
        games = by_level.get(level, [])
        if not games:
            continue
        st = level_stats(games)
        wgt = points_weight(level)
        pts = 4 * wgt * st["score"]
        total_pts += pts
        total_var += (4 * wgt) ** 2 * st["se"] ** 2
        lo, hi = max(0, st["score"] - 1.96 * st["se"]), min(1, st["score"] + 1.96 * st["se"])
        opp = games[0]["opp"]
        perf = f"{int(opp[2:]) + elo(st['score']):.0f}" if opp.startswith("sf") else "-"
        lines.append(f"{level:<6}{opponent_label(opp):<16}{st['n']:>6}{st['w']:>6}-{st['d']}-{st['l']:<4}"
                     f"{100 * st['score']:>7.1f}%{f'{100 * lo:.0f}-{100 * hi:.0f}%':>15}{perf:>8}"
                     f"{f'{pts:.1f} of {4 * wgt}':>18}")
        ends = Counter(f"{'won' if g['score'] == 1 else 'lost' if g['score'] == 0 else 'drew'} by {g['reason']}"
                       for g in games)
        lines.append(f"{'':6}endings: " + ", ".join(f"{k} {v}" for k, v in ends.most_common(5))
                     + f"; average {sum(g['plies'] for g in games) / len(games):.0f} plies")
        per_level[level] = {**{k: v for k, v in st.items() if k != "var"}, "opp": opp, "points": pts,
                            "max_points": 4 * wgt, "endings": dict(ends)}
    max_pts = sum(4 * points_weight(lv) for lv in per_level)
    half = 1.96 * math.sqrt(total_var)
    lines += ["", f"Expected Round 1 points: {total_pts:.1f} of {max_pts}  (95%: {total_pts - half:.1f} "
                  f"to {total_pts + half:.1f})  over the levels played"]

    # Timing, as the referee measured it (includes process overhead).
    t = sorted(x for r in results if not invalid(r) for x in r["times_a"])
    timing = {}
    if t:
        p99 = t[min(len(t) - 1, int(0.99 * len(t)))]
        near = sum(x > 0.8 * allowance for x in t)
        timing = {"moves": len(t), "mean": sum(t) / len(t), "p99": p99, "max": t[-1],
                  "allowance": allowance, "over_80pct": near}
        lines.append(f"Our move times: {len(t)} moves, mean {1000 * timing['mean']:.0f} ms, p99 {1000 * p99:.0f} ms, "
                     f"max {1000 * t[-1]:.0f} ms = {100 * t[-1] / allowance:.0f}% of the {1000 * allowance:.0f} ms "
                     f"allowance; moves above 80% of it: {near}")
    bad = [r for r in results if r["a_failed"]]
    lines.append(f"Our failures (timeout / crash / illegal): {len(bad)}")
    for r in bad:
        lines.append(f"  !! level {r['level']} position {r['pid']}: {r['reason']}: {(r['error'] or '').strip()[-200:]}")
    if opp_fail:
        lines.append(f"Left out of the statistics (opponent failed or machine stalled): {len(opp_fail)} "
                     f"(e.g. {opp_fail[0]['reason']}: {(opp_fail[0]['error'] or '').strip()[-150:]})")
    return "\n".join(lines), {"levels": per_level, "points": total_pts, "points_ci": half,
                              "max_points": max_pts, "timing": timing, "failures": len(bad)}


def compare(results, other_dir, levels):
    """Game-by-game comparison with an earlier run on the same positions."""
    path = Path(other_dir) / "games.jsonl"
    old = {}
    for line in open(path, encoding="utf-8"):
        r = json.loads(line)
        if not invalid(r):
            old[(r["level"], r["pid"], r["a_white"])] = r["score"]
    lines = [f"\nCompared game by game with {other_dir} (same positions and colours):"]
    total, total_var = 0.0, 0.0
    for level in levels:
        diffs = [r["score"] - old[k] for r in results if r["level"] == level and not invalid(r)
                 and (k := (r["level"], r["pid"], r["a_white"])) in old]
        n = len(diffs)
        if n < 2:
            continue
        mean = sum(diffs) / n
        sd = math.sqrt(sum((d - mean) ** 2 for d in diffs) / (n - 1))
        se = sd / math.sqrt(n)
        wgt = 4 * points_weight(level)
        total += wgt * mean
        total_var += (wgt * se) ** 2
        lines.append(f"  level {level}: {n} paired games, score {100 * mean:+.1f} points "
                     f"(95%: {100 * (mean - 1.96 * se):+.1f} to {100 * (mean + 1.96 * se):+.1f}), "
                     f"changed results: {sum(d != 0 for d in diffs)}")
    half = 1.96 * math.sqrt(total_var)
    lines.append(f"  Round 1 points: {total:+.2f}  (95%: {total - half:+.2f} to {total + half:+.2f})")
    return "\n".join(lines)


# ----------------------------------------------------------------- main
def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--bot", default="my_bot", help="bot file or folder (default my_bot)")
    ap.add_argument("--name", required=True, help="run name: results/<name>/")
    ap.add_argument("--per-level", type=int, default=40, help="games per level (even; default 40)")
    ap.add_argument("--levels", default="2,3,4,5,6,7")
    ap.add_argument("--map", default="", help='override stand-ins, e.g. "3:sf1600,7:sf2500"')
    ap.add_argument("--time", type=float, default=0.25)
    ap.add_argument("--jobs", type=int, default=12)
    ap.add_argument("--seed", type=int, default=2026)
    ap.add_argument("--compare", default=None, help="earlier run name (results/<name>) to compare with")
    ap.add_argument("--stockfish", default=None)
    ap.add_argument("--summary-only", action="store_true", help="recompute summary/viewer from saved games")
    args = ap.parse_args()

    sf = args.stockfish or os.environ.get("STOCKFISH_PATH") or (str(DEFAULT_SF) if DEFAULT_SF.is_file() else None)
    if sf:
        os.environ["STOCKFISH_PATH"] = sf
    stand_in = dict(DEFAULT_MAP)
    for item in filter(None, args.map.split(",")):
        lv, opp = item.split(":")
        stand_in[int(lv)] = opp.strip()
    levels = [int(x) for x in args.levels.split(",")]

    out = KIT / "results" / args.name
    if args.summary_only:
        old = json.loads((out / "summary.json").read_text(encoding="utf-8"))
        results = [json.loads(l) for l in open(out / "games.jsonl", encoding="utf-8")]
        levels = sorted({r["level"] for r in results})
        header = (f"Run '{args.name}': {old['bot']} (sha {old['sha']}, {old['size'] / 1024:.1f} KiB), "
                  f"{old['time']}s/move, seed {old['seed']}, {len(results)} games (summary recomputed)")
        text, summary = summarize(results, levels, old["time"], header)
        if args.compare:
            text += compare(results, KIT / "results" / args.compare, levels)
        print(text)
        (out / "summary.txt").write_text(text + "\n", encoding="utf-8")
        summary.update({k: old[k] for k in ("name", "bot", "sha", "size", "time", "seed", "stand_ins")})
        (out / "summary.json").write_text(json.dumps(summary, indent=1), encoding="utf-8")
        from game_viewer import build_viewer
        print(f"Viewer: {build_viewer(out)}")
        return

    a_path = resolve(args.bot)
    if Path(a_path).is_dir():
        a_path = str(Path(a_path) / "bot.py")
    size, sha, errors = arena_checks(a_path)
    print(f"Bot: {a_path}  ({size} bytes = {size / 1024:.1f} KiB, sha {sha})")
    if errors:
        sys.exit("Arena checks FAILED, not playing:\n  " + "\n  ".join(errors))
    print("Arena checks passed (size <= 100 KiB, static code checks).")

    tasks = []
    for level in levels:
        positions = random.Random(args.seed * 100 + level).sample(range(960), (args.per_level + 1) // 2)
        for g in range(args.per_level):
            tasks.append((level, stand_in[level], a_path, positions[g // 2], g % 2 == 0, args.time))
    random.Random(1).shuffle(tasks)         # mix levels so slow and fast games share the pool
    print(f"{len(tasks)} games: levels {levels}, {args.per_level} per level, {args.time}s/move, "
          f"seed {args.seed}, {args.jobs} parallel. Stand-ins: "
          + ", ".join(f"{lv}={opponent_label(stand_in[lv])}" for lv in levels), flush=True)

    out = KIT / "results" / args.name
    out.mkdir(parents=True, exist_ok=True)
    results, t0 = [], time.time()
    with ProcessPoolExecutor(max_workers=args.jobs) as pool:
        futures = [pool.submit(play_one, t) for t in tasks]
        for i, f in enumerate(as_completed(futures), 1):
            r = f.result()
            results.append(r)
            mark = {1.0: "W", 0.5: "D", 0.0: "L"}[r["score"]]
            if i % 10 == 0 or r["a_failed"] or r["b_failed"] or i == len(tasks):
                print(f"[{i:>4}/{len(tasks)}] {time.time() - t0:5.0f}s  last: L{r['level']} pos {r['pid']} "
                      f"{mark} {r['reason']}" + ("  !!" if r["a_failed"] or r["b_failed"] else ""), flush=True)

    results.sort(key=lambda r: (r["level"], r["pid"], not r["a_white"]))
    with open(out / "games.jsonl", "w", encoding="utf-8") as fh:
        for idx, r in enumerate(results):
            r["idx"] = idx
            fh.write(json.dumps({k: v for k, v in r.items() if k != "pgn"}) + "\n")
    (out / "games.pgn").write_text("\n\n".join(r["pgn"] for r in results) + "\n", encoding="utf-8")

    header = (f"Run '{args.name}': {a_path} (sha {sha}, {size / 1024:.1f} KiB), {args.time}s/move, "
              f"seed {args.seed}, {len(results)} games in {time.time() - t0:.0f}s")
    text, summary = summarize(results, levels, args.time, header)
    if args.compare:
        text += compare(results, KIT / "results" / args.compare, levels)
    print("\n" + text)
    (out / "summary.txt").write_text(text + "\n", encoding="utf-8")
    summary.update({"name": args.name, "bot": a_path, "sha": sha, "size": size, "time": args.time,
                    "seed": args.seed, "stand_ins": {str(lv): stand_in[lv] for lv in levels}})
    (out / "summary.json").write_text(json.dumps(summary, indent=1), encoding="utf-8")

    from game_viewer import build_viewer
    print(f"Viewer: {build_viewer(out)}")


if __name__ == "__main__":
    main()
