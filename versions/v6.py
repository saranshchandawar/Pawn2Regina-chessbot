"""
Chessbot League 2026 bot.

Overview (details in README.md):
  * Search : iterative deepening negamax with alpha-beta pruning, aspiration windows,
             principal variation search, null-move pruning, late move reductions,
             futility pruning, check extensions, a transposition table (also used by
             the quiescence search), quiescence search with static exchange
             evaluation, and move ordering (TT move, MVV-LVA captures, promotions,
             killer moves, history heuristic).
  * Eval   : tapered (middlegame/endgame) material + piece-square tables built from
             small formulas, pawn structure, safe mobility, outposts, king safety,
             development, threats (pieces attacked by pawns or hanging), endgame
             king play.
  * Rules  : every rule question (legal moves, check, mate, stalemate, variant wins,
             insufficient material, 50-move rule) is answered by python-chess, so a
             rule change in core/variants.py flows into the search automatically.
  * Safety : hard time limit enforced inside the search; get_move always returns a
             move from board.legal_moves, even if something unexpected goes wrong.
"""

import gc
import time

import chess

# ===========================================================================
# 1. Settings
# ===========================================================================

MATE = 30000                 # score for "checkmate now"; mate in n plies = MATE - n
MATE_BOUND = MATE - 1000     # |score| above this means "a forced mate was found"
INF = 10 ** 6
MAX_PLY = 64                 # deepest ply the search may reach (incl. extensions)
MAX_DEPTH = 40               # deepest iteration of iterative deepening
GAME_PLY_LIMIT = 200         # competition rule: a game reaching 200 plies is a draw

CONTEMPT = 20                # a draw counts as -20 centipawns for us

# Time management, as fractions of time_limit (the referee also counts process
# overhead, and the arena machine may be slower than ours).
HARD_FRACTION = 0.70         # abort the search once this much time has passed
SOFT_FRACTION = 0.65         # do not start a new iteration after this much time
# Overload guard: after each move we measure how late we finished compared with the
# planned hard stop. Lateness beyond LATE_SLACK (e.g. an overloaded machine descheduling
# us) shrinks the budget of the following moves by LATE_FACTOR times that lateness.
LATE_SLACK = 0.010
LATE_FACTOR = 2.0
LATE_MEMORY = 8              # remember the worst lateness of the last 8 moves
MIN_HARD_FRACTION = 0.40     # the guard never cuts the hard stop below this
TIME_CHECK_MASK = 3          # look at the clock every 4 nodes (slow variants: ~0.5 ms per node)

TT_MAX_ENTRIES = 400_000     # transposition table cap (~220 bytes per entry)
EVAL_CACHE_MAX = 200_000     # cached static evaluations (~100 bytes per entry)

# Search features (each kept only after winning a test match).
# Selective search = PVS + null-move pruning + late move reductions + reverse futility
# + futility pruning. Self-play results vs the same bot without it: +15 Elo at
# 0.25 s/move (900 games), +115 at 0.5 s, +98 at 1 s. Below SELECTIVE_MIN_TIME the
# search is too shallow for pruning to pay off, so it is decided per move from
# time_limit alone.
SELECTIVE_MIN_TIME = 0.2     # seconds per move from which selective search is used
USE_CHECK_EXT = True         # extend the search by one ply when in check
RFP_MARGIN = 120             # reverse futility margin per ply of remaining depth
ASPIRATION_WINDOW = 50       # first window around the previous iteration's score
FUTILITY_MARGIN = (0, 150, 300)   # by remaining depth

_now = time.perf_counter

PAWN, KNIGHT, BISHOP, ROOK, QUEEN, KING = range(1, 7)
WHITE, BLACK = True, False


def popcount(bb):
    return bb.bit_count()


# ===========================================================================
# 2. Evaluation tables
# ===========================================================================
# Lists indexed by piece type (index 0 unused).

MG_VALUE = (0, 90, 320, 330, 480, 960, 0)        # middlegame material
EG_VALUE = (0, 120, 300, 320, 520, 940, 0)       # endgame material
SIMPLE_VALUE = (0, 100, 320, 330, 500, 950, 0)   # for material balance / delta pruning
ORDER_VALUE = (0, 1, 3, 3, 5, 9, 10)             # for MVV-LVA move ordering
SEE_VALUE = (0, 100, 320, 330, 500, 950, 20000)  # for static exchange evaluation

# Piece-square tables are generated from a few small formulas instead of being
# typed in: they reward centralisation, pawn advances and a sheltered king in
# the middlegame. They do not reward the standard-chess starting squares, which
# mean nothing in Chess960.
PAWN_RANK_MG = (0, 0, 2, 6, 14, 28, 50, 0)       # by rank, from the pawn's own side
PAWN_RANK_EG = (0, 0, 4, 10, 20, 35, 60, 0)
PAWN_FILE_MG = (-4, 0, 4, 10, 10, 4, 0, -4)      # central pawns are worth a little more
KING_FILE_MG = (10, 15, 0, -10, -10, 0, 15, 10)  # king safer near a corner ...
KING_RANK_MG = (0, -15, -35, -45, -55, -55, -55, -55)   # ... and on its back rank


def centrality(sq):
    """0 for a corner square up to 6 for the four centre squares."""
    f, r = sq & 7, sq >> 3
    return (14 - abs(2 * f - 7) - abs(2 * r - 7)) // 2


