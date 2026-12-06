/* Siege Duel browser client. Plain JS, no build step, no external assets. */
"use strict";

// ------------------------------------------------------------------ constants

const OPPONENTS = [
  { spec: "gemma", name: "Gemma E4B", desc: "local llama-server on :8081" },
  { spec: "gemma:e2b", name: "Gemma E2B", desc: "needs scripts/play.sh e2b" },
  { spec: "claude", name: "Claude Sonnet", desc: "Anthropic API (needs key)" },
  { spec: "heuristic:easy", name: "Easy bot", desc: "very shaky aim, good for learning" },
  { spec: "heuristic:noisy", name: "Heuristic", desc: "physics bot, shaky aim" },
  { spec: "heuristic", name: "Heuristic (sharp)", desc: "physics bot, exact aim" },
  { spec: "random", name: "Random", desc: "fires blindly" },
];
const UNIT_ORDER = ["archer", "ballista", "trebuchet"];
const W = 1000;              // world width
const GROUND_DEPTH = 42;     // world units of soil drawn below y = 0
const COLORS = [
  { main: "#3d6fb4", dark: "#2c548c", light: "#7ea3d6", roof: "#25467a" },
  { main: "#b5493a", dark: "#8c3529", light: "#d98b7e", roof: "#6f281f" },
];
const POWER_PER_WORLD = 1 / 3; // drag length (world units) -> power

// ------------------------------------------------------------------ DOM helpers

const $ = (id) => document.getElementById(id);
const canvas = $("canvas");
const ctx = canvas.getContext("2d");

function store(key, value) {
  try {
    if (value === undefined) return JSON.parse(localStorage.getItem("siege:" + key));
    localStorage.setItem("siege:" + key, JSON.stringify(value));
  } catch (e) { return null; }
  return null;
}

// ------------------------------------------------------------------ state

let view = null;          // last game view from the server (what is displayed)
let world = null;         // what the canvas draws (animated castle x, hp, wall, wind)
let settings = Object.assign({ opponent: "gemma", side: 0, seed: "" }, store("settings") || {});
const sel = { unit: "archer", move: 0, angle: 45, power: 60 };
let busy = false;         // waiting for the server or animating
let guide = null;         // aiming guide points [[x, y], ...]
let projectile = null;    // running shot animation
let effects = [];         // flashes, particles, floating text
let shake = 0;
let drag = null;          // canvas aiming drag
let thinkingTimer = null;
let retryFn = null;

// ------------------------------------------------------------------ API

async function api(method, path, body) {
  let res;
  try {
    res = await fetch(path, {
      method,
      headers: body ? { "Content-Type": "application/json" } : {},
      body: body ? JSON.stringify(body) : undefined,
    });
  } catch (e) {
    throw new Error("Cannot reach the game server (" + e.message + "). Is `python -m siege.server` running?");
  }
  let data = null;
  try { data = await res.json(); } catch (e) { /* non-JSON error page */ }
  if (!res.ok) {
    let msg = data && data.detail ? data.detail : res.status + " " + res.statusText;
    if (typeof msg !== "string") msg = JSON.stringify(msg);
    const err = new Error(msg);
    err.status = res.status;
    throw err;
  }
  return data;
}

// ------------------------------------------------------------------ start / game over

function buildStartScreen() {
  const list = $("opp-list");
  list.innerHTML = "";
  for (const o of OPPONENTS) {
    const b = document.createElement("button");
    b.className = "opp" + (o.spec === settings.opponent ? " on" : "");
    b.dataset.spec = o.spec;
    b.innerHTML = `<div class="o-name">${o.name}</div><div class="o-desc">${o.desc}</div>`;
    b.onclick = () => {
      settings.opponent = o.spec;
      for (const el of list.children) el.classList.toggle("on", el === b);
    };
    list.appendChild(b);
  }
  for (const b of $("side-seg").children) {
    b.classList.toggle("on", Number(b.dataset.side) === Number(settings.side));
    b.onclick = () => {
      settings.side = Number(b.dataset.side);
      for (const x of $("side-seg").children) x.classList.toggle("on", x === b);
    };
  }
  $("seed").value = settings.seed;
}

function showStart() {
  buildStartScreen();
  $("start-error").classList.add("hidden");
  $("gameover").classList.add("hidden");
  $("start").classList.remove("hidden");
}

async function startGame() {
  settings.seed = $("seed").value.trim();
  store("settings", settings);
  const btn = $("btn-start");
  btn.disabled = true;
  btn.textContent = "Starting...";
  try {
    const body = { opponent: settings.opponent, human_side: Number(settings.side) };
    if (settings.seed !== "") body.seed = parseInt(settings.seed, 10);
    const v = await api("POST", "/api/games", body);
    $("start").classList.add("hidden");
    $("gameover").classList.add("hidden");
    hideError();
    effects = [];
    projectile = null;
    sel.move = 0;
    sel.unit = "archer";
    setView(v, true);
    $("ai-title").textContent = v.opponent_label;
    $("ai-details").classList.add("hidden");
    $("ai-empty").classList.remove("hidden");
    $("ai-badge").classList.add("hidden");
    if (!v.your_turn && !v.done) runAiTurn();
  } catch (e) {
    const el = $("start-error");
    el.textContent = e.message;
    el.classList.remove("hidden");
  } finally {
    btn.disabled = false;
    btn.textContent = "Start";
  }
}

function showGameOver() {
  const v = view;
  const me = v.human_side;
  const hp = v.state.castles.map((c) => c.hp);
  let title = "Draw";
  if (v.winner === me) title = "Victory!";
  else if (v.winner !== null && v.winner !== undefined) title = "Defeat";
  $("go-title").textContent = title;
  const how = hp[me] > 0 && hp[1 - me] > 0 ? `after ${v.max_turns} turns` : `on turn ${v.turn}`;
  $("go-sub").textContent = `You ${hp[me]} HP vs ${v.opponent_label} ${hp[1 - me]} HP, ${how}.`;
  $("gameover").classList.remove("hidden");
}

// ------------------------------------------------------------------ view -> DOM

