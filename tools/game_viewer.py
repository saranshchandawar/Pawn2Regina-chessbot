#!/usr/bin/env python3
"""
Game viewer for a ladder run (development tool): one self-contained HTML page to watch
every game, filter by level / result / colour, and see our move times. With --analyse,
Stockfish evaluates every position (development only, nothing goes into the bot), and
the page adds an evaluation graph and marks our mistakes (?) and blunders (??) with
the move Stockfish preferred.

  python tools/game_viewer.py results/base                 # rebuild results/base/viewer.html
  python tools/game_viewer.py results/base --analyse       # + Stockfish verdicts (cached)
  python tools/game_viewer.py results/base --analyse --depth 14 --jobs 12

A mistake is a move that lowers our expected score (win probability from Stockfish's
evaluation, as on lichess) by 12 points or more, a blunder by 25 or more.
"""

import argparse
import json
import math
import os
import sys
from collections import Counter
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path

import chess
import chess.pgn

KIT = Path(__file__).resolve().parent.parent
DEFAULT_SF = Path("C:/chess_quant/stockfish_dl/stockfish/stockfish-windows-x86-64-universal.exe")
MISTAKE, BLUNDER = 0.12, 0.25


def win_prob(cp):
    """Expected score for the side whose evaluation this is (lichess's formula)."""
    return 1 / (1 + math.exp(-0.00368208 * max(-2000, min(2000, cp))))


def read_games(run):
    records = [json.loads(l) for l in open(run / "games.jsonl", encoding="utf-8")]
    games = []
    with open(run / "games.pgn", encoding="utf-8") as f:
        while (g := chess.pgn.read_game(f)) is not None:
            games.append(g)
    return records, games


# ----------------------------------------------------------------- Stockfish analysis
def analyse_game(task):
    import chess.engine
    idx, pgn_text, depth, sf = task
    import io
    game = chess.pgn.read_game(io.StringIO(pgn_text))
    engine = chess.engine.SimpleEngine.popen_uci(sf)
    engine.configure({"Threads": 1, "Hash": 32})
    board = game.board()
    out = []
    moves = list(game.mainline_moves())
    try:
        for i in range(len(moves) + 1):
            outcome = board.outcome(claim_draw=True)
            if outcome is not None:
                ev = 0 if outcome.winner is None else (10000 if outcome.winner else -10000)
                out.append({"ev": ev})
            else:
                info = engine.analyse(board, chess.engine.Limit(depth=depth, time=0.5))
                ev = info["score"].white().score(mate_score=10000)
                best = info["pv"][0] if info.get("pv") else None
                entry = {"ev": ev}
                if best is not None:
                    entry["best"] = board.san(best)
                    entry["tactical"] = board.is_capture(best) or board.gives_check(best)
                out.append(entry)
            if i < len(moves):
                board.push(moves[i])
    finally:
        engine.quit()
    return idx, out


def run_analysis(run, records, games, depth, jobs, sf):
    cache_path = run / "analysis.json"
    cache = json.loads(cache_path.read_text(encoding="utf-8")) if cache_path.exists() else {}
    todo = [(r["idx"], str(games[r["idx"]]), depth, sf) for r in records if str(r["idx"]) not in cache]
    print(f"Analysing {len(todo)} games with Stockfish (depth {depth}, {jobs} parallel; "
          f"{len(cache)} already cached)", flush=True)
    with ProcessPoolExecutor(max_workers=jobs) as pool:
        for i, f in enumerate(as_completed([pool.submit(analyse_game, t) for t in todo]), 1):
            idx, out = f.result()
            cache[str(idx)] = out
            if i % 20 == 0 or i == len(todo):
                print(f"  {i}/{len(todo)}", flush=True)
                cache_path.write_text(json.dumps(cache), encoding="utf-8")
    cache_path.write_text(json.dumps(cache), encoding="utf-8")
    return cache