def square_bonus(piece_type, sq):
    """(middlegame, endgame) positional bonus for a WHITE piece on sq."""
    f, r = sq & 7, sq >> 3
    c = centrality(sq) - 3                       # -3 (corner) .. +3 (centre)
    if piece_type == PAWN:
        return PAWN_RANK_MG[r] + (PAWN_FILE_MG[f] if 2 <= r <= 4 else 0), PAWN_RANK_EG[r]
    if piece_type == KNIGHT:
        return 6 * c, 4 * c
    if piece_type == BISHOP:
        return 3 * c, 3 * c
    if piece_type == ROOK:
        return (16 if r == 6 else 0) + (4 if 2 <= f <= 5 else 0), (8 if r == 6 else 0)
    if piece_type == QUEEN:
        return 2 * c, 4 * c
    return KING_FILE_MG[f] + KING_RANK_MG[r], 8 * c


def build_psts():
    """PST[color][piece_type][square] = material + positional bonus.
    Black's tables are mirrored and negated, so evaluation just adds everything up
    and gets "white minus black"."""
    mg = [[[0] * 64 for _ in range(7)] for _ in range(2)]
    eg = [[[0] * 64 for _ in range(7)] for _ in range(2)]
    for pt in range(1, 7):
        for sq in range(64):
            bmg, beg = square_bonus(pt, sq)
            mg[WHITE][pt][sq] = MG_VALUE[pt] + bmg
            eg[WHITE][pt][sq] = EG_VALUE[pt] + beg
            mg[BLACK][pt][sq ^ 56] = -(MG_VALUE[pt] + bmg)    # sq ^ 56 flips the rank
            eg[BLACK][pt][sq ^ 56] = -(EG_VALUE[pt] + beg)
    return mg, eg


PST_MG, PST_EG = build_psts()
CENTRALITY = [centrality(sq) for sq in range(64)]
DISTANCE = [[chess.square_distance(a, b) for b in range(64)] for a in range(64)]


def build_masks():
    """Bitboard masks used by the pawn-structure and king-safety terms."""
    files = chess.BB_FILES
    adjacent = [(files[f - 1] if f > 0 else 0) | (files[f + 1] if f < 7 else 0) for f in range(8)]
    ahead = [[0] * 8 for _ in range(2)]          # ahead[color][rank]: all ranks in front
    for r in range(8):
        for rr in range(8):
            if rr > r:
                ahead[WHITE][r] |= chess.BB_RANKS[rr]
            if rr < r:
                ahead[BLACK][r] |= chess.BB_RANKS[rr]
    passed = [[0] * 64 for _ in range(2)]        # squares an enemy pawn would need to stop us
    front_file = [[0] * 64 for _ in range(2)]    # squares in front, same file
    shield = [[0] * 64 for _ in range(2)]        # pawn shield in front of a king
    for color in (WHITE, BLACK):
        step = 1 if color else -1
        for sq in range(64):
            f, r = sq & 7, sq >> 3
            front = ahead[color][r]
            passed[color][sq] = front & (files[f] | adjacent[f])
            front_file[color][sq] = front & files[f]
            near = 0
            for d in (1, 2):
                if 0 <= r + step * d <= 7:
                    near |= chess.BB_RANKS[r + step * d]
            shield[color][sq] = near & (files[f] | adjacent[f])
    king_zone = [chess.BB_KING_ATTACKS[sq] | chess.BB_SQUARES[sq] for sq in range(64)]
    king_files = [[files[f] for f in range(max(0, (sq & 7) - 1), min(7, (sq & 7) + 1) + 1)]
                  for sq in range(64)]
    return adjacent, passed, front_file, shield, king_zone, king_files


ADJACENT_FILES, PASSED_MASK, FRONT_FILE, SHIELD_MASK, KING_ZONE, KING_FILES = build_masks()

# Evaluation weights (centipawns). _MG = middlegame, _EG = endgame.
ISOLATED_MG, ISOLATED_EG = 10, 15            # penalty per isolated pawn
DOUBLED_MG, DOUBLED_EG = 12, 20              # penalty per pawn with a friendly pawn ahead
PASSED_MG = (0, 5, 10, 15, 30, 50, 80, 0)    # passed pawn bonus by relative rank
PASSED_EG = (0, 10, 20, 35, 60, 100, 150, 0)
PASSER_ENEMY_KING, PASSER_OWN_KING = 4, 2    # endgame king distances to a passer's stop square
BISHOP_PAIR_MG, BISHOP_PAIR_EG = 30, 50
ROOK_OPEN_MG, ROOK_OPEN_EG = 25, 10          # rook on a file without pawns
ROOK_SEMI_OPEN_MG, ROOK_SEMI_OPEN_EG = 12, 5  # rook on a file without our pawns
# Mobility: bonus per attacked square not occupied by our own pieces, relative to a
# typical count (so an average piece gets ~0).
KNIGHT_MOB_MG, KNIGHT_MOB_EG, KNIGHT_MOB_BASE = 4, 4, 4
BISHOP_MOB_MG, BISHOP_MOB_EG, BISHOP_MOB_BASE = 5, 5, 6
ROOK_MOB_MG, ROOK_MOB_EG, ROOK_MOB_BASE = 2, 4, 6
QUEEN_MOB_MG, QUEEN_MOB_EG, QUEEN_MOB_BASE = 1, 2, 12
# King attack: units per piece attacking the enemy king zone, turned into a penalty.
KNIGHT_ATTACK, BISHOP_ATTACK, ROOK_ATTACK, QUEEN_ATTACK = 2, 2, 3, 5
KING_DANGER = (0, 0, 4, 10, 18, 28, 40, 54, 70, 88, 108, 130, 150, 170, 190, 210)
SHIELD_PAWN = 12                     # per pawn in front of the king (middlegame)
KING_OPEN_FILE = 12                  # per file next to the king without our pawn
TEMPO = 10                           # bonus for having the move
UNDEVELOPED_MG = 20                  # per knight/bishop still on its back rank
EARLY_QUEEN_MG = 20                  # ... extra, per such piece, when our queen has left home
THREAT_PAWN_MG, THREAT_PAWN_EG = 40, 30   # per enemy piece attacked by one of our pawns
HANGING_MG, HANGING_EG = 20, 15           # per undefended enemy piece we attack
NOT_FILE_A, NOT_FILE_H = ~chess.BB_FILE_A & chess.BB_ALL, ~chess.BB_FILE_H & chess.BB_ALL
OUTPOST_MG, OUTPOST_EG = 30, 15      # knight/bishop in the enemy half, protected by our pawn,
                                     # and no enemy pawn can attack it there
