"""Turn PGN games into a self-contained animated replay page (development tool).

  python tools/replay_html.py OUT.html  PGN:INDEX:TITLE  [PGN:INDEX:TITLE ...]

Players named "A" are shown as "Our bot" (the convention of tools/match.py).
"""

import json
import sys

import chess
import chess.pgn

NAMES = {"A": "Our bot", "my_bot": "Our bot", "B": "Stockfish 2100", "stockfish2100": "Stockfish 2100"}


def load_game(path, index):
    with open(path) as f:
        for _ in range(index):
            chess.pgn.skip_game(f)
        return chess.pgn.read_game(f)


def game_data(game, title):
    board = game.board()
    frames = [{"fen": board.board_fen(), "san": None, "from": None, "to": None, "check": False}]
    for move in game.mainline_moves():
        san = board.san(move)
        board.push(move)
        king = board.king(board.turn) if board.is_check() else None
        frames.append({"fen": board.board_fen(), "san": san, "from": move.from_square,
                       "to": move.to_square, "check": king})
    h = game.headers
    return {"title": title, "white": NAMES.get(h["White"], h["White"]),
            "black": NAMES.get(h["Black"], h["Black"]), "result": h["Result"],
            "reason": h.get("Termination", ""), "position": h.get("Chess960Position", ""),
            "frames": frames}