function setView(v, snapWorld) {
  view = v;
  const s = v.state;
  if (snapWorld || !world) {
    world = {
      castles: s.castles.map((c) => ({ x: c.x, hp: c.hp })),
      wall: Object.assign({}, s.wall),
      wind: s.wind,
    };
  } else {
    world.castles.forEach((c, i) => { c.x = s.castles[i].x; c.hp = s.castles[i].hp; });
    world.wall = Object.assign({}, s.wall);
    world.wind = s.wind;
  }
  // keep a ready unit selected
  const ready = v.units.filter((u) => u.ready).map((u) => u.id);
  if (!ready.includes(sel.unit)) sel.unit = ready[0] || "archer";
  renderHud();
  renderControls();
  renderLog();
  requestPreview();
}

function nameOf(side) {
  return side === view.human_side ? "You" : view.opponent_label;
}

function renderHud() {
  const s = view.state;
  const cfg = s.config;
  $("name-left").textContent = nameOf(0);
  $("name-right").textContent = nameOf(1);
  for (const [i, k] of [[0, "left"], [1, "right"]]) {
    const hp = world.castles[i].hp;
    $("hpv-" + k).textContent = hp;
    $("hpf-" + k).style.width = (100 * hp) / cfg.castle_hp + "%";
  }
  $("hpv-wall").textContent = world.wall.hp > 0 ? world.wall.hp : "down";
  $("hpf-wall").style.width = (100 * world.wall.hp) / cfg.wall_hp + "%";
  $("turn").textContent = `${Math.min(view.turn + 1, view.max_turns)}/${view.max_turns}`;
  const wind = world.wind;
  $("wind").textContent = (wind > 0 ? "+" : "") + wind;
  const arrow = $("wind-arrow");
  arrow.style.transform = `scaleX(${wind < 0 ? -1 : 1})`;
  arrow.style.opacity = wind === 0 ? 0.25 : 0.4 + 0.6 * (Math.abs(wind) / 10);
  const st = $("status");
  st.classList.remove("you", "them");
  if (view.done) st.textContent = "Game over";
  else if (busy && view.your_turn) { st.textContent = "Firing..."; st.classList.add("you"); }
  else if (busy && !view.your_turn) { st.textContent = `${view.opponent_label}'s turn`; st.classList.add("them"); }
  else if (view.your_turn) { st.textContent = "Your turn"; st.classList.add("you"); }
  else { st.textContent = `${view.opponent_label}'s turn`; st.classList.add("them"); }
}

function canAct() {
  return !!view && view.your_turn && !busy && !view.done;
}

function renderControls() {
  const box = $("units");
  box.innerHTML = "";
  view.units.forEach((u, i) => {
    const b = document.createElement("button");
    b.className = "unit-card" + (u.id === sel.unit ? " on" : "");
    b.disabled = !u.ready || !canAct();
    if (!u.ready) b.disabled = true;
    const cdTxt = u.ready ? "ready" : `${u.turns_left} turn${u.turns_left > 1 ? "s" : ""}`;
    b.innerHTML =
      `<span class="key">${i + 1}</span>` +
      `<span><div class="uname">${u.id}</div><div class="stats">dmg ${u.damage} &middot; blast ${u.blast_radius} &middot; cd ${u.cooldown}</div></span>` +
      `<span class="cd ${u.ready ? "ready" : "wait"}">${cdTxt}</span>`;
    b.onclick = () => selectUnit(u.id);
    box.appendChild(b);
  });
  const mv = $("moves");
  mv.innerHTML = "";
  for (let m = -3; m <= 3; m++) {
    const b = document.createElement("button");
    b.textContent = m > 0 ? "+" + m : String(m);
    b.className = m === sel.move ? "on" : "";
    b.disabled = !canAct();
    b.title = m === 0 ? "stay" : `${Math.abs(m * 20)} ${m > 0 ? "toward the enemy" : "back"} (to x=${Math.round(movedX(m))})`;
    b.onclick = () => { sel.move = m; renderControls(); requestPreview(); };
    mv.appendChild(b);
  }
  for (const k of ["angle", "power"]) {
    $(k).value = sel[k];
    $(k + "-num").value = sel[k];
    $(k).disabled = !canAct();
    $(k + "-num").disabled = !canAct();
  }
  $("btn-fire").disabled = !canAct();
}

function renderLog() {
  const ol = $("log");
  ol.innerHTML = "";
  const entries = view.log.slice().reverse();
  for (const e of entries) {
    const li = document.createElement("li");
    li.className = "p" + e.player + (/invalid/.test(e.text) ? " bad" : "");
    const idx = e.text.indexOf(":");
    const who = e.text.slice(0, idx);
    const rest = e.text.slice(idx + 1);
    li.innerHTML = `<span class="t">${e.turn + 1}</span><span><b class="who"></b><span class="txt"></span></span>`;
    li.querySelector(".who").textContent = who + ":";
    li.querySelector(".txt").textContent = rest;
    ol.appendChild(li);
  }
  if (!entries.length) {
    ol.innerHTML = `<li class="muted">No shots yet.</li>`;
  }
}

function selectUnit(id) {
  if (!canAct()) return;
  const u = view.units.find((x) => x.id === id);
  if (!u || !u.ready) return;
  sel.unit = id;
  renderControls();
  requestPreview();
}

function setAim(angle, power) {
  sel.angle = Math.max(0, Math.min(90, Math.round(angle)));
  sel.power = Math.max(0, Math.min(100, Math.round(power)));
  for (const k of ["angle", "power"]) {
    $(k).value = sel[k];
    $(k + "-num").value = sel[k];
  }
  requestPreview();
}

// ------------------------------------------------------------------ geometry

function dirOf(side) { return side === 0 ? 1 : -1; }

function movedX(m) {
  const cfg = view.state.config;
  const me = view.human_side;
  const [lo, hi] = cfg.x_range[me];
  const x = world.castles[me].x + dirOf(me) * m * cfg.move_step;
  return Math.max(lo, Math.min(hi, x));
}