ENEMY_HALF = (chess.BB_RANK_3 | chess.BB_RANK_4 | chess.BB_RANK_5,     # for Black
              chess.BB_RANK_4 | chess.BB_RANK_5 | chess.BB_RANK_6)     # for White
MOPUP_EDGE = 10                      # endgame: push the losing king to the edge
MOPUP_CLOSE = 6                      # endgame: bring our king closer

FILE_ATT, RANK_ATT, DIAG_ATT = chess.BB_FILE_ATTACKS, chess.BB_RANK_ATTACKS, chess.BB_DIAG_ATTACKS
FILE_MSK, RANK_MSK, DIAG_MSK = chess.BB_FILE_MASKS, chess.BB_RANK_MASKS, chess.BB_DIAG_MASKS
KNIGHT_ATT, BB_FILES = chess.BB_KNIGHT_ATTACKS, chess.BB_FILES


# ===========================================================================
# 3. Evaluation
# ===========================================================================

def evaluate(board):
    """Static score in centipawns from the point of view of the side to move.

    Everything is summed as "white minus black". This is the hottest function of the
    bot (it runs at almost every node), so each piece type has its own small loop and
    bit counts are inlined."""
    occupied = board.occupied
    pawns, knights, bishops = board.pawns, board.knights, board.bishops
    rooks, queens = board.rooks, board.queens
    kings = (board.king(BLACK), board.king(WHITE))      # indexed by color (BLACK=0, WHITE=1)
    mg = eg = 0
    mat = [0, 0]                                        # simple material per colour
    attack_units = [0, 0]                               # pressure each colour puts on the enemy king
    cover = [0, 0]                                      # all squares each colour attacks
    # Squares attacked by each colour's pawns (shifted diagonally, without wrapping
    # round the board edge).
    wp, bp = pawns & board.occupied_co[WHITE], pawns & board.occupied_co[BLACK]
    pawn_cover = [(((bp >> 7) & NOT_FILE_A) | ((bp >> 9) & NOT_FILE_H)) & chess.BB_ALL,
                  (((wp << 7) & NOT_FILE_H) | ((wp << 9) & NOT_FILE_A)) & chess.BB_ALL]

    for color in (WHITE, BLACK):
        own = board.occupied_co[color]
        not_own = ~own
        my_pawns = pawns & own
        their_pawns = pawns & ~own
        my_knights, my_bishops = knights & own, bishops & own
        my_rooks, my_queens = rooks & own, queens & own
        n_bishops = my_bishops.bit_count()
        mat[color] = (100 * my_pawns.bit_count() + 320 * my_knights.bit_count() + 330 * n_bishops
                      + 500 * my_rooks.bit_count() + 950 * my_queens.bit_count())
        pst_mg, pst_eg = PST_MG[color], PST_EG[color]
        enemy_king, own_king = kings[not color], kings[color]
        zone = KING_ZONE[enemy_king] if enemy_king is not None else 0
        smg = seg = 0                                   # extras, from this colour's view
        units = 0
        cov = 0                                         # squares this colour's pieces attack
        # Mobility counts only squares no enemy pawn guards ("safe mobility").
        mob_area = not_own & ~pawn_cover[not color]
        # Outpost squares: guarded by our pawn, out of reach of enemy pawns.
        outposts = pawn_cover[color] & ~pawn_cover[not color] & ENEMY_HALF[color]

        # Pawns: material + table, isolated, doubled, passed.
        tmg, teg = pst_mg[PAWN], pst_eg[PAWN]
        passed_mask, front_file = PASSED_MASK[color], FRONT_FILE[color]
        bb = my_pawns
        while bb:
            sq = (bb & -bb).bit_length() - 1
            bb &= bb - 1
            mg += tmg[sq]
            eg += teg[sq]
            if not my_pawns & ADJACENT_FILES[sq & 7]:
                smg -= ISOLATED_MG
                seg -= ISOLATED_EG
            if my_pawns & front_file[sq]:
                smg -= DOUBLED_MG
                seg -= DOUBLED_EG
            elif not their_pawns & passed_mask[sq]:
                rank = (sq >> 3) if color else 7 - (sq >> 3)
                smg += PASSED_MG[rank]
                seg += PASSED_EG[rank]
                if rank >= 3:
                    # Endgame: a passer is stronger when the enemy king is far from the
                    # square in front of it and our own king is close.
                    stop = sq + 8 if color else sq - 8
                    weight = rank - 2
                    if enemy_king is not None:
                        seg += PASSER_ENEMY_KING * weight * DISTANCE[enemy_king][stop]
                    if own_king is not None:
                        seg -= PASSER_OWN_KING * weight * DISTANCE[own_king][stop]

        # Knights: table, mobility, attacks on the enemy king zone.
        bb = my_knights
        if bb:
            tmg, teg = pst_mg[KNIGHT], pst_eg[KNIGHT]
            while bb:
                sq = (bb & -bb).bit_length() - 1
                bb &= bb - 1
                mg += tmg[sq]
                eg += teg[sq]
                att = KNIGHT_ATT[sq]
                cov |= att
                mob = (att & mob_area).bit_count() - KNIGHT_MOB_BASE
                smg += KNIGHT_MOB_MG * mob
                seg += KNIGHT_MOB_EG * mob
                if att & zone:
                    units += KNIGHT_ATTACK
                if outposts >> sq & 1:
                    smg += OUTPOST_MG
                    seg += OUTPOST_EG

        # Bishops.
        bb = my_bishops
        if bb:
            tmg, teg = pst_mg[BISHOP], pst_eg[BISHOP]
            while bb:
                sq = (bb & -bb).bit_length() - 1
                bb &= bb - 1
                mg += tmg[sq]
                eg += teg[sq]
                att = DIAG_ATT[sq][DIAG_MSK[sq] & occupied]
                cov |= att
                mob = (att & mob_area).bit_count() - BISHOP_MOB_BASE
                smg += BISHOP_MOB_MG * mob
                seg += BISHOP_MOB_EG * mob
                if att & zone:
                    units += BISHOP_ATTACK
                if outposts >> sq & 1:
                    smg += OUTPOST_MG
                    seg += OUTPOST_EG
            if n_bishops >= 2:
                smg += BISHOP_PAIR_MG
                seg += BISHOP_PAIR_EG

        # Rooks: also reward open and half-open files.
        bb = my_rooks
        if bb:
            tmg, teg = pst_mg[ROOK], pst_eg[ROOK]
            while bb:
                sq = (bb & -bb).bit_length() - 1
                bb &= bb - 1
                mg += tmg[sq]
                eg += teg[sq]
                att = RANK_ATT[sq][RANK_MSK[sq] & occupied] | FILE_ATT[sq][FILE_MSK[sq] & occupied]
                cov |= att
                mob = (att & mob_area).bit_count() - ROOK_MOB_BASE
                smg += ROOK_MOB_MG * mob
                seg += ROOK_MOB_EG * mob
                if att & zone:
                    units += ROOK_ATTACK
                file_bb = BB_FILES[sq & 7]
                if not pawns & file_bb:
                    smg += ROOK_OPEN_MG
                    seg += ROOK_OPEN_EG
                elif not my_pawns & file_bb:
                    smg += ROOK_SEMI_OPEN_MG
                    seg += ROOK_SEMI_OPEN_EG

        # Queens.
        bb = my_queens
        if bb:
            tmg, teg = pst_mg[QUEEN], pst_eg[QUEEN]
            while bb:
                sq = (bb & -bb).bit_length() - 1
                bb &= bb - 1
                mg += tmg[sq]
                eg += teg[sq]
                att = (DIAG_ATT[sq][DIAG_MSK[sq] & occupied] | RANK_ATT[sq][RANK_MSK[sq] & occupied]
                       | FILE_ATT[sq][FILE_MSK[sq] & occupied])
                cov |= att
                mob = (att & mob_area).bit_count() - QUEEN_MOB_BASE
                smg += QUEEN_MOB_MG * mob
                seg += QUEEN_MOB_EG * mob
                if att & zone:
                    units += QUEEN_ATTACK

        # Development: knights and bishops still on the back rank (true in Chess960
        # too) and a queen that went out before them.
        home = chess.BB_RANK_1 if color else chess.BB_RANK_8
        idle = ((my_knights | my_bishops) & home).bit_count()
        if idle:
            smg -= UNDEVELOPED_MG * idle
            if my_queens & ~home:
                smg -= EARLY_QUEEN_MG * idle

        # King: table, pawn shield and open files nearby (middlegame only).
        k = kings[color]
        if k is not None:
            mg += pst_mg[KING][k]
            eg += pst_eg[KING][k]
            rank = (k >> 3) if color else 7 - (k >> 3)
            if rank <= 1:
                smg += SHIELD_PAWN * min(3, (my_pawns & SHIELD_MASK[color][k]).bit_count())
            for file_bb in KING_FILES[k]:
                if not my_pawns & file_bb:
                    smg -= KING_OPEN_FILE

        attack_units[color] = units
        # Everything we attack, for the threat terms below.
        cover[color] = (cov | pawn_cover[color]
                        | (chess.BB_KING_ATTACKS[own_king] if own_king is not None else 0))
        if color:
            mg += smg
            eg += seg
        else:
            mg -= smg
            eg -= seg

    # Threats: enemy pieces attacked by our pawns, and enemy pieces we attack that
    # nothing defends. They matter where the search stops: "stand pat" in the
    # quiescence search assumes nothing of ours is about to be lost.
    not_kings = ~board.kings
    for color in (WHITE, BLACK):
        them = board.occupied_co[not color] & not_kings
        n1 = (pawn_cover[color] & them & ~pawns).bit_count()
        n2 = (cover[color] & them & ~cover[not color]).bit_count()
        tmg = THREAT_PAWN_MG * n1 + HANGING_MG * n2
        teg = THREAT_PAWN_EG * n1 + HANGING_EG * n2
        if color:
            mg += tmg
            eg += teg
        else:
            mg -= tmg
            eg -= teg

    # King danger grows faster than linearly with the number of attackers.
    mg += KING_DANGER[min(attack_units[WHITE], 15)] - KING_DANGER[min(attack_units[BLACK], 15)]

    # Blend middlegame and endgame scores by the amount of material left.
    phase = (knights | bishops).bit_count() + 2 * rooks.bit_count() + 4 * queens.bit_count()
    if phase > 24:
        phase = 24
    score = (mg * phase + eg * (24 - phase)) // 24

    # Endgame technique: the side that is clearly ahead drives the enemy king to the
    # edge and brings its own king closer (needed to actually deliver mate).
    diff = mat[WHITE] - mat[BLACK]
    if phase <= 12 and (diff >= 300 or diff <= -300) and kings[0] is not None and kings[1] is not None:
        strong = diff > 0
        weak_king, strong_king = kings[not strong], kings[strong]
        bonus = (MOPUP_EDGE * (6 - CENTRALITY[weak_king])
                 + MOPUP_CLOSE * (7 - chess.square_distance(strong_king, weak_king)))
        score += bonus if strong else -bonus
        # Without pawns, being only a minor piece up is usually not enough to win.
        if not pawns & board.occupied_co[strong] and abs(diff) < 400:
            score = int(score / 4)

    score += TEMPO if board.turn else -TEMPO
    return score if board.turn else -score


