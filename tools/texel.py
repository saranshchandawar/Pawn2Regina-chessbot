"""Texel tuning of the evaluation weights (development tool, not submitted).

Idea: for many positions from real games we know the final result (1, 0.5, 0 for
White). A good evaluation should predict it: sigmoid(eval) ~ result. We change one
weight at a time by +-step and keep the change if the prediction error (mean squared
error) goes down; repeat until nothing improves.

  python tools/texel.py extract OUT.txt PGN [PGN ...]   # quiet positions + results
  python tools/texel.py tune SRC.py POSITIONS.txt DST.py [--epochs N] [--workers N]

Only games between versions of our own bot are used (players named A and B).
"""

import argparse
import ast
import importlib.util
import math
import multiprocessing as mp
import random
import sys
import time

import chess
import chess.pgn

# (name, index or None, step). Index = element of a tuple constant.
PARAMS = (
    [("MG_VALUE", i, 5) for i in range(1, 6)] + [("EG_VALUE", i, 5) for i in range(1, 6)]
    + [("PAWN_RANK_MG", i, 2) for i in range(2, 7)] + [("PAWN_RANK_EG", i, 2) for i in range(2, 7)]
    + [("KING_RANK_MG", i, 3) for i in range(1, 4)]
    + [(n, None, 1) for n in ("KNIGHT_CENTER_MG", "KNIGHT_CENTER_EG", "BISHOP_CENTER_MG",
                              "BISHOP_CENTER_EG", "QUEEN_CENTER_MG", "QUEEN_CENTER_EG",
                              "KING_CENTER_EG", "ROOK_CENTER_FILE_MG")]
    + [(n, None, 2) for n in ("ROOK_7TH_MG", "ROOK_7TH_EG", "ISOLATED_MG", "ISOLATED_EG",
                              "DOUBLED_MG", "DOUBLED_EG", "BISHOP_PAIR_MG", "BISHOP_PAIR_EG",
                              "ROOK_OPEN_MG", "ROOK_OPEN_EG", "ROOK_SEMI_OPEN_MG",
                              "ROOK_SEMI_OPEN_EG", "SHIELD_PAWN", "KING_OPEN_FILE")]
    + [("PASSED_MG", i, 3) for i in range(1, 7)] + [("PASSED_EG", i, 4) for i in range(1, 7)]
    + [(n, None, 1) for n in ("PASSER_ENEMY_KING", "PASSER_OWN_KING",
                              "KNIGHT_MOB_MG", "KNIGHT_MOB_EG", "BISHOP_MOB_MG", "BISHOP_MOB_EG",
                              "ROOK_MOB_MG", "ROOK_MOB_EG", "QUEEN_MOB_MG", "QUEEN_MOB_EG",
                              "KNIGHT_ATTACK", "BISHOP_ATTACK", "ROOK_ATTACK", "QUEEN_ATTACK")]
    + [("KING_DANGER_SCALE", None, 0.1)]       # multiplies the whole KING_DANGER table
)


def load(path, name="tuned_bot"):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def read_params(mod):
    values = {}
    for name, idx, _ in PARAMS:
        if name == "KING_DANGER_SCALE":
            values[(name, idx)] = 1.0
        else:
            v = getattr(mod, name)
            values[(name, idx)] = v[idx] if idx is not None else v
    return values


def apply_params(mod, values, base_danger):
    tuples = {}
    for (name, idx), v in values.items():
        if name == "KING_DANGER_SCALE":
            mod.KING_DANGER = tuple(round(d * v) for d in base_danger)
        elif idx is None:
            setattr(mod, name, v)
        else:
            tuples.setdefault(name, list(getattr(mod, name)))[idx] = v
    for name, lst in tuples.items():
        setattr(mod, name, tuple(lst))
    mod.PST_MG, mod.PST_EG = mod.build_psts()


# ----- extraction -------------------------------------------------------------
_xmod = None


def _extract_init(src):
    global _xmod
    _xmod = load(src)