// ------------------------------------------------------------------ preview (aiming guide)

let previewTimer = null;
let previewSeq = 0;
function requestPreview() {
  clearTimeout(previewTimer);
  if (!canAct()) { guide = null; return; }
  previewTimer = setTimeout(async () => {
    const seq = ++previewSeq;
    try {
      const r = await api("POST", `/api/games/${view.game_id}/preview`, {
        unit: sel.unit, move: sel.move, angle_deg: sel.angle, power: sel.power,
      });
      if (seq === previewSeq && canAct()) guide = r.points;
    } catch (e) { /* the guide is optional */ }
  }, 60);
}

// ------------------------------------------------------------------ turns

async function fire() {
  if (!canAct()) return;
  busy = true;
  guide = null;
  renderHud();
  renderControls();
  hideError();
  const action = { unit: sel.unit, move: sel.move, angle_deg: sel.angle, power: sel.power };
  let v;
  try {
    v = await api("POST", `/api/games/${view.game_id}/action`, action);
  } catch (e) {
    busy = false;
    showError(e.message, fire);
    renderControls();
    return;
  }
  await animateTurn(v.result.shot, v.result.player, v.result.invalid);
  sel.move = 0;
  setView(v);
  if (v.done) { busy = false; renderControls(); showGameOver(); return; }
  await runAiTurn();
}

async function runAiTurn() {
  busy = true;
  guide = null;
  hideError();
  renderHud();
  renderControls();
  startThinking();
  let v;
  try {
    v = await api("POST", `/api/games/${view.game_id}/ai_turn`);
  } catch (e) {
    stopThinking();
    busy = false;
    renderHud();
    if (e.status === 409) {
      // out of sync (e.g. double click): resync with the server
      try { setView(await api("GET", `/api/games/${view.game_id}`)); } catch (e2) { /* ignore */ }
      return;
    }
    showError(e.message, runAiTurn);
    return;
  }
  stopThinking();
  showAi(v);
  await animateTurn(v.result.shot, v.result.player, v.result.invalid);
  busy = false;
  setView(v);
  if (v.done) showGameOver();
}

function startThinking() {
  const el = $("thinking");
  const t0 = performance.now();
  const label = view.opponent_label;
  const tick = () => {
    const s = ((performance.now() - t0) / 1000).toFixed(0);
    $("thinking-text").textContent = `${label} is thinking... ${s}s`;
  };
  tick();
  el.classList.remove("hidden");
  clearInterval(thinkingTimer);
  thinkingTimer = setInterval(tick, 250);
}

function stopThinking() {
  clearInterval(thinkingTimer);
  $("thinking").classList.add("hidden");
}

function showError(msg, retry) {
  retryFn = retry;
  $("error-msg").textContent = msg;
  $("btn-retry").classList.toggle("hidden", !retry);
  $("error").classList.remove("hidden");
}

function hideError() {
  $("error").classList.add("hidden");
  retryFn = null;
}

function showAi(v) {
  const ai = v.ai;
  const r = v.result;
  $("ai-empty").classList.add("hidden");
  $("ai-details").classList.remove("hidden");
  const badge = $("ai-badge");
  badge.classList.remove("hidden", "bad", "warn", "ok");
  if (ai.invalid) { badge.textContent = "invalid output: no-op turn"; badge.classList.add("bad"); }
  else if (ai.warnings && ai.warnings.length) { badge.textContent = `${ai.warnings.length} correction${ai.warnings.length > 1 ? "s" : ""}`; badge.classList.add("warn"); }
  else { badge.textContent = "valid"; badge.classList.add("ok"); }
  const a = r.action_applied;
  $("ai-summary").textContent = a
    ? `Turn ${v.turn}: ${a.unit}, move ${a.move > 0 ? "+" : ""}${a.move}, ${fmt(a.angle_deg)}°, power ${fmt(a.power)}`
    : `Turn ${v.turn}: no shot`;
  $("ai-reasoning").textContent = ai.reasoning ? "“" + ai.reasoning + "”" : "(no reasoning given)";
  const meta = ai.meta || {};
  const bits = [];
  const lat = typeof meta.latency_s === "number" ? meta.latency_s : ai.latency_s;
  bits.push(`latency <b>${Number(lat).toFixed(2)}s</b>`);
  if (meta.tokens) {
    const t = meta.tokens;
    const inp = t.input != null ? t.input : t.input_tokens;
    const out = t.output != null ? t.output : t.output_tokens;
    if (inp != null || out != null) bits.push(`tokens <b>${inp ?? "?"}</b> in / <b>${out ?? "?"}</b> out`);
  }
  if (meta.model) bits.push(`model <b>${escapeHtml(String(meta.model))}</b>`);
  if (meta.served_by && meta.served_by !== meta.model) bits.push(`served by <b>${escapeHtml(String(meta.served_by))}</b>`);
  let html = bits.join(" &middot; ");
  if (ai.parse_errors && ai.parse_errors.length) html += `<div style="color:var(--bad)">parse errors: ${escapeHtml(ai.parse_errors.join("; "))}</div>`;
  if (ai.warnings && ai.warnings.length) html += `<div>corrections: ${escapeHtml(ai.warnings.join("; "))}</div>`;
  if (meta.error) html += `<div style="color:var(--bad)">${escapeHtml(String(meta.error))}</div>`;
  $("ai-action").innerHTML = html;
  $("ai-raw").textContent = ai.raw || "(empty)";
}

function fmt(n) { return Number.isInteger(n) ? String(n) : Number(n).toFixed(1); }
function escapeHtml(s) { return s.replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c])); }

// ------------------------------------------------------------------ animation

function tween(ms, fn) {
  // rAF drives the motion; a timer guarantees completion even when frames stall
  // (background tab, throttled renderer), so the game flow never hangs on an animation.
  return new Promise((resolve) => {
    const t0 = performance.now();
    let finished = false;
    const finish = () => { if (finished) return; finished = true; fn(1); resolve(); };
    const step = (now) => {
      if (finished) return;
      const t = Math.max(0, Math.min(1, (now - t0) / ms));
      if (t >= 1) { finish(); return; }
      fn(t);
      requestAnimationFrame(step);
    };
    requestAnimationFrame(step);
    setTimeout(finish, ms + 150);
  });
}
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const ease = (t) => t * t * (3 - 2 * t);