def see(board, move):
    """Static exchange evaluation: material won (centipawns) by `move` if both sides
    keep recapturing on its target square with their least valuable piece, each side
    free to stop when continuing would lose. Pieces lined up behind others (x-rays)
    join in as the square clears. Pins are ignored. Only used to order and prune
    captures, never to decide legality."""
    to = move.to_square
    occupied = board.occupied ^ chess.BB_SQUARES[move.from_square]
    if board.is_en_passant(move):
        victim = PAWN
        occupied ^= chess.BB_SQUARES[to ^ 8]          # the pawn taken en passant
    else:
        victim = board.piece_type_at(to) or PAWN
    moving = board.piece_type_at(move.from_square) or PAWN
    if move.promotion:
        moving = move.promotion
    gains = [SIMPLE_VALUE[victim]]
    side = not board.turn
    piece_masks = ((PAWN, board.pawns), (KNIGHT, board.knights), (BISHOP, board.bishops),
                   (ROOK, board.rooks), (QUEEN, board.queens), (KING, board.kings))
    while True:
        attackers = board.attackers_mask(side, to, occupied) & occupied
        if not attackers:
            break
        for pt, mask in piece_masks:                   # least valuable attacker first
            bb = attackers & mask
            if bb:
                break
        if pt == KING and board.attackers_mask(not side, to, occupied) & occupied & ~chess.BB_SQUARES[to]:
            break                                      # the king may not capture into an attack
        gains.append(SEE_VALUE[moving] - gains[-1])     # we take the piece that just captured
        moving = pt
        occupied ^= bb & -bb
        side = not side
    for i in range(len(gains) - 1, 0, -1):             # each side may stop capturing
        gains[i - 1] = -max(-gains[i - 1], gains[i])
    return gains[0]