# ----------------------------------------------------------------- page data
def game_data(rec, game, analysis):
    us = chess.WHITE if rec["a_white"] else chess.BLACK
    board = game.board()
    times = iter(rec.get("times_a", []))
    an = analysis.get(str(rec["idx"])) if analysis else None
    frames = [{"fen": board.fen(), "san": None, "from": None, "to": None, "check": None}]
    if an:
        frames[0]["ev"] = an[0]["ev"]
    marks = Counter()
    for i, move in enumerate(game.mainline_moves()):
        ours = board.turn == us
        phase = ("opening" if board.ply() < 24 else
                 "endgame" if len(board.piece_map()) <= 12 else "middlegame")
        san = board.san(move)
        board.push(move)
        fr = {"fen": board.fen(), "san": san, "from": move.from_square, "to": move.to_square,
              "check": board.king(board.turn) if board.is_check() else None, "ours": ours}
        if ours:
            t = next(times, None)
            fr["t"] = None if t is None else round(1000 * t)
        if an and i + 1 < len(an):
            fr["ev"] = an[i + 1]["ev"]
            if ours:
                sign = 1 if us == chess.WHITE else -1
                before, after = sign * an[i]["ev"], sign * an[i + 1]["ev"]
                drop = win_prob(before) - win_prob(after)
                fr["best"] = an[i].get("best")
                if fr["best"] != san and drop >= MISTAKE:
                    kind = "??" if drop >= BLUNDER else "?"
                    fr["mark"] = kind
                    fr["drop"] = round(100 * drop)
                    fr["evb"], fr["eva"] = before, after
                    fr["why"] = "tactical" if an[i + 1].get("tactical") else "positional"
                    marks[kind] += 1
                    marks[f"{kind} {phase}"] += 1
                    marks[f"{kind} {fr['why']}"] += 1
        frames.append(fr)
    return {"idx": rec["idx"], "level": rec["level"], "opp": rec["opp"], "pid": rec["pid"],
            "us": "w" if us == chess.WHITE else "b", "result": rec["result"], "score": rec["score"],
            "reason": rec["reason"], "plies": rec["plies"], "frames": frames,
            "blunders": marks["??"], "mistakes": marks["?"]}, marks


def build_viewer(run, analysis=None):
    run = Path(run)
    records, games = read_games(run)
    if analysis is None and (run / "analysis.json").exists():
        analysis = json.loads((run / "analysis.json").read_text(encoding="utf-8"))
    summary = json.loads((run / "summary.json").read_text(encoding="utf-8"))
    data, totals = [], Counter()
    for rec in records:
        g, marks = game_data(rec, games[rec["idx"]], analysis)
        data.append(g)
        totals.update(marks)
    page = (PAGE.replace("__GAMES__", json.dumps(data, separators=(",", ":")))
                .replace("__SUMMARY__", json.dumps(summary))
                .replace("__MARKS__", json.dumps(dict(totals)))
                .replace("__ANALYSED__", "true" if analysis else "false"))
    out = run / "viewer.html"
    out.write_text(page, encoding="utf-8")
    return out