async function animateTurn(shot, side, invalid) {
  const c = world.castles[side];
  if (shot.launch_x != null && Math.abs(shot.launch_x - c.x) > 0.01) {
    const x0 = c.x, x1 = shot.launch_x;
    await tween(380, (t) => { c.x = x0 + (x1 - x0) * ease(t); });
  }
  if (invalid || shot.outcome === "no_shot" || !shot.trajectory || !shot.trajectory.length) {
    floatText(c.x, view.state.config.castle_h + 30, "no shot", "#6d655a", 16);
    await sleep(700);
    return;
  }
  world.wind = shot.wind;
  await flyProjectile(shot);
  impact(shot);
  await sleep(650);
}

function flyProjectile(shot) {
  const pts = shot.trajectory;
  // each trajectory point is 5 physics steps = 0.1 s of game time; play ~3x faster
  const dur = Math.max(500, Math.min(2400, pts.length * 34));
  return new Promise((resolve) => {
    const p = { shot, pts, t0: performance.now(), dur, finished: false };
    p.done = () => {
      if (p.finished) return;
      p.finished = true;
      if (projectile === p) projectile = null;
      resolve();
    };
    projectile = p;
    setTimeout(p.done, dur + 200); // fallback if animation frames stall
  });
}

function projectilePos(p, now) {
  const f = Math.max(0, Math.min(1, (now - p.t0) / p.dur)) * (p.pts.length - 1);
  const i = Math.min(p.pts.length - 2, Math.floor(f));
  if (p.pts.length < 2) return { x: p.pts[0][0], y: p.pts[0][1], i: 0, ang: 0, end: true };
  const a = p.pts[i], b = p.pts[i + 1];
  const u = f - i;
  return {
    x: a[0] + (b[0] - a[0]) * u,
    y: a[1] + (b[1] - a[1]) * u,
    i,
    ang: Math.atan2(b[1] - a[1], b[0] - a[0]),
    end: now - p.t0 >= p.dur,
  };
}

function impact(shot) {
  const cfg = view.state.config;
  const ix = shot.impact_x, iy = shot.impact_y;
  const unit = cfg.units[shot.unit];
  const blast = unit ? unit.blast_radius : 25;
  const o = shot.outcome;
  const d = shot.damage;
  const enemy = 1 - shot.player;
  effects.push({ kind: "flash", x: ix, y: iy, r: blast, t: 0, life: 0.55 });
  const color = o === "hit_wall" ? "#9a958b" : o === "hit_castle" ? COLORS[enemy].main : o === "self_hit" ? COLORS[shot.player].main : "#8a6a45";
  const n = shot.unit === "trebuchet" ? 26 : shot.unit === "ballista" ? 14 : 10;
  for (let k = 0; k < n; k++) {
    const a = Math.PI * (0.1 + 0.8 * Math.random());
    const sp = 60 + Math.random() * 140;
    effects.push({ kind: "particle", x: ix, y: Math.max(iy, 1), vx: Math.cos(a) * sp * (Math.random() < 0.5 ? -1 : 1), vy: Math.sin(a) * sp, t: 0, life: 0.6 + Math.random() * 0.5, color, size: 2 + Math.random() * 3 });
  }
  if (o !== "out") shake = shot.unit === "trebuchet" ? 9 : shot.unit === "ballista" ? 5 : 3;
  // apply damage to the drawn world immediately so the castle reacts at impact
  if (d.enemy) {
    world.castles[enemy].hp = Math.max(0, world.castles[enemy].hp - d.enemy);
    floatText(world.castles[enemy].x, cfg.castle_h + 18, "-" + d.enemy, "#c0392b", 26);
  }
  if (d.self) {
    world.castles[shot.player].hp = Math.max(0, world.castles[shot.player].hp - d.self);
    floatText(world.castles[shot.player].x, cfg.castle_h + 18, "-" + d.self, "#c0392b", 26);
  }
  if (d.wall) {
    world.wall.hp = Math.max(0, world.wall.hp - d.wall);
    floatText(world.wall.x, world.wall.h + 18, "-" + d.wall, "#5b5750", 24);
    if (world.wall.hp === 0) world.wall.h = 0;
  }
  if (!d.enemy && !d.self && !d.wall) {
    const md = shot.miss_distance;
    let txt = "miss";
    if (o === "out") txt = "out";
    else if (md != null && md !== 0) txt = `${Math.abs(Math.round(md))} ${md < 0 ? "short" : "long"}`;
    floatText(Math.max(30, Math.min(W - 30, ix)), Math.max(iy, 0) + 24, txt, "#ffffff", 16);
  }
  renderHud();
}

function floatText(x, y, text, color, size) {
  effects.push({ kind: "text", x, y, text, color, size, t: 0, life: 1.4 });
}

// ------------------------------------------------------------------ drawing

let S = 1, viewW = 0, viewH = 0, groundSY = 0, dpr = 1;

function resize() {
  const r = canvas.getBoundingClientRect();
  dpr = window.devicePixelRatio || 1;
  canvas.width = Math.max(1, Math.round(r.width * dpr));
  canvas.height = Math.max(1, Math.round(r.height * dpr));
  viewW = r.width;
  viewH = r.height;
  S = viewW / W;
  groundSY = viewH - GROUND_DEPTH * S;
}

const sx = (x) => x * S;
const sy = (y) => groundSY - y * S;
const worldTop = () => groundSY / S;

const clouds = Array.from({ length: 6 }, (_, i) => ({
  x: (i * 211 + 60) % W, y: 0, yf: 0.55 + ((i * 37) % 30) / 100, s: 0.7 + ((i * 53) % 50) / 100,
}));