# ===========================================================================
# 4. Search
# ===========================================================================

class SearchTimeout(Exception):
    """Raised deep inside the search when the time is up."""


EXACT, LOWER, UPPER = 0, 1, 2       # transposition table bound types


def encode_move(move):
    """A move as one small int, so TT entries stay compact."""
    return (move.from_square | (move.to_square << 6) | ((move.promotion or 0) << 12)
            | ((move.drop or 0) << 15))


def score_to_tt(score, ply):
    """Mate scores are stored relative to the node, not the root."""
    if score > MATE_BOUND:
        return score + ply
    if score < -MATE_BOUND:
        return score - ply
    return score


def score_from_tt(score, ply):
    if score > MATE_BOUND:
        return score - ply
    if score < -MATE_BOUND:
        return score + ply
    return score


class Searcher:
    """Holds everything that survives between moves of one game (the TT) and the
    per-search state (node count, deadline, killers, history, repetition table)."""

    def __init__(self):
        self.tt = {}                       # hash(position) -> (depth, flag, score, move code)
        self.eval_cache = {}               # hash(position) -> evaluate(board)
        self.history = [0] * 8192          # [side * 4096 + from * 64 + to] -> score
        self.killers = [[None, None] for _ in range(MAX_PLY + 2)]
        self.repetitions = {}              # position hash -> times on the current game path
        self.nodes = 0
        self.deadline = 0.0
        self.root_color = WHITE
        self.null_ok = True
        self.selective = False             # PVS + pruning on (decided per move)
        self.iter_best = None              # best root move of the current iteration
        self.best_move = None              # best root move of the last finished iteration
        self.info = {}

    # ----- scores of finished games --------------------------------------
    def draw_score(self, board):
        """Draws are slightly bad for us (contempt), so slightly good for the opponent."""
        return -CONTEMPT if board.turn == self.root_color else CONTEMPT

    def terminal_score(self, board, ply):
        """Score a finished game using python-chess's own rules (board.outcome())."""
        outcome = board.outcome()
        if outcome is None:
            return None
        if outcome.winner is None:
            return self.draw_score(board)
        return MATE - ply if outcome.winner == board.turn else -(MATE - ply)

    def is_draw(self, board, key):
        """Draws that python-chess's outcome() does not report on its own:
        repetitions (any repeat counts inside the search), the 50-move rule and the
        200-ply competition limit. Insufficient material is checked too, but only
        when few pieces are left (the check is not free)."""
        if self.repetitions.get(key):
            return True
        if board.halfmove_clock >= 100 and board.is_fifty_moves():
            return True
        if board.ply() >= GAME_PLY_LIMIT:
            return True
        return popcount(board.occupied) <= 5 and board.is_insufficient_material()

    def evaluate(self, board, key):
        """evaluate(board), remembered by position: captures reached in different
        orders often lead to the same position."""
        score = self.eval_cache.get(key)
        if score is None:
            score = evaluate(board)
            if len(self.eval_cache) < EVAL_CACHE_MAX:     # emptied in prepare() when full
                self.eval_cache[key] = score
        return score

    # ----- move ordering -------------------------------------------------
    def order_moves(self, board, moves, tt_move, ply):
        """Sort moves best-first. Returns a list of (move, is_quiet)."""
        killer1, killer2 = self.killers[ply]
        history = self.history
        side = 4096 if board.turn else 0
        tt_to = (tt_move >> 6) & 63
        piece_type_at, is_capture = board.piece_type_at, board.is_capture
        scored = []
        for i, m in enumerate(moves):
            quiet = False
            if tt_move and m.to_square == tt_to and encode_move(m) == tt_move:
                s = 1 << 30
                quiet = not m.promotion and not is_capture(m)
            elif is_capture(m):
                victim = piece_type_at(m.to_square) or PAWN       # en passant: no piece on to_square
                attacker = piece_type_at(m.from_square) or PAWN
                if SIMPLE_VALUE[attacker] > SIMPLE_VALUE[victim] and (gain := see(board, m)) < 0:
                    s = -500_000 + gain                            # losing capture: after quiet moves
                else:
                    s = 1_000_000 + 16 * ORDER_VALUE[victim] - ORDER_VALUE[attacker]
                if m.promotion:
                    s += 100
            elif m.promotion:
                s = 900_000 if m.promotion == QUEEN else -1_000_000
            elif m == killer1:
                s = 800_000
                quiet = True
            elif m == killer2:
                s = 790_000
                quiet = True
            else:
                s = history[side + (m.from_square << 6) + m.to_square]
                quiet = True
            scored.append((s, i, m, quiet))
        scored.sort(reverse=True)
        return [(m, q) for _, _, m, q in scored]

    def moves_in_order(self, board, tt_move, ply):
        """Yield (move, is_quiet) best-first. The TT move is tried before the other
        moves are even generated: it often causes a cutoff on its own, which saves
        generating and sorting all the rest."""
        tried = None
        if tt_move:
            promotion, drop = (tt_move >> 12) & 7, (tt_move >> 15) & 7
            move = chess.Move(tt_move & 63, (tt_move >> 6) & 63, promotion or None, drop or None)
            if board.is_legal(move):                    # (a hash collision could give any move)
                tried = move
                yield move, not promotion and not board.is_capture(move)
        for move, quiet in self.order_moves(board, list(board.generate_legal_moves()), 0, ply):
            if tried is None or move != tried:
                yield move, quiet

    def update_quiet_cutoff(self, board, move, depth, ply):
        """A quiet move caused a beta cutoff: remember it as a killer and in history."""
        killers = self.killers[ply]
        if killers[0] != move:
            killers[1] = killers[0]
            killers[0] = move
        idx = (4096 if board.turn else 0) + (move.from_square << 6) + move.to_square
        self.history[idx] += depth * depth
        if self.history[idx] > 400_000:
            self.history = [h >> 1 for h in self.history]

    # ----- alpha-beta ----------------------------------------------------
    def negamax(self, board, depth, alpha, beta, ply, allow_null=True):
        """Score of the position for the side to move, searched `depth` plies deep."""
        self.nodes += 1
        if not self.nodes & TIME_CHECK_MASK and _now() > self.deadline:
            raise SearchTimeout

        key = hash(board._transposition_key())
        if ply:
            if board.is_variant_end():                   # game won/lost/drawn by variant rules
                return self.terminal_score(board, ply)
            if self.is_draw(board, key):
                return self.draw_score(board)
            # Mate distance pruning: a mate found deeper can't beat one found already.
            alpha = max(alpha, -MATE + ply)
            beta = min(beta, MATE - ply - 1)
            if alpha >= beta:
                return alpha

        in_check = board.is_check()
        if in_check and USE_CHECK_EXT and ply < MAX_PLY // 2:
            depth += 1
        if depth <= 0:
            return self.quiesce(board, alpha, beta, ply, 0)
        if ply >= MAX_PLY:
            return evaluate(board)

        pv_node = beta - alpha > 1
        tt_move = 0
        entry = self.tt.get(key)
        if entry is not None:
            e_depth, e_flag, e_score, tt_move = entry
            if ply and e_depth >= depth and not (self.selective and pv_node):
                s = score_from_tt(e_score, ply)
                if e_flag == EXACT or (e_flag == LOWER and s >= beta) or (e_flag == UPPER and s <= alpha):
                    return s

        # Pruning that is only safe away from the principal variation (null-window
        # nodes, which PVS creates) and when not in check. All of it is based on the
        # static evaluation of this position.
        static_eval = None
        if ply and not pv_node and not in_check and self.selective:
            static_eval = self.evaluate(board, key)
            # Reverse futility: far above beta near the leaves -> assume a cutoff.
            if depth <= 3 and -MATE_BOUND < beta < MATE_BOUND and static_eval - RFP_MARGIN * depth >= beta:
                return static_eval

        # Null-move pruning: if passing still fails high, a real move will too.
        if (allow_null and self.null_ok and static_eval is not None
                and depth >= 3 and static_eval >= beta
                and (board.knights | board.bishops | board.rooks | board.queens) & board.occupied_co[board.turn]):
            reduction = 2 + depth // 4
            board.push(chess.Move.null())
            score = -self.negamax(board, depth - 1 - reduction, -beta, -beta + 1, ply + 1, False)
            board.pop()
            if score >= beta:
                return beta if score > MATE_BOUND else score

        # Futility pruning: near the leaves, quiet moves can't lift a position that is
        # far below alpha; only captures, promotions and checks are searched.
        futile = (static_eval is not None and depth <= 2
                  and -MATE_BOUND < alpha < MATE_BOUND and static_eval + FUTILITY_MARGIN[depth] <= alpha)

        alpha_orig = alpha
        best_score, best_move = -INF, None
        self.repetitions[key] = self.repetitions.get(key, 0) + 1
        i = -1
        for i, (move, quiet) in enumerate(self.moves_in_order(board, tt_move, ply)):
            board.push(move)
            if futile and quiet and i and not board.is_check():
                board.pop()
                if static_eval > best_score:                 # a pruned move counts as "about eval"
                    best_score = static_eval
                continue
            if i == 0:
                score = -self.negamax(board, depth - 1, -beta, -alpha, ply + 1)
            else:
                reduction = 0
                if self.selective and quiet and depth >= 3 and i >= 3 and not in_check and not board.is_check():
                    reduction = min(1 if i < 8 else 2, depth - 2)
                if self.selective:                  # PVS: null window first
                    score = -self.negamax(board, depth - 1 - reduction, -alpha - 1, -alpha, ply + 1)
                    if score > alpha and (reduction or score < beta):
                        score = -self.negamax(board, depth - 1, -beta, -alpha, ply + 1)
                else:
                    score = -self.negamax(board, depth - 1 - reduction, -beta, -alpha, ply + 1)
                    if reduction and score > alpha:
                        score = -self.negamax(board, depth - 1, -beta, -alpha, ply + 1)
            board.pop()

            if score > best_score:
                best_score, best_move = score, move
                if score > alpha:
                    if ply == 0:
                        self.iter_best = move
                    alpha = score
                    if alpha >= beta:
                        if quiet:
                            self.update_quiet_cutoff(board, move, depth, ply)
                        break
        self.repetitions[key] -= 1
        if i < 0:                                        # no legal move: checkmate or stalemate
            s = self.terminal_score(board, ply)
            return self.draw_score(board) if s is None else s

        flag = UPPER if best_score <= alpha_orig else (LOWER if best_score >= beta else EXACT)
        tt = self.tt
        if len(tt) < TT_MAX_ENTRIES or key in tt:
            tt[key] = (depth, flag, score_to_tt(best_score, ply), encode_move(best_move))
        return best_score

    def quiesce(self, board, alpha, beta, ply, qdepth):
        """Search only captures and queen promotions (all moves when in check) until
        the position is quiet, so the evaluation is never taken in the middle of an
        exchange."""
        self.nodes += 1
        if not self.nodes & TIME_CHECK_MASK and _now() > self.deadline:
            raise SearchTimeout
        if board.is_variant_end():
            return self.terminal_score(board, ply)
        key = hash(board._transposition_key())
        if ply >= MAX_PLY:
            return self.evaluate(board, key)
        # The TT answers here too: capture sequences repeat a lot between iterations.
        alpha_orig = alpha
        entry = self.tt.get(key)
        if entry is not None:                            # any stored depth is enough here
            e_flag, s = entry[1], score_from_tt(entry[2], ply)
            if e_flag == EXACT or (e_flag == LOWER and s >= beta) or (e_flag == UPPER and s <= alpha):
                return s

        if board.is_check():
            moves = list(board.generate_legal_moves())
            if not moves:
                s = self.terminal_score(board, ply)
                return self.draw_score(board) if s is None else s
            if qdepth >= 6:                              # keep check sequences finite
                return self.evaluate(board, key)
            best = -INF
            stand_pat = None
        else:
            stand_pat = self.evaluate(board, key)
            if stand_pat >= beta:
                return stand_pat
            if stand_pat + 1100 < alpha:                 # even winning a queen won't help
                return stand_pat
            if stand_pat > alpha:
                alpha = stand_pat
            best = stand_pat
            moves = list(board.generate_legal_captures())
            # Quiet queen promotions, only when a pawn stands on its 7th rank.
            own_pawns = board.pawns & board.occupied_co[board.turn] & (chess.BB_RANK_7 if board.turn else chess.BB_RANK_2)
            if own_pawns:
                moves += [m for m in board.generate_legal_moves(own_pawns, chess.BB_BACKRANKS & ~board.occupied)
                          if m.promotion == QUEEN]

        piece_type_at, is_capture = board.piece_type_at, board.is_capture
        scored = []
        for i, m in enumerate(moves):
            if is_capture(m):
                victim = piece_type_at(m.to_square) or PAWN
                attacker = piece_type_at(m.from_square) or PAWN
                if stand_pat is not None and not m.promotion:
                    # Delta pruning: skip captures that can't lift the score to alpha.
                    if stand_pat + SIMPLE_VALUE[victim] + 150 < alpha:
                        continue
                    # Losing capture (e.g. QxP with the pawn protected): skip it.
                    if SIMPLE_VALUE[attacker] > SIMPLE_VALUE[victim] + 50 and see(board, m) < 0:
                        continue
                s = 16 * ORDER_VALUE[victim] - ORDER_VALUE[attacker]
            elif m.promotion:
                s = 150 if m.promotion == QUEEN else -200
            else:
                s = -100
            scored.append((s, i, m))
        scored.sort(reverse=True)

        for _, _, move in scored:
            board.push(move)
            score = -self.quiesce(board, -beta, -alpha, ply + 1, qdepth + 1)
            board.pop()
            if score > best:
                best = score
                if score > alpha:
                    alpha = score
                    if alpha >= beta:
                        break
        if key not in self.tt and len(self.tt) < TT_MAX_ENTRIES:   # never replace a deeper entry
            flag = UPPER if best <= alpha_orig else (LOWER if best >= beta else EXACT)
            self.tt[key] = (0, flag, score_to_tt(best, ply), 0)
        return best

    # ----- iterative deepening --------------------------------------------
    def prepare(self, board):
        """Per-move set-up: repetition table from the game history, fresh killers,
        aged history scores, and a TT clear if it is nearly full."""
        # Big clears happen here, before the search, so their time comes out of the
        # search budget instead of overrunning it.
        if len(self.tt) >= TT_MAX_ENTRIES:
            self.tt.clear()
        if len(self.eval_cache) >= EVAL_CACHE_MAX:
            self.eval_cache.clear()
        self.repetitions = {}
        popped = []
        for _ in range(min(board.halfmove_clock, len(board.move_stack))):
            popped.append(board.pop())
            k = hash(board._transposition_key())
            self.repetitions[k] = self.repetitions.get(k, 0) + 1
        for m in reversed(popped):
            board.push(m)
        self.killers = [[None, None] for _ in range(MAX_PLY + 2)]
        self.history = [h >> 2 for h in self.history]
        self.root_color = board.turn
        self.null_ok = type(board) is chess.Board        # null moves only under standard rules
        self.nodes = 0

    def think(self, board, time_limit, max_depth=MAX_DEPTH, start=None, hard=HARD_FRACTION, soft=SOFT_FRACTION):
        """Iterative deepening: search depth 1, 2, 3, ... and keep the best move of the
        last finished depth. A deeper search that runs out of time is thrown away,
        except for a root move it had already proven better."""
        start = _now() if start is None else start
        self.deadline = start + time_limit * hard
        soft_deadline = start + time_limit * soft
        root_len = len(board.move_stack)
        self.prepare(board)
        self.selective = time_limit >= SELECTIVE_MIN_TIME

        moves = list(board.legal_moves)
        self.best_move = self.order_moves(board, moves, 0, 0)[0][0]   # fallback before depth 1
        score, depth_done = 0, 0
        for depth in range(1, max_depth + 1):
            self.iter_best = None
            try:
                if depth >= 4 and abs(score) < MATE_BOUND:
                    # Aspiration window: the score rarely changes much between depths, so
                    # search a narrow window around it first (far more cutoffs); if the
                    # result falls outside, widen the window and search again.
                    window = ASPIRATION_WINDOW
                    while True:
                        alpha, beta = score - window, score + window
                        s = self.negamax(board, depth, alpha, beta, 0)
                        if alpha < s < beta or window > 1000:
                            break
                        window *= 4
                    if not alpha < s < beta:
                        s = self.negamax(board, depth, -INF, INF, 0)
                else:
                    s = self.negamax(board, depth, -INF, INF, 0)
            except SearchTimeout:
                while len(board.move_stack) > root_len:    # undo the moves of the aborted line
                    board.pop()
                if self.iter_best is not None:
                    self.best_move = self.iter_best
                break
            score, depth_done = s, depth
            if self.iter_best is not None:
                self.best_move = self.iter_best
            if abs(score) > MATE_BOUND and MATE - abs(score) <= depth:
                break                                      # forced mate fully seen
            if _now() >= soft_deadline:
                break

        elapsed = _now() - start
        self.info = {"depth": depth_done, "score": score, "nodes": self.nodes,
                     "time": elapsed, "nps": int(self.nodes / elapsed) if elapsed > 0 else 0,
                     "tt": len(self.tt)}
        return self.best_move


