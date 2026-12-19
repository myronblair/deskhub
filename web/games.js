// The Hub arcade: small games that run in the page itself, full screen over the board.
// Touch first (taps, swipes, on-screen arrows), keyboard and mouse too. Best scores stay in this browser's
// localStorage. No network, no libraries. Loaded by index.html, which calls Arcade.mount(element) for the card.
"use strict";
const Arcade = (() => {
  const best = (k, v) => { const key = "hub-best-" + k; try {
    if (v === undefined) return +localStorage.getItem(key) || 0; localStorage.setItem(key, String(v)); } catch (e) { return 0; } };
  const el = (tag, attrs, kids) => { const n = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs || {})) { if (k === "style") n.style.cssText = v; else if (k.startsWith("on")) n.addEventListener(k.slice(2), v); else n.setAttribute(k, v); }
    for (const c of [].concat(kids || [])) n.append(c && c.nodeType ? c : document.createTextNode(c)); return n; };

  // --- the full-screen frame every game runs in ---------------------------------------------
  let cur = null;   // {stop(), key(e)} of the running game
  const ov = el("div", {id: "arcade", class: "hidden"});
  const css = el("style", {}, `
#arcade{position:fixed;inset:0;background:var(--bg);z-index:50;display:flex;flex-direction:column;padding:12px;touch-action:none}
#arcade .top{display:flex;align-items:center;gap:12px;margin-bottom:10px}
#arcade .top b{font-size:22px;font-weight:500}
#arcade .top .sc{color:var(--dim);font-variant-numeric:tabular-nums}
#arcade .top .sp{flex:1}
#arcade .stage{flex:1;display:flex;align-items:center;justify-content:center;min-height:0;position:relative}
#arcade .msg{position:absolute;inset:0;display:flex;flex-direction:column;align-items:center;justify-content:center;gap:14px;background:rgba(11,15,23,.78);font-size:28px}
#arcade .pad{display:grid;grid-template-columns:repeat(3,64px);grid-template-rows:repeat(2,56px);gap:8px;justify-content:center;margin-top:10px}
#arcade .pad button{font-size:22px;padding:0}
#arcade canvas{background:#0b111b;border:1px solid var(--line);border-radius:12px;max-width:100%;max-height:100%;touch-action:none}
.arc-list{display:grid;grid-template-columns:repeat(3,1fr);gap:8px}
.arc-list button{padding:14px 6px;font-size:15px;line-height:1.2}
.arc-list button small{display:block;color:var(--dim);font-size:11px;margin-top:3px}
.g2048{display:grid;grid-template-columns:repeat(4,1fr);grid-template-rows:repeat(4,1fr);gap:10px;background:#0b111b;padding:10px;border-radius:14px}
.g2048 div{display:flex;align-items:center;justify-content:center;border-radius:10px;background:#1b2433;font-weight:600}
.gmem{display:grid;grid-template-columns:repeat(4,1fr);grid-template-rows:repeat(4,1fr);gap:10px}
.gmem button{font-size:var(--f,44px);padding:0;border-radius:14px}
.gmem button.up{background:#22324a}.gmem button.ok{background:#1c3b34;opacity:.7}
.gttt{display:grid;grid-template-columns:repeat(3,1fr);grid-template-rows:repeat(3,1fr);gap:10px}
.gttt button{font-size:64px;padding:0;border-radius:14px;font-weight:300}
.gttt button.x{color:var(--acc)}.gttt button.o{color:var(--warn)}.gttt button.win{background:#22324a}
.gmine{display:grid;gap:3px}
.gmine button{padding:0;border-radius:6px;font-weight:700;font-size:var(--f,20px);min-width:0}
.gmine button.open{background:#0b111b;border-color:#0b111b}
.gmine button.boom{background:var(--bad)}
`);
  const title = el("b"), score = el("span", {class: "sc"}), stage = el("div", {class: "stage"}), extra = el("span");
  ov.append(el("div", {class: "top"}, [title, score, el("span", {class: "sp"}), extra,
    el("button", {onclick: () => cur && open(cur.id)}, "New game"),
    el("button", {onclick: close}, "Close")]), stage);
  function setScore(t) { score.textContent = t; }
  function close() { if (cur) cur.stop(); cur = null; ov.classList.add("hidden"); stage.replaceChildren(); extra.replaceChildren(); }
  function open(id) {
    if (cur) cur.stop();
    const g = GAMES.find(x => x.id === id);
    stage.replaceChildren(); extra.replaceChildren(); setScore(""); title.textContent = g.name;
    ov.classList.remove("hidden");
    cur = Object.assign({id, stop() {}, key() {}}, g.start(stage) || {});
  }
  function banner(text, sub) {   // end-of-game note over the stage; tap to play again
    stage.append(el("div", {class: "msg", onclick: () => open(cur.id)}, [text, el("span", {class: "dim sm"}, sub || "Tap to play again")]));
  }
  document.addEventListener("keydown", e => {
    if (!cur) return;
    if (e.key === "Escape") return close();
    cur.key(e);
    if (e.key.startsWith("Arrow") || e.key === " ") e.preventDefault();
  });
  document.addEventListener("keyup", e => { if (cur && cur.keyup) cur.keyup(e); });
  // swipe detection on the stage: calls fn("up"|"down"|"left"|"right")
  function swipes(node, fn) {
    let sx = 0, sy = 0, on = false;
    node.addEventListener("pointerdown", e => { sx = e.clientX; sy = e.clientY; on = true; });
    node.addEventListener("pointerup", e => {
      if (!on) return; on = false;
      const dx = e.clientX - sx, dy = e.clientY - sy;
      if (Math.max(Math.abs(dx), Math.abs(dy)) < 24) return;
      fn(Math.abs(dx) > Math.abs(dy) ? (dx > 0 ? "right" : "left") : (dy > 0 ? "down" : "up"));
    });
  }
  const KEYDIR = {ArrowUp: "up", ArrowDown: "down", ArrowLeft: "left", ArrowRight: "right", w: "up", s: "down", a: "left", d: "right"};
  function arrowPad(fn) {   // on-screen arrows for touch screens without easy swipes
    const b = (t, d, pos) => el("button", {style: pos, onpointerdown: e => { e.preventDefault(); fn(d); }}, t);
    return el("div", {class: "pad"}, [b("▲", "up", "grid-column:2"), b("◀", "left", "grid-column:1;grid-row:2"),
      b("▼", "down", "grid-column:2;grid-row:2"), b("▶", "right", "grid-column:3;grid-row:2")]);
  }
  // the biggest square that fits the stage (leaving room for a control row)
  function side(reserve) { const r = stage.getBoundingClientRect(); return Math.max(200, Math.floor(Math.min(r.width, r.height - (reserve || 0)))); }

  // --- Snake --------------------------------------------------------------------------------
  function snake(st) {
    const N = 20, size = side(140), cell = Math.floor(size / N);
    const cv = el("canvas", {width: cell * N, height: cell * N}), ctx = cv.getContext("2d");
    const wrap = el("div", {style: "display:flex;flex-direction:column;align-items:center"}, [cv]);
    let body = [[10, 10], [9, 10], [8, 10]], dir = [1, 0], want = [1, 0], food = null, pts = 0, dead = false, tick = 140;
    const D = {up: [0, -1], down: [0, 1], left: [-1, 0], right: [1, 0]};
    let timer = null, going = false;
    const turn = d => { const v = D[d]; if (!v) return;
      if (!going) { going = true; if (v[0] !== -1) want = v; timer = setTimeout(step, 80); return; }   // first move starts it
      if (v[0] !== -dir[0] || v[1] !== -dir[1]) want = v; };
    wrap.append(arrowPad(turn)); st.append(wrap); swipes(cv, turn);
    const place = () => { do { food = [Math.random() * N | 0, Math.random() * N | 0]; } while (body.some(p => p[0] === food[0] && p[1] === food[1])); };
    place();
    const show = () => setScore(`Score ${pts} · Best ${best("snake")}`);
    function draw() {
      ctx.fillStyle = "#0b111b"; ctx.fillRect(0, 0, cv.width, cv.height);
      ctx.fillStyle = "#ff6b6b"; ctx.beginPath(); ctx.arc(food[0] * cell + cell / 2, food[1] * cell + cell / 2, cell * .4, 0, 7); ctx.fill();
      body.forEach((p, i) => { ctx.fillStyle = i ? "#2bd9b4" : "#8af0da"; ctx.fillRect(p[0] * cell + 1, p[1] * cell + 1, cell - 2, cell - 2); });
    }
    function step() {
      dir = want;
      const h = [body[0][0] + dir[0], body[0][1] + dir[1]];
      if (h[0] < 0 || h[1] < 0 || h[0] >= N || h[1] >= N || body.some(p => p[0] === h[0] && p[1] === h[1])) {
        dead = true; if (pts > best("snake")) best("snake", pts); show(); return banner("Game over", `Score ${pts} · tap to play again`);
      }
      body.unshift(h);
      if (h[0] === food[0] && h[1] === food[1]) { pts++; place(); tick = Math.max(70, tick - 3); } else body.pop();
      draw(); show(); timer = setTimeout(step, tick);
    }
    draw(); show();
    ctx.fillStyle = "#8794a8"; ctx.font = `${Math.max(16, cell * .9)}px system-ui`; ctx.textAlign = "center";
    ctx.fillText("Swipe, tap an arrow or press a key to start", cv.width / 2, cv.height * .3);
    return {stop() { clearTimeout(timer); }, key(e) { const d = KEYDIR[e.key]; if (d && !dead) turn(d); }};
  }

  // --- 2048 ---------------------------------------------------------------------------------
  function g2048(st) {
    const size = side(20), gridEl = el("div", {class: "g2048", style: `width:${size}px;height:${size}px`});
    st.append(gridEl);
    let b = Array(16).fill(0), pts = 0, over = false;
    const COL = {2: "#2a3a52", 4: "#2f4560", 8: "#b8742e", 16: "#c4602c", 32: "#c94b33", 64: "#c9332b",
      128: "#b9a23a", 256: "#c2a52e", 512: "#cfa921", 1024: "#2bd9b4", 2048: "#46d37d"};
    const add = () => { const free = b.map((v, i) => v ? -1 : i).filter(i => i >= 0); if (free.length) b[free[Math.random() * free.length | 0]] = Math.random() < .9 ? 2 : 4; };
    function render() {
      gridEl.replaceChildren(...b.map(v => el("div", {style: `background:${v ? (COL[v] || "#46d37d") : "#1b2433"};font-size:${v >= 1024 ? size / 11 : v >= 128 ? size / 9 : size / 7}px`}, v ? String(v) : "")));
      setScore(`Score ${pts} · Best ${best("2048")}`);
    }
    const line = (i, d) => [0, 1, 2, 3].map(k => d === "left" ? i * 4 + k : d === "right" ? i * 4 + 3 - k : d === "up" ? k * 4 + i : (3 - k) * 4 + i);
    function move(d) {
      if (over) return;
      let moved = false;
      for (let i = 0; i < 4; i++) {
        const idx = line(i, d), vals = idx.map(j => b[j]).filter(Boolean), out = [];
        for (let k = 0; k < vals.length; k++) {
          if (vals[k] === vals[k + 1]) { out.push(vals[k] * 2); pts += vals[k] * 2; k++; } else out.push(vals[k]);
        }
        while (out.length < 4) out.push(0);
        idx.forEach((j, k) => { if (b[j] !== out[k]) moved = true; b[j] = out[k]; });
      }
      if (!moved) return;
      add(); if (pts > best("2048")) best("2048", pts); render();
      const canMove = b.some(v => !v) || b.some((v, i) => (i % 4 < 3 && v === b[i + 1]) || (i < 12 && v === b[i + 4]));
      if (!canMove) { over = true; banner("No moves left", `Score ${pts} · tap to play again`); }
      else if (b.includes(2048) && !g2048.won) { g2048.won = true; banner("2048!", "Tap to keep going"); stage.lastChild.onclick = () => stage.lastChild.remove(); }
    }
    g2048.won = false; add(); add(); render(); swipes(gridEl, move);
    return {key(e) { const d = KEYDIR[e.key]; if (d) move(d); }};
  }

  // --- Memory -------------------------------------------------------------------------------
  function memory(st) {
    const faces = ["🍕", "🚀", "🐶", "🎸", "🌵", "⚽", "🍩", "🦊"];
    const deck = faces.concat(faces).sort(() => Math.random() - .5);
    const size = side(20), g = el("div", {class: "gmem", style: `width:${size}px;height:${size}px;--f:${size / 7 | 0}px`});
    st.append(g);
    let up = [], moves = 0, done = 0, lock = false;
    const show = () => setScore(`Moves ${moves} · Best ${best("memory") || "-"}`);
    const btns = deck.map((f, i) => el("button", {onclick: () => flip(i)}, ""));
    g.append(...btns); show();
    function flip(i) {
      const b = btns[i];
      if (lock || b.classList.contains("up") || b.classList.contains("ok")) return;
      b.textContent = deck[i]; b.classList.add("up"); up.push(i);
      if (up.length < 2) return;
      moves++; show();
      const [a, c] = up; up = [];
      if (deck[a] === deck[c]) {
        btns[a].classList.replace("up", "ok"); btns[c].classList.replace("up", "ok"); done++;
        if (done === faces.length) { const bst = best("memory"); if (!bst || moves < bst) best("memory", moves); show(); banner("All pairs found", `${moves} moves · tap to play again`); }
      } else {
        lock = true;
        setTimeout(() => { for (const j of [a, c]) { btns[j].textContent = ""; btns[j].classList.remove("up"); } lock = false; }, 800);
      }
    }
  }

  // --- Tic-Tac-Toe (you are X; the computer plays well but not perfectly) ---------------------
  function ttt(st) {
    const size = side(20), g = el("div", {class: "gttt", style: `width:${size}px;height:${size}px`});
    st.append(g);
    const W = [[0, 1, 2], [3, 4, 5], [6, 7, 8], [0, 3, 6], [1, 4, 7], [2, 5, 8], [0, 4, 8], [2, 4, 6]];
    let b = Array(9).fill(""), over = false;
    const rec = () => { try { return JSON.parse(localStorage.getItem("hub-ttt") || "[0,0,0]"); } catch (e) { return [0, 0, 0]; } };
    const show = () => { const r = rec(); setScore(`You ${r[0]} · Computer ${r[1]} · Draws ${r[2]}`); };
    const btns = b.map((_, i) => el("button", {onclick: () => play(i)}, ""));
    g.append(...btns); show();
    const win = s => W.find(l => l.every(i => s[i] && s[i] === s[l[0]]));
    function mm(s, p) {   // minimax score from O's view
      const w = win(s); if (w) return s[w[0]] === "O" ? 10 : -10;
      if (s.every(Boolean)) return 0;
      let bestv = p === "O" ? -99 : 99;
      for (let i = 0; i < 9; i++) if (!s[i]) { s[i] = p; const v = mm(s, p === "O" ? "X" : "O"); s[i] = "";
        bestv = p === "O" ? Math.max(bestv, v) : Math.min(bestv, v); }
      return bestv;
    }
    function ai() {
      const free = b.map((v, i) => v ? -1 : i).filter(i => i >= 0);
      if (Math.random() < .2) return free[Math.random() * free.length | 0];   // one move in five is a slip, so you can win
      let pick = free[0], bv = -99;
      for (const i of free) { b[i] = "O"; const v = mm(b, "X"); b[i] = ""; if (v > bv) { bv = v; pick = i; } }
      return pick;
    }
    function end() {
      const w = win(b), r = rec();
      if (w) { w.forEach(i => btns[i].classList.add("win")); r[b[w[0]] === "X" ? 0 : 1]++; }
      else if (b.every(Boolean)) r[2]++; else return false;
      try { localStorage.setItem("hub-ttt", JSON.stringify(r)); } catch (e) {}
      over = true; show();
      setTimeout(() => banner(w ? (b[w[0]] === "X" ? "You win!" : "Computer wins") : "Draw"), 500);
      return true;
    }
    function put(i, p) { b[i] = p; btns[i].textContent = p; btns[i].className = p.toLowerCase(); }
    function play(i) {
      if (over || b[i]) return;
      put(i, "X"); if (end()) return;
      over = true; setTimeout(() => { over = false; put(ai(), "O"); end(); }, 350);
    }
  }

  // --- Minesweeper --------------------------------------------------------------------------
  function mines(st) {
    const R = 10, C = 10, M = 14;
    const size = side(20), g = el("div", {class: "gmine", style: `width:${size}px;height:${size}px;grid-template-columns:repeat(${C},1fr);--f:${size / 18 | 0}px`});
    let flagMode = false, started = false, over = false, opened = 0, t0 = 0, clock = null;
    const flagBtn = el("button", {onclick: () => { flagMode = !flagMode; flagBtn.textContent = flagMode ? "🚩 Flag: on" : "🚩 Flag: off"; flagBtn.style.borderColor = flagMode ? "var(--warn)" : ""; }}, "🚩 Flag: off");
    extra.append(flagBtn);
    st.append(g);
    const cells = Array.from({length: R * C}, () => ({mine: false, n: 0, open: false, flag: false}));
    const nb = i => { const r = i / C | 0, c = i % C, out = [];
      for (let dr = -1; dr <= 1; dr++) for (let dc = -1; dc <= 1; dc++) { const rr = r + dr, cc = c + dc;
        if ((dr || dc) && rr >= 0 && cc >= 0 && rr < R && cc < C) out.push(rr * C + cc); } return out; };
    const btns = cells.map((_, i) => {
      const b = el("button", {onclick: () => tap(i), oncontextmenu: e => { e.preventDefault(); flag(i); }}, "");
      let hold = null;   // long press flags too
      b.addEventListener("pointerdown", () => { hold = setTimeout(() => { hold = "done"; flag(i); }, 450); });
      b.addEventListener("pointerup", e => { if (hold === "done") { e.preventDefault(); b.dataset.skip = "1"; } clearTimeout(hold); hold = null; });
      return b;
    });
    g.append(...btns);
    const COL = ["", "#5fb3ff", "#46d37d", "#ff6b6b", "#c58cff", "#ffb84d", "#2bd9b4", "#e8edf5", "#8794a8"];
    const show = () => setScore(`Mines ${M - cells.filter(c => c.flag).length} · ${started ? Math.floor((Date.now() - t0) / 1000) : 0}s · Best ${best("mines") ? best("mines") + "s" : "-"}`);
    show();
    function lay(safe) {
      const keep = new Set([safe, ...nb(safe)]); let n = 0;
      while (n < M) { const i = Math.random() * R * C | 0; if (!keep.has(i) && !cells[i].mine) { cells[i].mine = true; n++; } }
      cells.forEach((c, i) => { c.n = nb(i).filter(j => cells[j].mine).length; });
      started = true; t0 = Date.now(); clock = setInterval(show, 1000);
    }
    function flag(i) { const c = cells[i]; if (over || c.open) return; c.flag = !c.flag; btns[i].textContent = c.flag ? "🚩" : ""; show(); }
    function reveal(i) {
      const c = cells[i]; if (c.open || c.flag) return;
      c.open = true; opened++; const b = btns[i]; b.classList.add("open");
      if (c.n) { b.textContent = c.n; b.style.color = COL[c.n]; } else nb(i).forEach(reveal);
    }
    function tap(i) {
      if (btns[i].dataset.skip) { delete btns[i].dataset.skip; return; }
      if (over) return;
      if (flagMode) return flag(i);
      const c = cells[i]; if (c.flag) return;
      if (!started) lay(i);
      if (c.mine) {
        over = true; clearInterval(clock);
        cells.forEach((x, j) => { if (x.mine) btns[j].textContent = "💣"; }); btns[i].classList.add("boom");
        return setTimeout(() => banner("Boom!", "Tap to play again"), 600);
      }
      reveal(i);
      if (opened === R * C - M) {
        over = true; clearInterval(clock); const s = Math.floor((Date.now() - t0) / 1000);
        if (!best("mines") || s < best("mines")) best("mines", s); show(); banner("Cleared!", `${s} seconds · tap to play again`);
      }
    }
    return {stop() { clearInterval(clock); }};
  }

  // --- Breakout -----------------------------------------------------------------------------
  function breakout(st) {
    const r = stage.getBoundingClientRect();
    const W = Math.min(r.width, (r.height - 10) * 1.4) | 0, H = (W / 1.4) | 0;
    const cv = el("canvas", {width: W, height: H}), ctx = cv.getContext("2d");
    st.append(cv);
    const ROWS = 6, COLS = 10, bw = W / COLS, bh = H / 22, top = H / 9;
    const colors = ["#ff6b6b", "#ffb84d", "#e8d44d", "#46d37d", "#2bd9b4", "#5fb3ff"];
    let bricks, pad = {x: W / 2, w: W / 7}, ball, lives = 3, pts = 0, level = 1, raf = 0, keys = {}, waiting = true, over = false;
    const reset = () => { ball = {x: pad.x, y: H - 40, vx: (Math.random() < .5 ? -1 : 1) * W / 260, vy: -H / 190 * (1 + (level - 1) * .12), r: Math.max(5, W / 120)}; waiting = true; };
    const build = () => { bricks = []; for (let y = 0; y < ROWS; y++) for (let x = 0; x < COLS; x++) bricks.push({x: x * bw, y: top + y * bh, c: colors[y], on: true}); };
    build(); reset();
    const show = () => setScore(`Score ${pts} · Lives ${lives} · Level ${level} · Best ${best("breakout")}`);
    show();
    const aim = e => { const b = cv.getBoundingClientRect(); pad.x = Math.max(pad.w / 2, Math.min(W - pad.w / 2, (e.clientX - b.left) * W / b.width)); };
    cv.addEventListener("pointermove", aim);
    cv.addEventListener("pointerdown", e => { aim(e); waiting = false; });
    function frame() {
      if (keys.ArrowLeft) pad.x = Math.max(pad.w / 2, pad.x - W / 90);
      if (keys.ArrowRight) pad.x = Math.min(W - pad.w / 2, pad.x + W / 90);
      if (waiting) { ball.x = pad.x; ball.y = H - 40; }
      else {
        ball.x += ball.vx; ball.y += ball.vy;
        if (ball.x < ball.r || ball.x > W - ball.r) { ball.vx *= -1; ball.x = Math.max(ball.r, Math.min(W - ball.r, ball.x)); }
        if (ball.y < ball.r) { ball.vy = Math.abs(ball.vy); }
        const py = H - 24;
        if (ball.vy > 0 && ball.y + ball.r >= py && ball.y + ball.r <= py + 12 && Math.abs(ball.x - pad.x) <= pad.w / 2 + ball.r) {
          const hit = (ball.x - pad.x) / (pad.w / 2), sp = Math.hypot(ball.vx, ball.vy);
          ball.vx = sp * Math.sin(hit * 1.05); ball.vy = -Math.abs(sp * Math.cos(hit * 1.05));
        }
        for (const b of bricks) if (b.on && ball.x + ball.r > b.x && ball.x - ball.r < b.x + bw && ball.y + ball.r > b.y && ball.y - ball.r < b.y + bh) {
          b.on = false; pts += 10; ball.vy *= -1; break;
        }
        if (ball.y > H + 20) {
          lives--; show();
          if (!lives) { over = true; if (pts > best("breakout")) best("breakout", pts); show(); draw(); return banner("Game over", `Score ${pts} · tap to play again`); }
          reset();
        }
        if (!bricks.some(b => b.on)) { level++; build(); reset(); }
        if (pts > best("breakout")) best("breakout", pts);
        show();
      }
      draw(); raf = requestAnimationFrame(frame);
    }
    function draw() {
      ctx.fillStyle = "#0b111b"; ctx.fillRect(0, 0, W, H);
      for (const b of bricks) if (b.on) { ctx.fillStyle = b.c; ctx.fillRect(b.x + 2, b.y + 2, bw - 4, bh - 4); }
      ctx.fillStyle = "#e8edf5"; ctx.fillRect(pad.x - pad.w / 2, H - 24, pad.w, 10);
      ctx.beginPath(); ctx.arc(ball.x, ball.y, ball.r, 0, 7); ctx.fill();
      if (waiting && !over) { ctx.fillStyle = "#8794a8"; ctx.font = `${Math.max(16, W / 40)}px system-ui`; ctx.textAlign = "center"; ctx.fillText("Tap or press space to launch", W / 2, H * .62); }
    }
    raf = requestAnimationFrame(frame);
    return {
      stop() { cancelAnimationFrame(raf); },
      key(e) { if (e.key === " ") waiting = false; keys[e.key] = true; },
      keyup(e) { keys[e.key] = false; },
    };
  }

  const GAMES = [
    {id: "snake", name: "Snake", sub: "eat, grow, don't crash", start: snake},
    {id: "2048", name: "2048", sub: "swipe to merge", start: g2048},
    {id: "memory", name: "Memory", sub: "find the pairs", start: memory},
    {id: "ttt", name: "Tic-Tac-Toe", sub: "you vs the Hub", start: ttt},
    {id: "mines", name: "Minesweeper", sub: "long-press to flag", start: mines},
    {id: "breakout", name: "Breakout", sub: "clear the bricks", start: breakout},
  ];

  return {
    mount(card) {
      document.head.append(css); document.body.append(ov);
      card.replaceChildren(el("div", {class: "arc-list"}, GAMES.map(g =>
        el("button", {onclick: () => open(g.id)}, [g.name, el("small", {}, g.sub)]))));
    },
    open, close,
  };
})();