function drawSky() {
  const g = ctx.createLinearGradient(0, 0, 0, groundSY);
  g.addColorStop(0, "#7fb6e3");
  g.addColorStop(0.65, "#c4e0f2");
  g.addColorStop(1, "#eef4ee");
  ctx.fillStyle = g;
  ctx.fillRect(0, 0, viewW, groundSY + 1);
  // sun
  ctx.fillStyle = "rgba(255, 236, 170, 0.9)";
  ctx.beginPath();
  ctx.arc(sx(120), groundSY * 0.18, 26 * S, 0, Math.PI * 2);
  ctx.fill();
  ctx.fillStyle = "rgba(255, 236, 170, 0.25)";
  ctx.beginPath();
  ctx.arc(sx(120), groundSY * 0.18, 44 * S, 0, Math.PI * 2);
  ctx.fill();
}

function drawClouds(dt) {
  const wind = world ? world.wind : 0;
  for (const c of clouds) {
    c.x += (wind * 2.2 + 1.5) * dt;
    if (c.x > W + 80) c.x = -80;
    if (c.x < -80) c.x = W + 80;
    const cy = groundSY * (1 - c.yf);
    ctx.fillStyle = "rgba(255,255,255,0.85)";
    const r = 16 * S * c.s;
    ctx.beginPath();
    ctx.arc(sx(c.x), cy, r, 0, Math.PI * 2);
    ctx.arc(sx(c.x) + r * 1.1, cy - r * 0.45, r * 1.15, 0, Math.PI * 2);
    ctx.arc(sx(c.x) + r * 2.2, cy, r * 0.95, 0, Math.PI * 2);
    ctx.arc(sx(c.x) + r * 1.1, cy + r * 0.25, r * 0.9, 0, Math.PI * 2);
    ctx.fill();
  }
}

function drawHills() {
  const layers = [
    { amp: 46, base: 70, color: "#b8d3c2", f: 0.006, ph: 1.3 },
    { amp: 28, base: 34, color: "#9cc4a2", f: 0.011, ph: 0.2 },
  ];
  for (const L of layers) {
    ctx.fillStyle = L.color;
    ctx.beginPath();
    ctx.moveTo(0, groundSY);
    for (let x = 0; x <= W; x += 10) {
      const h = L.base + L.amp * (0.5 + 0.5 * Math.sin(x * L.f + L.ph)) * (0.6 + 0.4 * Math.sin(x * L.f * 2.3 + L.ph * 2));
      ctx.lineTo(sx(x), sy(h));
    }
    ctx.lineTo(viewW, groundSY);
    ctx.closePath();
    ctx.fill();
  }
}

function drawGround() {
  ctx.fillStyle = "#9b7b55";
  ctx.fillRect(0, groundSY, viewW, viewH - groundSY);
  ctx.fillStyle = "#86683f";
  for (let x = 13; x < W; x += 47) {
    ctx.fillRect(sx(x), groundSY + 14 * S + ((x * 7) % 13) * S, 9 * S, 3 * S);
  }
  ctx.fillStyle = "#6fa35a";
  ctx.fillRect(0, groundSY - 1, viewW, 7 * S + 1);
  ctx.fillStyle = "#5d8f4a";
  ctx.fillRect(0, groundSY + 6 * S, viewW, 2 * S);
}

function drawZones() {
  if (!view || !canAct()) return;
  const cfg = view.state.config;
  const me = view.human_side;
  const [lo, hi] = cfg.x_range[me];
  ctx.fillStyle = "rgba(255,255,255,0.18)";
  ctx.fillRect(sx(lo - cfg.castle_w / 2), groundSY + 9 * S, (hi - lo + cfg.castle_w) * S, 4 * S);
}

function drawWall(dt) {
  const w = world.wall;
  const x0 = w.x - w.w / 2;
  if (w.hp > 0 && w.h > 0) {
    ctx.fillStyle = "#9d988e";
    ctx.fillRect(sx(x0), sy(w.h), w.w * S, w.h * S);
    ctx.strokeStyle = "rgba(60,55,48,0.35)";
    ctx.lineWidth = Math.max(1, 1 * S);
    const bh = 12;
    for (let y = 0, row = 0; y < w.h; y += bh, row++) {
      ctx.beginPath();
      ctx.moveTo(sx(x0), sy(y));
      ctx.lineTo(sx(x0 + w.w), sy(y));
      ctx.stroke();
      const off = row % 2 ? w.w / 2 : w.w / 4;
      for (let x = x0 + off; x < x0 + w.w; x += w.w / 2) {
        ctx.beginPath();
        ctx.moveTo(sx(x), sy(y));
        ctx.lineTo(sx(x), sy(Math.min(w.h, y + bh)));
        ctx.stroke();
      }
    }
    ctx.fillStyle = "#8a857b";
    ctx.fillRect(sx(x0 - 2), sy(w.h) - 4 * S, (w.w + 4) * S, 5 * S);
    const dmg = 1 - w.hp / view.state.config.wall_hp;
    if (dmg > 0.2) crack(w.x, w.h * 0.6, w.h * 0.35, dmg, 3);
  } else {
    ctx.fillStyle = "#8f8a80";
    for (let k = 0; k < 9; k++) {
      const rx = x0 - 10 + ((k * 17) % 46);
      const rh = 4 + ((k * 11) % 9);
      ctx.fillRect(sx(rx), sy(rh), 9 * S, rh * S);
    }
  }
}

function crack(cx, cy, len, amount, seed) {
  ctx.strokeStyle = `rgba(35,28,22,${0.25 + amount * 0.5})`;
  ctx.lineWidth = Math.max(1, 1.4 * S);
  ctx.beginPath();
  let x = cx, y = cy;
  ctx.moveTo(sx(x), sy(y));
  for (let k = 0; k < 5; k++) {
    x += ((((seed * 31 + k * 17) % 11) - 5) * len) / 22;
    y -= len / 5;
    ctx.lineTo(sx(x), sy(y));
  }
  ctx.stroke();
}

