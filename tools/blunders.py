"""Where do we lose? (development tool; Stockfish is used only here, for analysis.)

For our moves in the given games, compare Stockfish's evaluation before and after the
move. A drop of more than THRESHOLD centipawns is a mistake. For each mistake we also
record the game phase and whether the refutation is tactical (Stockfish's best reply is a
capture or check), and how deep Stockfish needed to see the punishment.

  python tools/blunders.py PGN [--games N] [--depth D]
"""

import argparse
import os
from collections import Counter

import chess
import chess.engine
import chess.pgn

THRESHOLD = 150


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("pgn")
    ap.add_argument("--games", type=int, default=30)
    ap.add_argument("--depth", type=int, default=14)
    ap.add_argument("--ours", default="A")
    args = ap.parse_args()
    engine = chess.engine.SimpleEngine.popen_uci(os.environ["STOCKFISH_PATH"])
    engine.configure({"Threads": 1, "Hash": 64})
    limit = chess.engine.Limit(depth=args.depth, time=0.3)
    stats = Counter()
    examples = []
    with open(args.pgn) as f:
        n = 0
        while n < args.games and (game := chess.pgn.read_game(f)) is not None:
            us = chess.WHITE if game.headers["White"] == args.ours else chess.BLACK
            board = game.board()
            n += 1
            print(f"game {n}", flush=True)
            for move in game.mainline_moves():
                if board.turn == us and not board.is_game_over():
                    before = engine.analyse(board, limit)
                    best = before["pv"][0]
                    sb = before["score"].pov(us).score(mate_score=3000)
                    board.push(move)
                    if board.is_game_over():
                        board.pop()
                        board.push(move)
                        continue
                    after = engine.analyse(board, limit)
                    sa = after["score"].pov(us).score(mate_score=3000)
                    board.pop()
                    stats["moves"] += 1
                    loss = sb - sa
                    if loss > THRESHOLD and sb > -600:       # a real mistake, not a lost cause
                        reply = after["pv"][0] if after.get("pv") else None
                        board.push(move)
                        tactical = reply is not None and (board.is_capture(reply) or board.gives_check(reply))
                        pv_len = len(after.get("pv", []))
                        board.pop()
                        phase = ("opening" if board.ply() < 24 else
                                 "endgame" if len(board.piece_map()) <= 12 else "middlegame")
                        stats["mistakes"] += 1
                        stats["phase " + phase] += 1
                        stats["tactical" if tactical else "positional"] += 1
                        stats["we were capturing" if board.is_capture(move) else "quiet move"] += 1
                        if len(examples) < 80:
                            examples.append(f"{board.fen()}  played {board.san(move)}, best {board.san(best)}, "
                                            f"loss {loss}, reply {'tactical' if tactical else 'quiet'}")
                board.push(move)
    engine.quit()
    print(f"{n} games, {stats['moves']} of our moves, mistakes (> {THRESHOLD} cp): {stats['mistakes']}")
    for k, v in sorted(stats.items()):
        if k not in ("moves", "mistakes"):
            print(f"  {k}: {v}")
    print("examples:")
    for e in examples:
        print("  " + e)


if __name__ == "__main__":
    main()