def _extract_game(item):
    moves_uci, start_fen, result = item
    board = chess.Board(start_fen, chess960=True)
    searcher = _xmod.Searcher()
    searcher.deadline = float("inf")
    out = []
    for ply, uci in enumerate(moves_uci):
        if ply >= 16 and ply % 2 == 0 and not board.is_check() and not board.is_game_over():
            searcher.eval_cache = {}
            static = _xmod.evaluate(board)
            q = searcher.quiesce(board, -_xmod.INF, _xmod.INF, 0, 0)
            if q == static and abs(static) < 2000:          # quiet: no capture changes the score
                out.append(f"{board.fen()};{result}")
        board.push_uci(uci)
    return out


def extract(args):
    items = []
    for path in args.pgn:
        with open(path) as f:
            while (game := chess.pgn.read_game(f)) is not None:
                if {game.headers.get("White"), game.headers.get("Black")} != {"A", "B"}:
                    continue
                res = {"1-0": 1.0, "0-1": 0.0, "1/2-1/2": 0.5}.get(game.headers.get("Result"))
                if res is None:
                    continue
                items.append(([m.uci() for m in game.mainline_moves()], game.board().fen(), res))
    print(f"{len(items)} games")
    with mp.Pool(args.workers, _extract_init, (args.src,)) as pool:
        rows = set()
        for out in pool.imap_unordered(_extract_game, items, chunksize=8):
            rows.update(out)
    rows = sorted(rows)
    random.Random(1).shuffle(rows)
    with open(args.out, "w") as f:
        f.write("\n".join(rows) + "\n")
    print(f"{len(rows)} quiet positions -> {args.out}")


# ----- tuning -------------------------------------------------------------------
def _worker(conn, src, rows):
    mod = load(src)
    base_danger = tuple(mod.KING_DANGER)
    boards, results = [], []
    for fen, res in rows:
        boards.append(chess.Board(fen, chess960=True))
        results.append(res)
    evaluate = mod.evaluate
    while True:
        msg = conn.recv()
        if msg is None:
            return
        values, k = msg
        apply_params(mod, values, base_danger)
        err = 0.0
        evals = []
        for b, r in zip(boards, results):
            e = evaluate(b)
            if not b.turn:
                e = -e
            if k is None:
                evals.append(e)
            else:
                err += (r - 1.0 / (1.0 + 10.0 ** (-k * e / 400.0))) ** 2
        conn.send(evals if k is None else err)


class Pool:
    def __init__(self, src, rows, n):
        self.conns, self.procs = [], []
        for i in range(n):
            a, b = mp.Pipe()
            p = mp.Process(target=_worker, args=(b, src, rows[i::n]), daemon=True)
            p.start()
            self.conns.append(a)
            self.procs.append(p)

    def ask(self, values, k):
        for c in self.conns:
            c.send((values, k))
        return [c.recv() for c in self.conns]

    def close(self):
        for c in self.conns:
            c.send(None)


def fit_k(pool, values, results):
    evals = [e for part in pool.ask(values, None) for e in part]
    best = None
    for k100 in range(40, 301, 5):
        k = k100 / 100
        err = sum((r - 1 / (1 + 10 ** (-k * e / 400))) ** 2 for e, r in zip(evals, results))
        if best is None or err < best[0]:
            best = (err, k)
    return best[1]