function drawCastle(side) {
  const cfg = view.state.config;
  const c = world.castles[side];
  const col = COLORS[side];
  const half = cfg.castle_w / 2, H = cfg.castle_h;
  const x0 = c.x - half;
  const bodyH = H - 12;
  // body
  ctx.fillStyle = col.main;
  ctx.fillRect(sx(x0), sy(bodyH), cfg.castle_w * S, bodyH * S);
  // side towers (slightly darker)
  ctx.fillStyle = col.dark;
  ctx.fillRect(sx(x0), sy(bodyH), 12 * S, bodyH * S);
  ctx.fillRect(sx(x0 + cfg.castle_w - 12), sy(bodyH), 12 * S, bodyH * S);
  // crenellations (merlons)
  const mw = cfg.castle_w / 7;
  for (let k = 0; k < 7; k += 2) {
    ctx.fillStyle = k === 0 || k === 6 ? col.dark : col.main;
    ctx.fillRect(sx(x0 + k * mw), sy(H), mw * S + 0.5, 12 * S + 0.5);
  }
  // door
  ctx.fillStyle = "#3a2a1c";
  const dw = 14, dh = 22;
  ctx.beginPath();
  ctx.moveTo(sx(c.x - dw / 2), sy(0));
  ctx.lineTo(sx(c.x - dw / 2), sy(dh - dw / 2));
  ctx.arc(sx(c.x), sy(dh - dw / 2), (dw / 2) * S, Math.PI, 0);
  ctx.lineTo(sx(c.x + dw / 2), sy(0));
  ctx.closePath();
  ctx.fill();
  // windows
  ctx.fillStyle = "#23201b";
  for (const wx of [c.x - 14, c.x + 14]) ctx.fillRect(sx(wx - 3), sy(50), 6 * S, 10 * S);
  ctx.fillRect(sx(c.x - 3), sy(58), 6 * S, 10 * S);
  // damage shading and cracks
  const dmg = 1 - c.hp / cfg.castle_hp;
  if (dmg > 0) {
    ctx.fillStyle = `rgba(20,15,10,${dmg * 0.35})`;
    ctx.fillRect(sx(x0), sy(H), cfg.castle_w * S, H * S);
  }
  if (dmg > 0.25) crack(c.x - 12, 64, 40, dmg, side + 1);
  if (dmg > 0.55) crack(c.x + 15, 46, 34, dmg, side + 5);
  // flag on a pole, fluttering with the wind
  const poleX = c.x, poleTop = H + 30;
  ctx.strokeStyle = "#4a4036";
  ctx.lineWidth = Math.max(1, 2 * S);
  ctx.beginPath();
  ctx.moveTo(sx(poleX), sy(H));
  ctx.lineTo(sx(poleX), sy(poleTop));
  ctx.stroke();
  const wind = world.wind;
  const dir = wind === 0 ? dirOf(side) * 0.35 : Math.sign(wind) * (0.45 + Math.abs(wind) / 10 * 0.55);
  const len = 22 * Math.abs(dir) + 6;
  const sgn = Math.sign(dir) || 1;
  const t = performance.now() / 1000;
  ctx.fillStyle = col.light;
  ctx.beginPath();
  ctx.moveTo(sx(poleX), sy(poleTop));
  const wave = Math.sin(t * (3 + Math.abs(wind) * 0.5) + side) * 2.5;
  ctx.quadraticCurveTo(sx(poleX + sgn * len * 0.5), sy(poleTop - 2 + wave), sx(poleX + sgn * len), sy(poleTop - 6 + wave * 0.5));
  ctx.quadraticCurveTo(sx(poleX + sgn * len * 0.5), sy(poleTop - 10 + wave), sx(poleX), sy(poleTop - 12));
  ctx.closePath();
  ctx.fill();
}

function drawGhost() {
  if (!view || !canAct() || sel.move === 0) return;
  const cfg = view.state.config;
  const me = view.human_side;
  const nx = movedX(sel.move);
  if (Math.abs(nx - world.castles[me].x) < 0.01) return;
  ctx.save();
  ctx.setLineDash([5, 4]);
  ctx.strokeStyle = "rgba(255,255,255,0.95)";
  ctx.fillStyle = "rgba(255,255,255,0.22)";
  ctx.lineWidth = 2;
  const x0 = nx - cfg.castle_w / 2;
  ctx.fillRect(sx(x0), sy(cfg.castle_h), cfg.castle_w * S, cfg.castle_h * S);
  ctx.strokeRect(sx(x0), sy(cfg.castle_h), cfg.castle_w * S, cfg.castle_h * S);
  ctx.restore();
}

function drawGuide() {
  if (!guide || !canAct() || guide.length < 2) return;
  ctx.save();
  ctx.fillStyle = "rgba(255,255,255,0.95)";
  ctx.strokeStyle = "rgba(60,50,40,0.35)";
  for (let k = 0; k < guide.length; k++) {
    const [x, y] = guide[k];
    const a = 1 - (k / guide.length) * 0.7;
    ctx.globalAlpha = a;
    ctx.beginPath();
    ctx.arc(sx(x), sy(y), Math.max(2, 3.2 * S), 0, Math.PI * 2);
    ctx.fill();
    ctx.stroke();
  }
  ctx.restore();
}

function drawTurnMarker() {
  if (!view || view.done) return;
  const side = view.state.current_player;
  const c = world.castles[side];
  const bob = Math.sin(performance.now() / 250) * 4;
  const y = sy(view.state.config.castle_h + 46) + bob;
  ctx.fillStyle = side === view.human_side ? "#f3c14b" : "#ffffff";
  ctx.strokeStyle = "rgba(60,40,20,0.5)";
  ctx.lineWidth = 1.5;
  ctx.beginPath();
  ctx.moveTo(sx(c.x) - 8, y - 10);
  ctx.lineTo(sx(c.x) + 8, y - 10);
  ctx.lineTo(sx(c.x), y);
  ctx.closePath();
  ctx.fill();
  ctx.stroke();
}