PAGE = r"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Our bot vs Stockfish 2100: replay</title>
<style>
  :root { --bg:#f6f5f2; --panel:#ffffff; --ink:#1f2328; --muted:#6a6f76; --line:#e3e1dc;
          --light:#ece6d6; --dark:#a88a64; --hl:rgba(246,206,72,.55); --chk:rgba(214,64,52,.7);
          --accent:#2f6f4e; }
  * { box-sizing:border-box; }
  body { margin:0; background:var(--bg); color:var(--ink);
         font:15px/1.45 system-ui,-apple-system,"Segoe UI",Roboto,sans-serif; }
  .wrap { max-width:1040px; margin:0 auto; padding:24px 20px 40px; }
  h1 { font-size:22px; margin:0 0 4px; }
  .sub { color:var(--muted); margin:0 0 18px; }
  .tabs { display:flex; gap:8px; flex-wrap:wrap; margin-bottom:18px; }
  .tab { border:1px solid var(--line); background:var(--panel); border-radius:8px; padding:8px 12px;
         cursor:pointer; font:inherit; color:inherit; text-align:left; }
  .tab small { display:block; color:var(--muted); }
  .tab.on { border-color:var(--accent); box-shadow:0 0 0 1px var(--accent) inset; }
  .main { display:grid; grid-template-columns:minmax(0,560px) minmax(0,1fr); gap:22px; align-items:start; }
  @media (max-width:820px){ .main { grid-template-columns:1fr; } }
  .player { display:flex; justify-content:space-between; align-items:center; padding:6px 2px; font-weight:600; }
  .player .tag { font-weight:500; color:var(--muted); font-size:13px; }
  .board { display:grid; grid-template-columns:repeat(8,1fr); aspect-ratio:1; width:100%;
           border-radius:6px; overflow:hidden; box-shadow:0 1px 3px rgba(0,0,0,.12); }
  .sq { position:relative; display:flex; align-items:center; justify-content:center; user-select:none; }
  .sq.l { background:var(--light); } .sq.d { background:var(--dark); }
  .sq.hl::after { content:""; position:absolute; inset:0; background:var(--hl); }
  .sq.chk::after { content:""; position:absolute; inset:0; background:radial-gradient(var(--chk), transparent 70%); }
  .pc { position:relative; z-index:1; font-size:min(8.4vw,52px); line-height:1; }
  .pc.w { color:#fff; text-shadow:0 0 2px #000,0 0 1px #000,0 1px 2px rgba(0,0,0,.6); }
  .pc.b { color:#111; text-shadow:0 1px 1px rgba(255,255,255,.35); }
  .coord { position:absolute; font-size:10px; color:rgba(0,0,0,.45); }
  .coord.f { right:3px; bottom:1px; } .coord.r { left:3px; top:1px; }
  .controls { display:flex; gap:8px; align-items:center; margin-top:12px; flex-wrap:wrap; }
  button.c { border:1px solid var(--line); background:var(--panel); border-radius:8px; padding:7px 12px;
             font:inherit; cursor:pointer; color:inherit; }
  button.c.play { background:var(--accent); color:#fff; border-color:var(--accent); min-width:84px; }
  .speed { margin-left:auto; color:var(--muted); font-size:13px; display:flex; gap:6px; align-items:center; }
  .panel { background:var(--panel); border:1px solid var(--line); border-radius:10px; padding:14px 16px; }
  .result { font-size:18px; font-weight:700; margin-bottom:2px; }
  .reason { color:var(--muted); margin-bottom:12px; }
  .moves { display:grid; grid-template-columns:34px 1fr 1fr; gap:2px 6px; max-height:430px; overflow:auto;
           font-variant-numeric:tabular-nums; }
  .moves .n { color:var(--muted); text-align:right; padding:2px 0; }
  .moves .m { padding:2px 6px; border-radius:4px; cursor:pointer; }
  .moves .m.on { background:var(--accent); color:#fff; }
  .note { color:var(--muted); font-size:13px; margin-top:14px; }
</style></head>
<body><div class="wrap">
  <h1>Our bot vs Stockfish 2100</h1>
  <p class="sub">Chess960, 0.25 s per move (Round 1 time limit), played with the official referee.</p>
  <div class="tabs" id="tabs"></div>
  <div class="main">
    <div>
      <div class="player" id="top"></div>
      <div class="board" id="board"></div>
      <div class="player" id="bottom"></div>
      <div class="controls">
        <button class="c" id="first" aria-label="First move">&#x23EE;</button>
        <button class="c" id="prev" aria-label="Previous move">&#x25C0;</button>
        <button class="c play" id="play">Play</button>
        <button class="c" id="next" aria-label="Next move">&#x25B6;</button>
        <button class="c" id="last" aria-label="Last move">&#x23ED;</button>
        <label class="speed">Speed <select id="speed">
          <option value="1600">slow</option><option value="900" selected>normal</option>
          <option value="400">fast</option></select></label>
      </div>
    </div>
    <div class="panel">
      <div class="result" id="result"></div>
      <div class="reason" id="reason"></div>
      <div class="moves" id="moves"></div>
      <p class="note">Measured over 100 games at this time limit: our bot scores about 20% against
      Stockfish 2100 (14 wins, 13 draws, 73 losses).</p>
    </div>
  </div>
</div>
<script>
const GAMES = __GAMES__;
const GLYPH = {K:"♚",Q:"♛",R:"♜",B:"♝",N:"♞",P:"♟"};
let g = 0, ply = 0, timer = null;
const $ = id => document.getElementById(id);

function parse(fen) {               // board FEN -> 64 squares, a1 = 0
  const sq = new Array(64).fill(null); let r = 7, f = 0;
  for (const ch of fen) {
    if (ch === "/") { r--; f = 0; }
    else if (/\d/.test(ch)) f += +ch;
    else { sq[r * 8 + f] = ch; f++; }
  }
  return sq;
}
function ourSideIsBlack() { return GAMES[g].black === "Our bot"; }

function draw() {
  const game = GAMES[g], fr = game.frames[ply], sq = parse(fr.fen), flip = ourSideIsBlack();
  const b = $("board"); b.innerHTML = "";
  for (let row = 0; row < 8; row++) for (let col = 0; col < 8; col++) {
    const r = flip ? row : 7 - row, f = flip ? 7 - col : col, s = r * 8 + f;
    const d = document.createElement("div");
    d.className = "sq " + ((r + f) % 2 ? "l" : "d");
    if (s === fr.from || s === fr.to) d.classList.add("hl");
    if (fr.check !== false && fr.check !== null && s === fr.check) d.classList.add("chk");
    const p = sq[s];
    if (p) { const e = document.createElement("span");
      e.className = "pc " + (p === p.toUpperCase() ? "w" : "b");
      e.textContent = GLYPH[p.toUpperCase()]; d.appendChild(e); }
    if (row === 7) { const c = document.createElement("span"); c.className = "coord f";
      c.textContent = "abcdefgh"[f]; d.appendChild(c); }
    if (col === 0) { const c = document.createElement("span"); c.className = "coord r";
      c.textContent = r + 1; d.appendChild(c); }
    b.appendChild(d);
  }
  const done = ply === game.frames.length - 1;
  const white = `<span>${game.white}</span><span class="tag">White</span>`;
  const black = `<span>${game.black}</span><span class="tag">Black</span>`;
  $("top").innerHTML = flip ? white : black;
  $("bottom").innerHTML = flip ? black : white;
  const ours = (game.result === "1-0" && game.white === "Our bot") || (game.result === "0-1" && game.black === "Our bot");
  $("result").textContent = done ? `${game.result}: ${game.result === "1/2-1/2" ? "draw" : ours ? "our bot wins" : "Stockfish wins"}`
                                 : `Move ${Math.ceil(ply / 2)} of ${Math.ceil((game.frames.length - 1) / 2)}`;
  $("reason").textContent = done ? `by ${game.reason}, ${game.frames.length - 1} plies, Chess960 position #${game.position}`
                                 : `Chess960 position #${game.position}`;
  document.querySelectorAll(".moves .m").forEach(m => m.classList.toggle("on", +m.dataset.p === ply));
  const on = document.querySelector(".moves .m.on");
  if (on) on.scrollIntoView({block: "nearest"});
}
function moves() {
  const m = $("moves"); m.innerHTML = "";
  GAMES[g].frames.forEach((fr, i) => {
    if (!i) return;
    if (i % 2 === 1) { const n = document.createElement("div"); n.className = "n";
      n.textContent = (i + 1) / 2 + "."; m.appendChild(n); }
    const e = document.createElement("div"); e.className = "m"; e.dataset.p = i; e.textContent = fr.san;
    e.onclick = () => { stop(); ply = i; draw(); }; m.appendChild(e);
  });
}
function tabs() {
  const t = $("tabs"); t.innerHTML = "";
  GAMES.forEach((game, i) => {
    const b = document.createElement("button"); b.className = "tab" + (i === g ? " on" : "");
    b.innerHTML = `${game.title}<small>${game.white} vs ${game.black} &middot; ${game.result}</small>`;
    b.onclick = () => { stop(); g = i; ply = 0; tabs(); moves(); draw(); };
    t.appendChild(b);
  });
}
function stop() { clearInterval(timer); timer = null; $("play").textContent = "Play"; }
function play() {
  if (timer) return stop();
  if (ply === GAMES[g].frames.length - 1) ply = 0;
  $("play").textContent = "Pause";
  timer = setInterval(() => { if (ply < GAMES[g].frames.length - 1) { ply++; draw(); } else stop(); },
                      +$("speed").value);
}
$("play").onclick = play;
$("first").onclick = () => { stop(); ply = 0; draw(); };
$("last").onclick = () => { stop(); ply = GAMES[g].frames.length - 1; draw(); };
$("prev").onclick = () => { stop(); if (ply) ply--; draw(); };
$("next").onclick = () => { stop(); if (ply < GAMES[g].frames.length - 1) ply++; draw(); };
$("speed").onchange = () => { if (timer) { stop(); play(); } };
document.addEventListener("keydown", e => {
  if (e.key === "ArrowLeft") $("prev").click(); else if (e.key === "ArrowRight") $("next").click();
  else if (e.key === " ") { e.preventDefault(); play(); } });
tabs(); moves(); draw(); play();
</script></body></html>
"""


def main():
    out, specs = sys.argv[1], sys.argv[2:]
    games = []
    for spec in specs:
        path, index, title = spec.split(":", 2)
        games.append(game_data(load_game(path, int(index)), title))
    with open(out, "w", encoding="utf-8") as f:
        f.write(PAGE.replace("__GAMES__", json.dumps(games)))
    print(f"wrote {out}: {len(games)} games")


if __name__ == "__main__":
    main()
