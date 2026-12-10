#!/usr/bin/env python3
"""
Sanity tests for a bot, run in-process (fast, no referee):

  1. Tactics   : mate in one, winning material, promotion, stalemate avoidance.
  2. Legality  : en passant, Chess960 castling, in-check positions.
  3. Edge cases: 200-ply limit, 50-move rule, long histories.
  4. Variants  : short self-play games under every rule variant in core/variants.py.
                 Any exception the bot's safety net swallowed is reported as a FAIL,
                 so hidden crashes cannot slip through.

  python tools/tactics.py                    # tests my_bot/bot.py at 0.25 s
  python tools/tactics.py versions/v1.py --time 0.5
"""

import argparse
import importlib.util
import random
import sys
import time
from pathlib import Path

KIT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(KIT))

import chess  # noqa: E402
from core import variants  # noqa: E402

# (name, fen, kind, expected)
#   kind "mate"  : any mating move passes
#   kind "best"  : move must be one of the expected UCI moves
#   kind "legal" : any legal move passes
TESTS = [
    ("back-rank mate", "6k1/5ppp/8/8/8/8/5PPP/R5K1 w - - 0 1", "mate", None),
    ("queen mate on f7", "r1bqkbnr/pppp1ppp/2n5/4p3/2B1P3/5Q2/PPPP1PPP/RNB1K1NR w KQkq - 0 1", "mate", None),
    ("black mates on rank 1", "6k1/8/8/8/8/8/q4PPP/6K1 b - - 0 1", "mate", None),
    ("mate, not stalemate", "k7/8/2K5/8/8/8/8/1Q6 w - - 0 1", "mate", None),
    ("take hanging queen", "4k3/8/8/3q4/8/8/3R4/4K3 w - - 0 1", "best", {"d2d5"}),
    ("knight fork", "2q3k1/8/8/3N4/8/8/8/6K1 w - - 0 1", "best", {"d5e7"}),
    ("promote to queen", "8/P6k/8/8/8/8/8/K7 w - - 0 1", "best", {"a7a8q"}),
    ("don't hang the queen", "4k3/8/8/8/3q4/8/3P4/3QK3 b - - 0 1", "best", None),   # just must not blunder (checked below)
    ("en passant", "4k3/8/8/3pP3/8/8/8/4K3 w - d6 0 1", "legal", None),
    ("Chess960 castling", "1r3k1r/pppppppp/8/8/8/8/PPPPPPPP/1R3K1R w HBhb - 0 1", "legal", None),
    ("only move in check", "7k/8/8/8/8/8/6q1/7K w - - 0 1", "legal", None),
]