function drawWindGauge() {
  if (!world) return;
  const wind = world.wind;
  const cx = viewW / 2, cy = 26;
  ctx.save();
  ctx.fillStyle = "rgba(255,255,255,0.75)";
  roundRect(cx - 78, cy - 15, 156, 30, 15);
  ctx.fill();
  ctx.fillStyle = "#3a332a";
  ctx.font = "600 12px -apple-system, Segoe UI, sans-serif";
  ctx.textAlign = "center";
  ctx.textBaseline = "middle";
  ctx.fillText(wind === 0 ? "calm" : (wind > 0 ? "+" : "") + wind, cx, cy);
  const len = 6 + (Math.abs(wind) / 10) * 46;
  if (wind !== 0) {
    const s = Math.sign(wind);
    const x0 = cx + s * 18, x1 = x0 + s * len;
    ctx.strokeStyle = "#3a332a";
    ctx.lineWidth = 3;
    ctx.lineCap = "round";
    ctx.beginPath();
    ctx.moveTo(x0, cy);
    ctx.lineTo(x1, cy);
    ctx.moveTo(x1 - s * 7, cy - 6);
    ctx.lineTo(x1, cy);
    ctx.lineTo(x1 - s * 7, cy + 6);
    ctx.stroke();
  }
  ctx.restore();
}

function roundRect(x, y, w, h, r) {
  ctx.beginPath();
  ctx.moveTo(x + r, y);
  ctx.arcTo(x + w, y, x + w, y + h, r);
  ctx.arcTo(x + w, y + h, x, y + h, r);
  ctx.arcTo(x, y + h, x, y, r);
  ctx.arcTo(x, y, x + w, y, r);
  ctx.closePath();
}

function drawProjectile(now) {
  const p = projectile;
  if (!p) return;
  const pos = projectilePos(p, now);
  // trail
  ctx.save();
  ctx.strokeStyle = "rgba(255,255,255,0.7)";
  ctx.lineWidth = Math.max(1, 1.5 * S);
  ctx.setLineDash([3, 4]);
  ctx.beginPath();
  ctx.moveTo(sx(p.pts[0][0]), sy(p.pts[0][1]));
  for (let k = 1; k <= pos.i; k++) ctx.lineTo(sx(p.pts[k][0]), sy(p.pts[k][1]));
  ctx.lineTo(sx(pos.x), sy(pos.y));
  ctx.stroke();
  ctx.restore();
  const top = worldTop();
  if (pos.y > top - 4) {
    // off the top of the screen: marker with height
    ctx.fillStyle = "#3a332a";
    ctx.beginPath();
    ctx.moveTo(sx(pos.x), 4);
    ctx.lineTo(sx(pos.x) - 6, 14);
    ctx.lineTo(sx(pos.x) + 6, 14);
    ctx.closePath();
    ctx.fill();
  } else {
    drawMissile(p.shot.unit, sx(pos.x), sy(pos.y), -pos.ang);
  }
  if (pos.end) p.done();
}

function drawMissile(unit, x, y, ang) {
  ctx.save();
  ctx.translate(x, y);
  ctx.rotate(ang);
  const k = Math.max(0.7, S);
  if (unit === "trebuchet") {
    ctx.fillStyle = "#6e6a62";
    ctx.beginPath();
    ctx.arc(0, 0, 7 * k, 0, Math.PI * 2);
    ctx.fill();
    ctx.fillStyle = "#8f8a80";
    ctx.beginPath();
    ctx.arc(-2 * k, -2 * k, 3 * k, 0, Math.PI * 2);
    ctx.fill();
  } else if (unit === "ballista") {
    ctx.strokeStyle = "#4a3a2a";
    ctx.lineWidth = 3 * k;
    ctx.beginPath();
    ctx.moveTo(-14 * k, 0);
    ctx.lineTo(10 * k, 0);
    ctx.stroke();
    ctx.fillStyle = "#555";
    ctx.beginPath();
    ctx.moveTo(15 * k, 0);
    ctx.lineTo(8 * k, -4 * k);
    ctx.lineTo(8 * k, 4 * k);
    ctx.closePath();
    ctx.fill();
  } else {
    ctx.strokeStyle = "#5b4630";
    ctx.lineWidth = 1.8 * k;
    ctx.beginPath();
    ctx.moveTo(-10 * k, 0);
    ctx.lineTo(8 * k, 0);
    ctx.stroke();
    ctx.fillStyle = "#444";
    ctx.beginPath();
    ctx.moveTo(11 * k, 0);
    ctx.lineTo(6 * k, -3 * k);
    ctx.lineTo(6 * k, 3 * k);
    ctx.closePath();
    ctx.fill();
    ctx.fillStyle = "#e8e2d4";
    ctx.fillRect(-11 * k, -3 * k, 4 * k, 6 * k);
  }
  ctx.restore();
}

function drawEffects(dt) {
  const keep = [];
  for (const e of effects) {
    e.t += dt;
    const u = e.t / e.life;
    if (u >= 1) continue;
    keep.push(e);
    if (e.kind === "flash") {
      const r = e.r * (0.4 + 0.8 * u) * S;
      const g = ctx.createRadialGradient(sx(e.x), sy(e.y), 0, sx(e.x), sy(e.y), r);
      g.addColorStop(0, `rgba(255,245,200,${0.95 * (1 - u)})`);
      g.addColorStop(0.5, `rgba(255,170,60,${0.6 * (1 - u)})`);
      g.addColorStop(1, "rgba(255,120,40,0)");
      ctx.fillStyle = g;
      ctx.beginPath();
      ctx.arc(sx(e.x), sy(e.y), r, 0, Math.PI * 2);
      ctx.fill();
    } else if (e.kind === "particle") {
      e.vy -= 320 * dt;
      e.x += e.vx * dt;
      e.y = Math.max(0, e.y + e.vy * dt);
      ctx.globalAlpha = 1 - u;
      ctx.fillStyle = e.color;
      ctx.fillRect(sx(e.x), sy(e.y), e.size * S + 1, e.size * S + 1);
      ctx.globalAlpha = 1;
    } else if (e.kind === "text") {
      const y = sy(e.y + 40 * u);
      ctx.globalAlpha = u < 0.75 ? 1 : 1 - (u - 0.75) / 0.25;
      ctx.font = `800 ${Math.round(e.size * Math.max(0.8, S))}px -apple-system, Segoe UI, sans-serif`;
      ctx.textAlign = "center";
      ctx.lineWidth = 4;
      ctx.strokeStyle = "rgba(30,25,20,0.55)";
      ctx.strokeText(e.text, sx(e.x), y);
      ctx.fillStyle = e.color;
      ctx.fillText(e.text, sx(e.x), y);
      ctx.globalAlpha = 1;
    }
  }
  effects = keep;
}

