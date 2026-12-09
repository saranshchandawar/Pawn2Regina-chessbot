# Team name: <your team name>

**Members:** <name (roll number)>, <name (roll number)>

## Our approach

**Search.** Iterative-deepening negamax with alpha-beta pruning: we search 1 ply, then
2, then 3, ... and always keep the best move of the last *finished* depth. A
transposition table (a dict keyed by the position's hash, size-capped) remembers
scores, bounds and best moves, and persists between moves of a game. At the leaves a
quiescence search plays out captures and queen promotions (stand-pat, delta pruning,
skipping clearly losing captures), so we never evaluate in the middle of an exchange.
Moves are ordered TT move -> captures by MVV-LVA -> promotions -> killer moves -> history
heuristic, which makes alpha-beta prune far more.

**Evaluation.** One function, tapered between middlegame and endgame by the material on
the board: material, piece-square tables generated from small formulas (centralisation,
pawn advancement, king shelter; nothing tied to the standard starting squares, since
this is Chess960), bishop pair, mobility, rooks on open files, pawn structure (isolated,
doubled, passed pawns), king safety (pawn shield, open files, attackers near the king)
and, in won endgames, driving the enemy king to the edge.

**Rules and draws.** Every rule question goes through python-chess (`legal_moves`,
`push`/`pop`, `is_check`, `outcome()`, `is_variant_end()`), so a rule change applies to
the search automatically. Mates are scored by distance (shortest mate preferred); draws
by repetition, the 50-move rule, insufficient material and the 200-ply limit are
recognised in the search, with a small contempt so we avoid draws when ahead.

**Time.** The clock is checked every 32 nodes; the search aborts at ~52% of
`time_limit` and starts no new depth after ~28%, leaving a wide margin for process
overhead and a slower arena machine. The garbage collector is paused during search.
`get_move` always returns a legal move: a top-level safety net falls back to the best
move found so far, or the first legal move.

## AI tools used
Claude (Anthropic) helped write and test the code (search, evaluation, test scripts).
We reviewed every part and can explain it.
