# Team name: Pawn2Regina

**Members:** Saransh Chandawar (25BCE2429), Manan Shah (25BCE2037)

## Our approach

**Search.** Iterative-deepening negamax with alpha-beta pruning: we search 1 ply, then
2, then 3, ... and always keep the best move of the last *finished* depth. From depth
4 each iteration first searches a narrow *aspiration window* around the previous score
(widened and re-searched if the score falls outside it). Principal
variation search (null-window searches after the first move) with null-move pruning,
late move reductions, reverse futility and futility pruning lets us skip lines that
cannot matter; check extensions keep forcing lines alive. A transposition table (a
size-capped dict keyed by the position's hash) stores scores, bounds and best moves and
persists between moves; its move is tried before the others are even generated. At the
leaves a quiescence search plays out captures and queen promotions (stand-pat, delta
pruning, and static exchange evaluation to skip losing captures); it reads and writes
the same table, since capture sequences repeat a lot between iterations. Moves are ordered:
TT move, winning captures by MVV-LVA, promotions, killer moves, history heuristic,
losing captures last.

**Evaluation.** One function, tapered between middlegame and endgame by the material on
the board: material, piece-square tables generated from small formulas (centralisation,
pawn advancement, king shelter; nothing tied to the standard starting squares, since
this is Chess960), bishop pair, mobility (counting only squares no enemy pawn guards),
outposts (knights and bishops on a pawn-protected square in the enemy half that no enemy
pawn can attack), rooks on open files, pawn structure (isolated,
doubled, passed pawns, with king distances in endgames), king safety (pawn shield, open
files, attackers near the king), development (knights and bishops still on the back
rank, a queen that leaves home before them), threats (enemy pieces attacked by our
pawns, undefended enemy pieces we attack) and, in won endgames, driving the enemy king
to the edge. Evaluations are cached by position.

**Rules and draws.** Every rule question goes through python-chess (`legal_moves`,
`push`/`pop`, `is_check`, `outcome()`, `is_variant_end()`), so a rule change applies to
the search automatically. Mates are scored by distance (shortest mate preferred); draws
by repetition, the 50-move rule, insufficient material and the 200-ply limit are
recognised in the search, with a small contempt so we avoid draws when ahead.

**Time.** Everything scales from `time_limit`. The clock is checked every 4 nodes; the
search aborts at 70% of `time_limit` and starts no new depth after 65%, leaving a
margin for process overhead and a slower arena machine. An overload guard remembers how
late recent moves finished and shrinks both limits (down to 40%) if the machine is
running slow. Python's garbage collector is
off during the game (the bot creates no reference cycles) and runs only at the start
of a move, inside its time budget. `get_move` always returns a legal move: a safety net
falls back to the best move found so far, or the first legal move.

**How we tested.** Every change was kept only if it won a self-play match (hundreds of
Chess960 games, both colours) against the previous version, using the kit's referee.
To find our weaknesses we also played the kit's Stockfish practice opponents and had
Stockfish point out our mistakes in those games (development only; no engine, book
or data is part of the bot). That is how the development and threat terms came about. Changes were then checked
against Stockfish's 2100 practice level on the same openings, and at all three time
limits; one change that won in self-play but lost against Stockfish at 1 s was removed.

## AI tools used
Claude (Anthropic) helped write and test the code (search, evaluation, test scripts).
We reviewed every part and can explain it.