function drawDrag() {
  if (!drag) return;
  ctx.save();
  ctx.strokeStyle = "rgba(243,193,75,0.95)";
  ctx.lineWidth = 3;
  ctx.setLineDash([8, 6]);
  ctx.beginPath();
  ctx.moveTo(sx(drag.ox), sy(drag.oy));
  ctx.lineTo(sx(drag.x), sy(drag.y));
  ctx.stroke();
  ctx.setLineDash([]);
  ctx.font = "700 13px -apple-system, Segoe UI, sans-serif";
  ctx.fillStyle = "#2a2620";
  ctx.textAlign = "left";
  ctx.fillText(`${sel.angle}°  ${sel.power}%`, sx(drag.x) + 10, sy(drag.y) - 8);
  ctx.restore();
}

let lastFrame = performance.now();
function frame(now) {
  requestAnimationFrame(frame);
  try { draw(now); } catch (e) { console.error(e && e.stack ? e.stack : e); }
}

function draw(now) {
  const dt = Math.min(0.05, (now - lastFrame) / 1000);
  lastFrame = now;
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  ctx.clearRect(0, 0, viewW, viewH);
  let ox = 0, oy = 0;
  if (shake > 0.1) {
    ox = (Math.random() - 0.5) * shake;
    oy = (Math.random() - 0.5) * shake;
    shake *= Math.pow(0.02, dt);
  }
  ctx.translate(ox, oy);
  drawSky();
  drawClouds(dt);
  drawHills();
  if (world && view) {
    drawGround();
    drawZones();
    drawWall(dt);
    drawCastle(0);
    drawCastle(1);
    drawGhost();
    drawGuide();
    drawTurnMarker();
    drawProjectile(now);
    drawEffects(dt);
    drawDrag();
    drawWindGauge();
  } else {
    drawGround();
  }
}

// ------------------------------------------------------------------ input

function toWorld(ev) {
  const r = canvas.getBoundingClientRect();
  const x = (ev.clientX - r.left) / S;
  const y = (groundSY - (ev.clientY - r.top)) / S;
  return { x, y };
}

function aimFromPoint(p) {
  const me = view.human_side;
  const ox = movedX(sel.move), oy = view.state.config.castle_h;
  const dx = (p.x - ox) * dirOf(me);
  const dy = p.y - oy;
  let ang = (Math.atan2(dy, dx) * 180) / Math.PI;
  ang = Math.max(0, Math.min(90, ang));
  const len = Math.hypot(dx, dy);
  setAim(ang, len * POWER_PER_WORLD);
  drag = { ox, oy, x: p.x, y: p.y };
}

canvas.addEventListener("pointerdown", (ev) => {
  if (!canAct()) return;
  const p = toWorld(ev);
  const me = view.human_side;
  const ox = movedX(sel.move), oy = view.state.config.castle_h;
  if (Math.hypot(p.x - ox, p.y - oy) > 90) return; // start the drag on/near your castle
  canvas.setPointerCapture(ev.pointerId);
  drag = { ox, oy, x: p.x, y: p.y, me };
});
canvas.addEventListener("pointermove", (ev) => {
  if (!drag) {
    if (canAct()) {
      const p = toWorld(ev);
      const near = Math.hypot(p.x - movedX(sel.move), p.y - view.state.config.castle_h) <= 90;
      canvas.style.cursor = near ? "crosshair" : "default";
    }
    return;
  }
  aimFromPoint(toWorld(ev));
});
const endDrag = () => { drag = null; };
canvas.addEventListener("pointerup", endDrag);
canvas.addEventListener("pointercancel", endDrag);

for (const k of ["angle", "power"]) {
  $(k).addEventListener("input", () => setAim(k === "angle" ? +$(k).value : sel.angle, k === "power" ? +$(k).value : sel.power));
  $(k + "-num").addEventListener("change", () => {
    const v = Number($(k + "-num").value);
    if (Number.isFinite(v)) setAim(k === "angle" ? v : sel.angle, k === "power" ? v : sel.power);
  });
}

window.addEventListener("keydown", (ev) => {
  if (!$("start").classList.contains("hidden")) {
    if (ev.key === "Enter") startGame();
    return;
  }
  const tag = ev.target && ev.target.tagName;
  const typing = tag === "INPUT" && ev.target.type !== "range";
  if (typing) {
    if (ev.key === "Enter") ev.target.blur();
    return;
  }
  if (!canAct()) return;
  const step = ev.shiftKey ? 5 : 1;
  let handled = true;
  switch (ev.key) {
    case "ArrowLeft": setAim(sel.angle - step, sel.power); break;
    case "ArrowRight": setAim(sel.angle + step, sel.power); break;
    case "ArrowUp": setAim(sel.angle, sel.power + step); break;
    case "ArrowDown": setAim(sel.angle, sel.power - step); break;
    case "1": case "2": case "3": selectUnit(UNIT_ORDER[Number(ev.key) - 1]); break;
    case " ": fire(); break;
    default: handled = false;
  }
  if (handled) ev.preventDefault();
});

$("btn-fire").onclick = fire;
$("btn-start").onclick = startGame;
$("btn-menu").onclick = showStart;
$("btn-error-menu").onclick = () => { hideError(); showStart(); };
$("btn-settings").onclick = showStart;
$("btn-again").onclick = () => { $("gameover").classList.add("hidden"); startGame(); };
$("btn-retry").onclick = () => { const f = retryFn; hideError(); if (f) f(); };
window.addEventListener("resize", resize);

resize();
showStart();
requestAnimationFrame(frame);
