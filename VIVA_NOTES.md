# Viva notes: how our bot works

For both team members. Everything here is in `my_bot/bot.py` (one file, ~45 KB).
Sections of the file: 1 Settings, 2 Evaluation tables, 3 Evaluation (+ SEE),
4 Search, 5 Entry point.

## 1. The big picture (30-second answer)

`get_move(board, time_limit)` runs **iterative deepening**: a full search to depth 1,
then 2, then 3, ... Each search is **negamax with alpha-beta pruning**. At depth 0 a
**quiescence search** plays out captures so we never evaluate in the middle of an
exchange. Positions are scored by a hand-written **evaluation** (material +
piece-square tables + pawn structure + mobility + king safety). When time runs out we
play the best move of the last *finished* depth. Every chess rule comes from
python-chess, so a rule change needs no code change.

## 2. Search, step by step

**Negamax** (`Searcher.negamax`): the score of a position for the side to move is the
maximum over moves of `-score(child)`. One function serves both colours.

**Alpha-beta**: `alpha` = the best score we are already guaranteed, `beta` = the most
the opponent will allow. If a move scores `>= beta`, the opponent would never let us
reach this position, so we stop searching it (a *cutoff*). Same result as plain
minimax, far fewer nodes, provided good moves are searched first.

**Iterative deepening** (`Searcher.think`): depth 1, 2, 3, ... Gives a usable move at
any moment, and each depth's best move is searched first at the next depth (through
the TT), which makes alpha-beta much faster.

**Aspiration windows** (in `think`, from depth 4): the score rarely changes much from
one depth to the next, so we search with alpha = score - 50, beta = score + 50 instead
of -inf..+inf. A narrow window gives many more cutoffs. If the result falls outside
the window (fail low/high), we widen it 4x and search again; past 1000 we do a full
search. Tested: +79 Elo in self-play.

**Transposition table** (`self.tt`, a dict): key = `hash(board._transposition_key())`
(pieces, side to move, castling, en passant). Value = (depth, bound type, score, best
move as an int). Bound types: EXACT, LOWER (failed high, score is at least this),
UPPER (failed low, at most this). If a stored entry is deep enough and its bound
settles the question, we return it without searching. Mate scores are stored relative
to the node (`score_to_tt`) because "mate in 3 from here" is a different number at
different distances from the root. The cap is 400k entries (about 85 MB); the TT
persists between moves of a game.

**Quiescence search** (`Searcher.quiesce`): only captures and queen promotions (all
moves if in check). *Stand pat*: the side to move may decline to capture, so the
static eval is a lower bound. *Delta pruning*: skip a capture that can't lift us
to alpha even if it wins the piece. *SEE*: skip captures that lose material.
It also uses the TT: any stored entry whose bound settles the question is returned,
and its own results are stored with depth 0 (never replacing a deeper entry). The
same capture sequences come up again at every iteration, so this saves ~20% of the
nodes. Tested: +47 Elo in self-play.

**SEE, static exchange evaluation** (`see`): plays out all captures on one square,
least valuable attacker first, each side free to stop. QxP with the pawn defended →
negative → skipped in quiescence, ordered last in the main search. Handles x-rays
(a rook behind a rook) through `attackers_mask(..., occupied)`.

**Move ordering** (`order_moves`, `moves_in_order`): 1) the TT move (tried before the
other moves are even generated), 2) winning/equal captures by MVV-LVA (most valuable
victim, least valuable attacker), 3) queen promotions, 4) two killer moves per ply
(quiet moves that caused a cutoff at the same depth elsewhere), 5) quiet moves by
history score (how often a from-to move caused cutoffs), 6) losing captures.