def write_file(src, dst, values, base_danger):
    """Copy src to dst with the tuned values written into the constant assignments."""
    text = open(src, encoding="utf-8").read()
    lines = text.split("\n")
    by_name = {}
    for (name, idx), v in values.items():
        by_name.setdefault(name, {})[idx] = v
    if "KING_DANGER_SCALE" in by_name:
        scale = by_name.pop("KING_DANGER_SCALE")[None]
        by_name["KING_DANGER"] = {i: round(d * scale) for i, d in enumerate(base_danger)}
    tree = ast.parse(text)
    edits = []
    for node in tree.body:
        if not isinstance(node, ast.Assign) or len(node.targets) != 1:
            continue
        target = node.targets[0]
        names = [target.id] if isinstance(target, ast.Name) else (
            [t.id for t in target.elts] if isinstance(target, ast.Tuple) else [])
        if not any(n in by_name for n in names) or node.lineno != node.end_lineno:
            continue
        old = ast.literal_eval(node.value)
        olds = [old] if len(names) == 1 else list(old)
        news = []
        for n, o in zip(names, olds):
            if n not in by_name:
                news.append(o)
            elif isinstance(o, tuple):
                lst = list(o)
                for i, v in by_name[n].items():
                    lst[i] = v
                news.append(tuple(lst))
            else:
                news.append(by_name[n][None])
        new_src = repr(news[0]) if len(names) == 1 else ", ".join(repr(v) for v in news)
        edits.append((node.lineno - 1, node.value.col_offset, node.value.end_col_offset, new_src))
    for ln, a, b, new in sorted(edits, reverse=True):
        lines[ln] = lines[ln][:a] + new + lines[ln][b:]
    open(dst, "w", encoding="utf-8").write("\n".join(lines))


def tune(args):
    rows = []
    for line in open(args.positions):
        if line.strip():
            fen, res = line.strip().split(";")
            rows.append((fen, float(res)))
    if args.limit:
        rows = rows[:args.limit]
    n_val = len(rows) // 10
    val_rows, train_rows = rows[:n_val], rows[n_val:]
    print(f"train {len(train_rows)}, validation {len(val_rows)} positions, {args.workers} workers")
    mod = load(args.src)
    base_danger = tuple(mod.KING_DANGER)
    values = read_params(mod)
    train = Pool(args.src, train_rows, args.workers)
    val = Pool(args.src, val_rows, max(2, args.workers // 8))
    # Results in the same order as the workers return their evaluations.
    k = fit_k(train, values, [r for i in range(args.workers) for _, r in train_rows[i::args.workers]])
    print(f"K = {k}")

    def loss(pool, n, v):
        return sum(pool.ask(v, k)) / n

    best = loss(train, len(train_rows), values)
    print(f"start: train {best:.6f}  validation {loss(val, len(val_rows), values):.6f}")
    steps = {(n, i): s for n, i, s in PARAMS}
    for epoch in range(1, args.epochs + 1):
        t = time.time()
        improved = 0
        for key in values:
            for direction in (1, -1):
                changed = False
                while True:
                    trial = dict(values)
                    trial[key] = round(values[key] + direction * steps[key], 3)
                    if isinstance(values[key], int):
                        trial[key] = int(trial[key])
                    e = loss(train, len(train_rows), trial)
                    if e < best - 1e-9:
                        best, values, changed = e, trial, True
                        improved += 1
                    else:
                        break
                if changed:
                    break
        v = loss(val, len(val_rows), values)
        print(f"epoch {epoch}: train {best:.6f}  validation {v:.6f}  changes {improved}  "
              f"({time.time() - t:.0f}s)", flush=True)
        write_file(args.src, args.dst, values, base_danger)
        if not improved:
            break
    train.close()
    val.close()
    start = read_params(mod)
    print("changed weights:")
    for key, v in values.items():
        if v != start[key]:
            print(f"  {key[0]}{'' if key[1] is None else f'[{key[1]}]'}: {start[key]} -> {v}")
    print(f"written to {args.dst}")


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    x = sub.add_parser("extract")
    x.add_argument("out")
    x.add_argument("pgn", nargs="+")
    x.add_argument("--src", default="versions/v3_dev.py")
    x.add_argument("--workers", type=int, default=20)
    t = sub.add_parser("tune")
    t.add_argument("src")
    t.add_argument("positions")
    t.add_argument("dst")
    t.add_argument("--epochs", type=int, default=20)
    t.add_argument("--workers", type=int, default=20)
    t.add_argument("--limit", type=int, default=0)
    args = ap.parse_args()
    extract(args) if args.cmd == "extract" else tune(args)


if __name__ == "__main__":
    main()