PAGE = r"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Ladder games</title>
<style>
  :root { --bg:#f6f5f2; --panel:#fff; --ink:#1f2328; --muted:#6a6f76; --line:#e3e1dc;
          --light:#ece6d6; --dark:#a88a64; --hl:rgba(246,206,72,.55); --chk:rgba(214,64,52,.75);
          --accent:#2f6f4e; --win:#2f6f4e; --loss:#b3402f; --draw:#8a7a3c; --blunder:#c0392b; --mistake:#d68910; }
  * { box-sizing:border-box; }
  body { margin:0; background:var(--bg); color:var(--ink);
         font:14px/1.45 system-ui,-apple-system,"Segoe UI",Roboto,sans-serif; }
  .wrap { max-width:1400px; margin:0 auto; padding:18px 18px 40px; }
  h1 { font-size:20px; margin:0 0 2px; } .sub { color:var(--muted); margin:0 0 14px; }
  table.stats { border-collapse:collapse; background:var(--panel); border:1px solid var(--line);
                border-radius:8px; overflow:hidden; margin-bottom:8px; font-variant-numeric:tabular-nums; }
  .stats th, .stats td { padding:5px 12px; text-align:right; border-bottom:1px solid var(--line); }
  .stats th:first-child, .stats td:first-child, .stats td:nth-child(2), .stats th:nth-child(2) { text-align:left; }
  .stats tr:last-child td { border-bottom:0; font-weight:600; }
  .stats tbody tr { cursor:pointer; } .stats tbody tr:hover { background:#f1efe9; }
  .marks { color:var(--muted); margin:0 0 14px; }
  .main { display:grid; grid-template-columns:300px minmax(0,560px) minmax(0,1fr); gap:18px; align-items:start; }
  @media (max-width:1100px){ .main { grid-template-columns:1fr; } }
  .panel { background:var(--panel); border:1px solid var(--line); border-radius:10px; padding:12px 14px; }
  .filters { display:flex; flex-wrap:wrap; gap:6px; margin-bottom:8px; }
  .filters select, .filters label { font:inherit; }
  .list { max-height:640px; overflow:auto; margin:0 -6px; }
  .row { display:grid; grid-template-columns:34px 1fr auto; gap:6px; align-items:center; padding:5px 6px;
         border-radius:6px; cursor:pointer; }
  .row:hover { background:#f1efe9; } .row.on { background:#e4efe8; box-shadow:0 0 0 1px var(--accent) inset; }
  .row small { color:var(--muted); display:block; }
  .res { font-weight:700; text-align:center; border-radius:4px; color:#fff; padding:1px 0; }
  .res.W { background:var(--win); } .res.L { background:var(--loss); } .res.D { background:var(--draw); }
  .bl { color:var(--blunder); font-weight:600; font-size:12px; }
  .player { display:flex; justify-content:space-between; padding:5px 2px; font-weight:600; }
  .player .tag { font-weight:500; color:var(--muted); font-size:13px; }
  .board { display:grid; grid-template-columns:repeat(8,1fr); aspect-ratio:1; width:100%;
           border-radius:6px; overflow:hidden; box-shadow:0 1px 3px rgba(0,0,0,.12); }
  .sq { position:relative; display:flex; align-items:center; justify-content:center; user-select:none; }
  .sq.l { background:var(--light); } .sq.d { background:var(--dark); }
  .sq.hl::after { content:""; position:absolute; inset:0; background:var(--hl); }
  .sq.chk::after { content:""; position:absolute; inset:0; background:radial-gradient(var(--chk), transparent 70%); }
  .pc { position:relative; z-index:1; font-size:min(7vw,52px); line-height:1; }
  .pc.w { color:#fff; text-shadow:0 0 2px #000,0 0 1px #000,0 1px 2px rgba(0,0,0,.6); }
  .pc.b { color:#111; text-shadow:0 1px 1px rgba(255,255,255,.35); }
  .coord { position:absolute; font-size:10px; color:rgba(0,0,0,.45); }
  .coord.f { right:3px; bottom:1px; } .coord.r { left:3px; top:1px; }
  .controls { display:flex; gap:6px; align-items:center; margin-top:10px; flex-wrap:wrap; }
  button.c { border:1px solid var(--line); background:var(--panel); border-radius:8px; padding:6px 11px;
             font:inherit; cursor:pointer; color:inherit; }
  button.c.play { background:var(--accent); color:#fff; border-color:var(--accent); min-width:78px; }
  .speed { margin-left:auto; color:var(--muted); font-size:13px; }
  svg.graph { width:100%; height:110px; display:block; margin-top:10px; background:var(--panel);
              border:1px solid var(--line); border-radius:8px; cursor:pointer; }
  .result { font-size:17px; font-weight:700; } .reason { color:var(--muted); margin-bottom:8px; }
  .verdict { border-radius:8px; padding:8px 10px; margin-bottom:10px; background:#f4f2ec; min-height:20px; }
  .verdict.b { background:#fbe9e7; } .verdict.m { background:#fdf2e0; }
  .moves { display:grid; grid-template-columns:34px 1fr 1fr; gap:2px 6px; max-height:470px; overflow:auto;
           font-variant-numeric:tabular-nums; }
  .moves .n { color:var(--muted); text-align:right; padding:2px 0; }
  .moves .m { padding:2px 6px; border-radius:4px; cursor:pointer; display:flex; justify-content:space-between; gap:4px; }
  .moves .m .t { color:var(--muted); font-size:11px; }
  .moves .m.mk-b { color:var(--blunder); font-weight:700; } .moves .m.mk-m { color:var(--mistake); font-weight:700; }
  .moves .m.on { background:var(--accent); color:#fff; } .moves .m.on .t { color:#dfe; }
  .tools { display:flex; gap:6px; margin-top:10px; flex-wrap:wrap; }
  .tools a, .tools button { font:inherit; font-size:13px; }
  .hint { color:var(--muted); font-size:12px; margin-top:8px; }
</style></head>
<body><div class="wrap">
  <h1 id="title"></h1><p class="sub" id="sub"></p>
  <table class="stats" id="stats"></table>
  <p class="marks" id="marks"></p>
  <div class="main">
    <div class="panel">
      <div class="filters">
        <select id="fLevel"></select>
        <select id="fRes"><option value="">all results</option><option value="L">losses</option>
          <option value="D">draws</option><option value="W">wins</option></select>
        <select id="fCol"><option value="">both colours</option><option value="w">we are White</option>
          <option value="b">we are Black</option></select>
        <select id="fSort"><option value="idx">by level</option><option value="bl">most blunders</option>
          <option value="len">longest</option></select>
      </div>
      <div class="list" id="list"></div>
    </div>
    <div>
      <div class="player" id="top"></div>
      <div class="board" id="board"></div>
      <div class="player" id="bottom"></div>
      <div class="controls">
        <button class="c" id="first" title="First (Home)">&#x23EE;</button>
        <button class="c" id="prev" title="Previous (Left)">&#x25C0;</button>
        <button class="c play" id="play" title="Play (Space)">Play</button>
        <button class="c" id="next" title="Next (Right)">&#x25B6;</button>
        <button class="c" id="last" title="Last (End)">&#x23ED;</button>
        <button class="c" id="nextMark" title="Next of our mistakes (N)">next ?</button>
        <label class="speed">Speed <select id="speed"><option value="1500">slow</option>
          <option value="700" selected>normal</option><option value="250">fast</option></select></label>
      </div>
      <svg class="graph" id="graph" preserveAspectRatio="none"></svg>
    </div>
    <div class="panel">
      <div class="result" id="result"></div>
      <div class="reason" id="reason"></div>
      <div class="verdict" id="verdict"></div>
      <div class="moves" id="moves"></div>
      <div class="tools">
        <button class="c" id="copy">Copy FEN</button>
        <a class="c" id="lichess" target="_blank" rel="noopener">Open position on lichess</a>
      </div>
      <p class="hint">Keys: Left / Right step, Space play, N next mistake. Grey numbers: our think time (ms)
        as measured by the referee.</p>
    </div>
  </div>
</div>
<script>
const GAMES = __GAMES__, SUMMARY = __SUMMARY__, MARKS = __MARKS__, ANALYSED = __ANALYSED__;
const GLYPH = {K:"♚",Q:"♛",R:"♜",B:"♝",N:"♞",P:"♟"};
const $ = id => document.getElementById(id);
const opp = o => o.startsWith("sf") ? "Stockfish " + o.slice(2) : o;
const res = g => g.score === 1 ? "W" : g.score === 0 ? "L" : "D";
let shown = [], g = null, ply = 0, timer = null;

function header() {
  $("title").textContent = `Ladder run "${SUMMARY.name}"`;
  const t = SUMMARY.timing || {};
  $("sub").textContent = `${SUMMARY.bot.split(/[\\/]/).slice(-2).join("/")} (sha ${SUMMARY.sha}, ` +
    `${(SUMMARY.size / 1024).toFixed(1)} KiB) · ${SUMMARY.time}s per move · seed ${SUMMARY.seed} · ` +
    (t.max ? `slowest move ${Math.round(1000 * t.max)} ms of ${Math.round(1000 * t.allowance)} allowed · ` : "") +
    `failures ${SUMMARY.failures}`;
  let h = "<thead><tr><th>Level</th><th>Stand-in</th><th>Games</th><th>W-D-L</th><th>Score</th>" +
          "<th>Round 1 points</th>" + (ANALYSED ? "<th>?? per game</th>" : "") + "</tr></thead><tbody>";
  for (const [lv, s] of Object.entries(SUMMARY.levels)) {
    const gs = GAMES.filter(x => x.level == lv);
    const bl = gs.reduce((a, x) => a + x.blunders, 0) / Math.max(1, gs.length);
    h += `<tr data-l="${lv}"><td>${lv}</td><td>${opp(s.opp)}</td><td>${s.n}</td><td>${s.w}-${s.d}-${s.l}</td>` +
         `<td>${(100 * s.score).toFixed(1)}%</td><td>${s.points.toFixed(1)} / ${s.max_points}</td>` +
         (ANALYSED ? `<td>${bl.toFixed(2)}</td>` : "") + "</tr>";
  }
  h += `<tr><td colspan="5">Expected Round 1 total (± 95%)</td><td>${SUMMARY.points.toFixed(1)} ± ` +
       `${SUMMARY.points_ci.toFixed(1)} / ${SUMMARY.max_points}</td>${ANALYSED ? "<td></td>" : ""}</tr></tbody>`;
  $("stats").innerHTML = h;
  document.querySelectorAll(".stats tbody tr[data-l]").forEach(tr =>
    tr.onclick = () => { $("fLevel").value = tr.dataset.l; list(); });
  if (ANALYSED) {
    const m = k => MARKS[k] || 0;
    $("marks").textContent = `Stockfish verdicts on our moves: ${m("??")} blunders (` +
      `opening ${m("?? opening")}, middlegame ${m("?? middlegame")}, endgame ${m("?? endgame")}; ` +
      `tactical ${m("?? tactical")}, positional ${m("?? positional")}) and ${m("?")} mistakes.`;
  } else $("marks").textContent = "No Stockfish analysis yet: run tools/game_viewer.py RUN --analyse to mark our mistakes.";
  const lv = $("fLevel");
  lv.innerHTML = `<option value="">all levels</option>` +
    Object.keys(SUMMARY.levels).map(l => `<option value="${l}">level ${l}</option>`).join("");
}

function list() {
  const L = $("fLevel").value, R = $("fRes").value, C = $("fCol").value, S = $("fSort").value;
  shown = GAMES.filter(x => (!L || x.level == L) && (!R || res(x) === R) && (!C || x.us === C));
  if (S === "bl") shown.sort((a, b) => b.blunders - a.blunders || a.idx - b.idx);
  else if (S === "len") shown.sort((a, b) => b.plies - a.plies);
  else shown.sort((a, b) => a.idx - b.idx);
  const el = $("list"); el.innerHTML = "";
  for (const x of shown) {
    const d = document.createElement("div");
    d.className = "row" + (g && x.idx === g.idx ? " on" : "");
    d.innerHTML = `<span class="res ${res(x)}">${res(x)}</span><span>L${x.level} vs ${opp(x.opp)}` +
      `<small>pos ${x.pid} · we ${x.us === "w" ? "White" : "Black"} · ${x.reason} · ${x.plies} plies</small></span>` +
      `<span class="bl">${x.blunders ? x.blunders + "??" : ""}</span>`;
    d.onclick = () => select(x);
    el.appendChild(d);
  }
  if (shown.length && (!g || !shown.includes(g))) select(shown[0]);
}

function select(x) {
  stop(); g = x; ply = 0;
  document.querySelectorAll(".row").forEach((r, i) => r.classList.toggle("on", shown[i] === x));
  moves(); graph(); draw();
}

function parse(fen) {
  const sq = new Array(64).fill(null); let r = 7, f = 0;
  for (const ch of fen.split(" ")[0]) {
    if (ch === "/") { r--; f = 0; } else if (/\d/.test(ch)) f += +ch; else { sq[r * 8 + f] = ch; f++; }
  }
  return sq;
}
const fmt = cp => Math.abs(cp) >= 9000 ? (cp > 0 ? "mate" : "-mate") : (cp > 0 ? "+" : "") + (cp / 100).toFixed(1);

function draw() {
  const fr = g.frames[ply], sq = parse(fr.fen), flip = g.us === "b";
  const b = $("board"); b.innerHTML = "";
  for (let row = 0; row < 8; row++) for (let col = 0; col < 8; col++) {
    const r = flip ? row : 7 - row, f = flip ? 7 - col : col, s = r * 8 + f;
    const d = document.createElement("div");
    d.className = "sq " + ((r + f) % 2 ? "l" : "d");
    if (s === fr.from || s === fr.to) d.classList.add("hl");
    if (fr.check !== null && fr.check !== undefined && s === fr.check) d.classList.add("chk");
    const p = sq[s];
    if (p) { const e = document.createElement("span"); e.className = "pc " + (p === p.toUpperCase() ? "w" : "b");
      e.textContent = GLYPH[p.toUpperCase()]; d.appendChild(e); }
    if (row === 7) { const c = document.createElement("span"); c.className = "coord f"; c.textContent = "abcdefgh"[f]; d.appendChild(c); }
    if (col === 0) { const c = document.createElement("span"); c.className = "coord r"; c.textContent = r + 1; d.appendChild(c); }
    b.appendChild(d);
  }
  const us = "Our bot", them = `${opp(g.opp)} (level ${g.level})`;
  const W = g.us === "w" ? us : them, B = g.us === "w" ? them : us;
  $("top").innerHTML = flip ? `<span>${W}</span><span class="tag">White</span>` : `<span>${B}</span><span class="tag">Black</span>`;
  $("bottom").innerHTML = flip ? `<span>${B}</span><span class="tag">Black</span>` : `<span>${W}</span><span class="tag">White</span>`;
  const last = g.frames.length - 1;
  $("result").textContent = `${g.result}: ${g.score === 1 ? "we won" : g.score === 0 ? "we lost" : "draw"}`;
  $("reason").textContent = `by ${g.reason}, ${g.plies} plies · Chess960 position ${g.pid} · ply ${ply} of ${last}`;
  const v = $("verdict"); v.className = "verdict";
  if (fr.mark) {
    v.classList.add(fr.mark === "??" ? "b" : "m");
    v.innerHTML = `<b>${fr.mark === "??" ? "Blunder" : "Mistake"}:</b> we played <b>${fr.san}</b> ` +
      `(${fmt(fr.evb)} → ${fmt(fr.eva)} for us, −${fr.drop}% expected score, ${fr.why}). ` +
      `Stockfish preferred <b>${fr.best}</b>.`;
  } else if (fr.ours && fr.ev !== undefined) {
    v.textContent = `Our move ${fr.san}` + (fr.t != null ? ` (${fr.t} ms)` : "") +
      `. Evaluation ${fmt(g.us === "w" ? fr.ev : -fr.ev)} for us` + (fr.best && fr.best !== fr.san ? `; Stockfish preferred ${fr.best}.` : ".");
  } else if (fr.ev !== undefined) v.textContent = `Evaluation ${fmt(g.us === "w" ? fr.ev : -fr.ev)} for us.`;
  else v.textContent = fr.ours ? `Our move ${fr.san}` + (fr.t != null ? ` (${fr.t} ms)` : "") : "";
  document.querySelectorAll(".moves .m").forEach(m => m.classList.toggle("on", +m.dataset.p === ply));
  const on = document.querySelector(".moves .m.on"); if (on) on.scrollIntoView({block: "nearest"});
  const cur = $("cursor"); if (cur) { const x = 1000 * ply / Math.max(1, last); cur.setAttribute("x1", x); cur.setAttribute("x2", x); }
  $("lichess").href = "https://lichess.org/analysis/chess960/" + fr.fen.replace(/ /g, "_");
}

function moves() {
  const m = $("moves"); m.innerHTML = "";
  g.frames.forEach((fr, i) => {
    if (!i) return;
    if (i % 2 === 1) { const n = document.createElement("div"); n.className = "n"; n.textContent = (i + 1) / 2 + "."; m.appendChild(n); }
    const e = document.createElement("div");
    e.className = "m" + (fr.mark === "??" ? " mk-b" : fr.mark === "?" ? " mk-m" : "");
    e.dataset.p = i;
    e.innerHTML = `<span>${fr.san}${fr.mark || ""}</span>` + (fr.ours && fr.t != null ? `<span class="t">${fr.t}</span>` : "");
    e.onclick = () => { stop(); ply = i; draw(); };
    m.appendChild(e);
  });
}

function graph() {
  const s = $("graph"), last = g.frames.length - 1;
  s.setAttribute("viewBox", "0 0 1000 110");
  if (!ANALYSED || g.frames[0].ev === undefined) { s.style.display = "none"; return; }
  s.style.display = "block";
  const y = cp => { const v = (g.us === "w" ? 1 : -1) * cp; return 55 - 50 * (2 / (1 + Math.exp(-0.00368208 * Math.max(-2000, Math.min(2000, v)))) - 1); };
  let pts = g.frames.map((fr, i) => `${1000 * i / Math.max(1, last)},${y(fr.ev ?? 0)}`).join(" ");
  let h = `<polygon points="0,55 ${pts} 1000,55" fill="rgba(47,111,78,.18)"/>` +
          `<polyline points="${pts}" fill="none" stroke="#2f6f4e" stroke-width="2" vector-effect="non-scaling-stroke"/>` +
          `<line x1="0" x2="1000" y1="55" y2="55" stroke="#bbb" stroke-dasharray="4 4" vector-effect="non-scaling-stroke"/>`;
  g.frames.forEach((fr, i) => { if (fr.mark) h += `<circle cx="${1000 * i / Math.max(1, last)}" cy="${y(fr.ev)}" r="5" ` +
    `fill="${fr.mark === "??" ? "#c0392b" : "#d68910"}"/>`; });
  h += `<line id="cursor" x1="0" x2="0" y1="0" y2="110" stroke="#1f2328" stroke-width="1.5" vector-effect="non-scaling-stroke"/>`;
  s.innerHTML = h;
  s.onclick = e => { const r = s.getBoundingClientRect(); stop(); ply = Math.round(last * (e.clientX - r.left) / r.width); draw(); };
}

function stop() { clearInterval(timer); timer = null; $("play").textContent = "Play"; }
function play() {
  if (timer) return stop();
  if (ply === g.frames.length - 1) ply = 0;
  $("play").textContent = "Pause";
  timer = setInterval(() => { if (ply < g.frames.length - 1) { ply++; draw(); } else stop(); }, +$("speed").value);
}
function nextMark() { stop(); for (let i = ply + 1; i < g.frames.length; i++) if (g.frames[i].mark) { ply = i; draw(); return; } }
$("play").onclick = play;
$("first").onclick = () => { stop(); ply = 0; draw(); };
$("last").onclick = () => { stop(); ply = g.frames.length - 1; draw(); };
$("prev").onclick = () => { stop(); if (ply) ply--; draw(); };
$("next").onclick = () => { stop(); if (ply < g.frames.length - 1) ply++; draw(); };
$("nextMark").onclick = nextMark;
$("speed").onchange = () => { if (timer) { stop(); play(); } };
$("copy").onclick = () => navigator.clipboard.writeText(g.frames[ply].fen);
["fLevel", "fRes", "fCol", "fSort"].forEach(id => $(id).onchange = list);
document.addEventListener("keydown", e => {
  if (e.target.tagName === "SELECT") return;
  if (e.key === "ArrowLeft") $("prev").click(); else if (e.key === "ArrowRight") $("next").click();
  else if (e.key === "Home") $("first").click(); else if (e.key === "End") $("last").click();
  else if (e.key === "n" || e.key === "N") nextMark();
  else if (e.key === " ") { e.preventDefault(); play(); } });
header(); list();
</script></body></html>
"""


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("run", help="ladder run folder, e.g. results/base")
    ap.add_argument("--analyse", action="store_true", help="add Stockfish's verdict on every move (cached)")
    ap.add_argument("--depth", type=int, default=12)
    ap.add_argument("--jobs", type=int, default=12)
    ap.add_argument("--stockfish", default=None)
    args = ap.parse_args()
    run = Path(args.run)
    if not run.is_absolute() and not run.exists():
        run = KIT / run
    analysis = None
    if args.analyse:
        sf = args.stockfish or os.environ.get("STOCKFISH_PATH") or str(DEFAULT_SF)
        records, games = read_games(run)
        analysis = run_analysis(run, records, games, args.depth, args.jobs, sf)
    print(f"Viewer: {build_viewer(run, analysis)}")


if __name__ == "__main__":
    main()