**Selective search** (on when `time_limit >= 0.2 s`; tested +15 Elo at 0.25 s,
+115 at 0.5 s, +98 at 1 s):
* *PVS*: after the first move, search others with a zero-width window (just "is it
  better than alpha?"), re-search fully only if yes.
* *Null-move pruning*: let the opponent move twice (we "pass"); if we're still above
  beta with a reduced search, a real move will be too. Not when in check, not without
  pieces (zugzwang), and only under standard rules.
* *Late move reductions*: quiet moves late in the ordering are searched one or two
  plies shallower; if one surprises us, it is re-searched at full depth.
* *Reverse futility*: near the leaves, if the static eval is far above beta, cut.
* *Futility*: at depth 1-2, if the static eval is far below alpha, quiet non-checking
  moves are skipped.
* These only apply at null-window nodes (not on the main line) and not in check.

**Check extension**: when in check, search one ply deeper (forcing lines matter).

**Mate-distance pruning / mate scores**: mate in n plies = `MATE - n`, so shorter
mates score higher and we take the fastest one.

## 3. Evaluation (`evaluate`)

Scored as white minus black, returned from the side to move's view.
* **Tapered**: a middlegame and an endgame score, blended by phase (N, B = 1, R = 2,
  Q = 4; 24 = full board).
* **Material + piece-square tables**, generated from formulas (`square_bonus`):
  centralisation for knights/bishops/queens, pawn advancement, rook on the 7th, king
  sheltered in the middlegame and centralised in the endgame. **Chess960**: no bonus
  tied to standard starting squares.
* **Pawns**: isolated and doubled penalties; passed pawns by rank, plus in endgames
  the enemy king's distance from the pawn's path and our own king's support.
* **Pieces**: mobility, bishop pair, rooks on open/half-open files. Mobility counts
  attacked squares that are not our own pieces *and not guarded by an enemy pawn*
  ("safe mobility": a knight that can only go where a pawn takes it isn't mobile).
  Tested +36 Elo.
* **Outposts**: +30 mg / +15 eg for a knight or bishop in the enemy half on a square
  guarded by our pawn that no enemy pawn can attack (it can't be chased away).
  Tested +48 Elo. Both use the pawn-attack bitboards computed once at the start of
  `evaluate`.
* **King safety**: pawn shield, open files near the king, and attackers hitting the
  king zone, turned into a penalty that grows faster than linearly.
* **Development** (middlegame): -20 per knight/bishop still on its back rank, and
  another -20 each if our queen has already left home. Added after analysing our
  losses to Stockfish: early queen raids (e.g. Qxa7 grabbing a pawn) with the minor
  pieces still at home were a recurring mistake. Works in Chess960 because it only
  asks "is the piece still on the first rank?".
* **Threats**: +40 (mg) / +30 (eg) per enemy piece attacked by one of our pawns, and
  +20 / +15 per enemy piece we attack that nothing defends. Pawn attacks are computed
  by shifting the pawn bitboard diagonally (masking the a/h file so nothing wraps
  around the board edge). Why it helps: at the end of the search, "stand pat" assumes
  nothing of ours is about to be lost; this term warns about pieces that are.
  Tested: +62 Elo in self-play.
* **Endgames**: when clearly ahead, drive the enemy king to the edge and bring ours
  closer (that's how K+R vs K gets mated); without pawns a minor piece up is drawish.
* Evaluations are cached per position (`eval_cache`).

## 4. Rules, draws, contempt

* Legal moves, check, mate, stalemate, insufficient material, the 50-move rule and
  variant wins all come from python-chess (`generate_legal_moves`, `is_check`,
  `outcome()`, `is_variant_end()`, `is_fifty_moves()`, `is_insufficient_material()`).
  Under the finals' new rules (a new `chess.Board` subclass in `core/variants.py`) the
  search follows them automatically. Our only rule-related logic: repetition detection
  in the search (any repeat = draw) and the 200-ply competition limit.
* **Contempt** (`CONTEMPT = 20`): a draw counts as -0.2 pawns for us, so we avoid
  repetitions when equal or better.

## 5. Time and safety

* Deadline = 70% of `time_limit` (hard stop, checked every 4 nodes by raising
  `SearchTimeout`); no new depth after 65%. (v5 used 52% / 45%; the more time we use,
  the stronger we are, so we raised them and tested the risk on a single pinned core.)
* Overload guard: after each move we record how far past the deadline it finished
  (worst of the last 8 moves). If a move ran more than 10 ms late, both limits shrink by
  twice that lateness, never below 40%. On a normal machine it never triggers.
  Measured: slowest move 197 ms of the 300 ms allowance in 48,000 ladder moves, 181 ms
  on one pinned core; the arena allows 100% + 50 ms.
* Quiescence only generates quiet queen promotions when a pawn is on its 7th rank
  (same moves, ~3.7% faster).
* Garbage collector off during the game (a collection can take ~10 ms at a random
  moment); the bot creates no reference cycles, and we collect every 25 moves at the
  start of a move, inside its budget.
* `get_move` catches any exception and returns the best move so far, or the first
  legal move. Tested by making the evaluation crash on purpose.
* Memory: up to ~122 MB measured in long games at 1 s/move (the TT also holds
  quiescence results now and fills to its 400k cap; it is cleared when full). Limit 256 MB.

## 6. How we tested

* `tools/match.py`: hundreds of games between two versions with the kit's referee,
  paired Chess960 positions, both colours; Elo estimate with 95% interval.
* A change was kept only if it won. v2 vs v1: +164 Elo.
* Strength anchor (v2): vs Stockfish limited to 1500 Elo we scored 52.5%, vs 1320 83%,
  vs 2100 about 18%. Final version (v5) vs Stockfish 2100, compared with v3 on the
  same openings: 22.0% vs 19.7% at 0.25 s (300 games), 30.7% vs 33.0% at 0.5 s (150),
  38.4% vs 37.8% at 1 s (250). Overall level with v3 against Stockfish, and ahead in
  self-play (+17 Elo at 0.25 s, +7 at 1 s).
* Lesson: self-play can mislead. "TT-sharpened static eval" (use a stored search
  bound instead of the static eval before pruning) won +18 Elo in self-play but cost
  ~7 points against Stockfish at 1 s (30.6% vs 38.4% over 250 paired games),
  probably by pruning lines a stronger opponent finds. We removed it. Self-play gains are much larger than gains vs Stockfish: an improvement
  helps most against an opponent with the same blind spots.
* `tools/blunders.py`: Stockfish analyses our games vs Stockfish 2100 and lists our
  mistakes (development tool only; nothing from Stockfish goes into the bot).
* Ideas that were tested and rejected: Texel-tuned weights (trained on 155k positions
  of our own games: no gain), late move pruning, internal iterative reduction,
  log-based LMR, countermove heuristic, history penalties, null move from depth 2,
  staged move generation, quiet checks in quiescence, "improving" heuristic, safe
  checks in king danger, supported pawns, bad bishops, and retuned pruning margins
  and reduction thresholds (the current ones were already best).
* `tools/tactics.py`: tactics, edge cases, crash injection, every rule variant.
* `tools/bench.py`: nodes/s (~40-50k) and depth reached (typically 4-6 at 0.25 s,
  5-8 at 1 s). Note: on our laptop (Windows, hybrid Intel CPU, Balanced power plan)
  a process that computes for more than ~3 s in a row gets moved to slow cores and
  drops to ~6k nodes/s; long benchmark runs are affected, single moves are not.
  The time control is clock-based, so a slow machine only means less depth, never
  a timeout.

## 7. Finals: adapting to a rule change (24 h)

1. Copy in the new `core/variants.py`, then:
   `python tools/tactics.py` (it plays every variant) and
   `python play_local.py --variant NAME --time 1.0`.
2. Most likely no code change is needed. Things to look at: null move is off for any
   non-standard board (`null_ok`); the evaluation assumes chess values, so if the
   new rule makes e.g. checks or the king's position matter, add a term in
   `evaluate`.
3. Validate: `python make_submission.py --round 3 --variant NAME`.