def load_bot(path):
    spec = importlib.util.spec_from_file_location(f"bot_under_test_{random.randrange(10**9)}", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def info(mod):
    s = getattr(mod, "_SEARCHER", None)
    return getattr(s, "info", {}) if s else {}


class Checker:
    def __init__(self, time_limit):
        self.time_limit = time_limit
        self.fails = 0
        self.max_time = 0.0

    def ask(self, mod, board):
        t0 = time.perf_counter()
        move = mod.get_move(board, self.time_limit)
        dt = time.perf_counter() - t0
        self.max_time = max(self.max_time, dt)
        err = info(mod).get("error")
        return move, dt, err

    def report(self, ok, label, detail):
        print(f"  {'OK  ' if ok else 'FAIL'}  {label}: {detail}")
        if not ok:
            self.fails += 1


def run_position_tests(mod, chk):
    print("Tactics / legality")
    for name, fen, kind, expected in TESTS:
        board = chess.Board(fen, chess960=True)
        move, dt, err = chk.ask(mod, board.copy())
        if not isinstance(move, chess.Move) or move not in board.legal_moves:
            chk.report(False, name, f"illegal/non-move {move!r}")
            continue
        san = board.san(move)
        ok = err is None
        if kind == "mate":
            board.push(move)
            ok = ok and board.is_checkmate()
        elif kind == "best" and expected:
            ok = ok and move.uci() in expected
        elif name == "don't hang the queen":
            ok = ok and move.uci() != "d4d2"   # Qxd2+?? Qxd2 loses the queen
        chk.report(ok, name, f"{san} in {dt:.3f}s {info(mod)}" + (f" ERROR {err}" if err else ""))


def play_through(mod, chk, board, plies, label):
    """Self-play `plies` moves from board; every move must be legal and error-free.
    The bot gets a board rebuilt from the start position like core/worker.py does
    (board.copy(stack=True) is buggy for crazyhouse in python-chess 1.11.2)."""
    cls, start_fen = type(board), board.fen()
    for _ in range(plies):
        if board.is_game_over(claim_draw=False) or board.ply() >= 200:
            break
        given = cls(start_fen, chess960=True)
        for m in board.move_stack:
            given.push_uci(m.uci())
        move, dt, err = chk.ask(mod, given)
        if not isinstance(move, chess.Move) or move not in board.legal_moves:
            chk.report(False, label, f"illegal move {move!r} at ply {board.ply()} in {board.fen()}")
            return
        if err:
            chk.report(False, label, f"swallowed error at ply {board.ply()}: {err} ({board.fen()})")
            return
        board.push(move)
    chk.report(True, label, f"reached ply {board.ply()}, {board.result(claim_draw=True)}")


def run_edge_tests(mod, chk):
    print("Edge cases")
    # Near the 200-ply limit: build a long shuffle history, then search.
    b = chess.Board.from_chess960_pos(518)
    knights = ["g1f3", "g8f6", "f3g1", "f6g8"]
    while b.ply() < 196:
        for u in knights:
            b.push_uci(u)
            if b.ply() >= 196:
                break
    # Repeated shuffles would be a threefold draw already; just check the bot copes.
    move, dt, err = chk.ask(mod, b.copy(stack=True))
    chk.report(move in b.legal_moves and err is None, "long history near ply 200", f"{move} in {dt:.3f}s")
    # 50-move counter at 99.
    b = chess.Board("8/8/4k3/8/8/3K4/8/4R3 w - - 99 120", chess960=True)
    move, dt, err = chk.ask(mod, b.copy())
    chk.report(move in b.legal_moves and err is None, "50-move counter at 99", f"{move} in {dt:.3f}s")
    # Tiny time limit.
    b = chess.Board.from_chess960_pos(7)
    t0 = time.perf_counter()
    move = mod.get_move(b.copy(), 0.01)
    chk.report(move in b.legal_moves, "time_limit = 0.01", f"{move} in {time.perf_counter() - t0:.3f}s")


def run_failure_tests(mod, chk):
    """Make parts of the bot crash on purpose: get_move must still return a legal
    move, quickly, and report the error in its info."""
    print("Failure injection (the safety net must catch these)")
    fen = "r1bqkbnr/pppp1ppp/2n5/4p3/4P3/5N2/PPPP1PPP/RNBQKB1R w KQkq - 2 3"

    def crash_after(n, exc):
        calls = {"n": 0}

        def bad(*args, **kwargs):
            calls["n"] += 1
            if calls["n"] > n:
                raise exc
            return original_eval(*args, **kwargs)
        return bad

    original_eval, original_prepare = mod.evaluate, mod.Searcher.prepare
    cases = [("evaluate crashes immediately", "evaluate", crash_after(0, RuntimeError("boom"))),
             ("evaluate crashes mid-search", "evaluate", crash_after(500, ZeroDivisionError())),
             ("MemoryError mid-search", "evaluate", crash_after(300, MemoryError())),
             ("search set-up crashes", "prepare", None)]
    for label, target, patch in cases:
        board = chess.Board(fen, chess960=True)
        try:
            if target == "evaluate":
                mod.evaluate = patch
            else:
                def broken_prepare(self, b):
                    raise KeyError("broken")
                mod.Searcher.prepare = broken_prepare
            move, dt, err = chk.ask(mod, board.copy(stack=True))
        finally:
            mod.evaluate, mod.Searcher.prepare = original_eval, original_prepare
        ok = isinstance(move, chess.Move) and move in board.legal_moves and err is not None and dt < 0.2
        chk.report(ok, label, f"{move} in {dt:.3f}s, caught {err}")
    mod._SEARCHER = mod.Searcher()                    # fresh state for the remaining tests


def run_variant_tests(mod, chk, plies):
    print(f"Variants (self-play, up to {plies} plies each)")
    rng = random.Random(1)
    for name in variants.available():
        cls = variants.find(name)
        board = cls.from_chess960_pos(rng.randrange(960))
        play_through(mod, chk, board, plies, name)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("bot", nargs="?", default=str(KIT / "my_bot" / "bot.py"))
    ap.add_argument("--time", type=float, default=0.25)
    ap.add_argument("--variant-plies", type=int, default=40)
    args = ap.parse_args()
    mod = load_bot(args.bot)
    chk = Checker(args.time)
    run_position_tests(mod, chk)
    run_edge_tests(mod, chk)
    run_failure_tests(mod, chk)
    run_variant_tests(mod, chk, args.variant_plies)
    print(f"\n{'ALL PASSED' if not chk.fails else f'{chk.fails} FAILED'}  "
          f"(slowest get_move: {chk.max_time:.3f}s at time_limit {args.time}s)")
    return 1 if chk.fails else 0


if __name__ == "__main__":
    sys.exit(main())
