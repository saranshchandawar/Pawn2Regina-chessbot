"""Practice opponent: Stockfish at any Elo, read from the SF_ELO environment variable
(used by tools/ladder.py). Needs Stockfish installed (see _stockfish.py).
PRACTICE ONLY: engines are not allowed in submissions."""

import os

from _stockfish import StockfishBot

_bot = StockfishBot(elo=int(os.environ.get("SF_ELO", "1500")))


def get_move(board, time_limit):
    return _bot.move(board, time_limit)