# ===========================================================================
# 5. Entry point called by the arena
# ===========================================================================

_SEARCHER = Searcher()

# Python's cyclic garbage collector is switched off for the whole game: a collection
# can take ~10 ms and could fire at any moment, even after get_move has returned but
# before the referee has our answer. The bot creates no reference cycles (measured),
# so plain reference counting frees everything; GC_EVERY moves we still collect once,
# at the start of a move, where the time is part of the move's budget.
GC_EVERY = 25
gc.disable()
_moves_played = 0
_lateness = []                                     # recent (finish - planned hard stop), seconds


def get_move(board: chess.Board, time_limit: float) -> chess.Move:
    start = _now()
    legal = list(board.legal_moves)
    if not legal:                                  # never happens: the referee ends the game first
        return chess.Move.null()
    if len(legal) == 1:
        return legal[0]

    global _moves_played
    _moves_played += 1
    gc.disable()                                   # (in case something switched it back on)
    if _moves_played % GC_EVERY == 0:
        gc.collect()

    root_len = len(board.move_stack)
    move = _SEARCHER.best_move = None
    # Overload guard: shrink the budget by recent lateness beyond the normal slack.
    cut = LATE_FACTOR * max(0.0, max(_lateness, default=0.0) - LATE_SLACK) / time_limit
    hard = max(MIN_HARD_FRACTION, HARD_FRACTION - cut)
    soft = max(MIN_HARD_FRACTION - 0.07, SOFT_FRACTION - cut)
    try:
        move = _SEARCHER.think(board, time_limit, start=start, hard=hard, soft=soft)
    except Exception as exc:                       # safety net: never crash, never lose on time
        _SEARCHER.info = {"error": repr(exc)}
        move = _SEARCHER.best_move
        try:
            while len(board.move_stack) > root_len:
                board.pop()
        except Exception:
            pass
    if move not in legal:
        move = legal[0]
    _lateness.append(_now() - (start + time_limit * hard))
    if len(_lateness) > LATE_MEMORY:
        del _lateness[0]
    return move
