// The demo's pretend server and pretend TV (see dev/demo). It takes the place of the page's
// WebSocket, so the page itself is exactly the app's. Everything here is made up, and nothing
// leaves the page: its Content-Security-Policy forbids every connection.
"use strict";
window.webkit = { messageHandlers: { ftvr: {} } };   // (the page checks that it runs in the app)

const demo = (() => {
  const tv = document.createElement("canvas"); tv.width = 1920; tv.height = 1080;
  const g = tv.getContext("2d");
  const APPS = [["Movies", "#d1495b"], ["Music", "#7b5cd6"], ["Photos", "#2f9e8f"], ["Weather", "#3b82c4"], ["Games", "#d98324"], ["Radio", "#8a5a83"]];
  const SHOWS = [["Harbor Lights", "#25506e"], ["The Long Orbit", "#4a3b78"], ["Bread & Salt", "#8a5a2b"], ["Quiet Forest", "#2d6047"], ["Night Bus", "#5b2d44"]];
  const KEY_APPS = { "com.netflix.ninja": "Netflix", "com.amazon.firebat": "Prime Video", "com.amazon.firetv.youtube": "YouTube", "com.disney.disneyplus": "Disney+" };
  const TOP = ["Search", "Home", "Settings"];
  const SET = ["Network", "Display & Sounds", "Applications", "My Fire TV", "Accessibility", "Help"];
  let sock = null, screen = "home", row = 0, col = 0, app = null, query = "", playing = true, at = 0.2, vol = 20, muted = false,
    volUntil = 0, asleep = false, connected = true, moveUntil = 0, stillTimer = null, installed = APPS.map(a => a[0]), scale = 0;
  const scripts = { "movie night": 'home\nopen "Movies"\nwait 1\nplay' };
  let runner = 0, rec = null, quality = "smooth", audio = "off", stills = true, setupState;

  const say = m => sock && sock.onmessage && setTimeout(() => sock.onmessage({ data: typeof m === "string" || m instanceof ArrayBuffer ? m : JSON.stringify(m) }), 0);
  const wait = ms => new Promise(ok => setTimeout(ok, ms));

  // ---- the pretend TV's picture
  function tile(x, y, w, h, color, label, on) {
    const k = on ? 1 + 0.06 * scale : 1, W = w * k, H = h * k, X = x - (W - w) / 2, Y = y - (H - h) / 2;
    const f = g.createLinearGradient(X, Y, X + W, Y + H); f.addColorStop(0, color); f.addColorStop(1, "#12141a");
    g.fillStyle = f; g.beginPath(); g.roundRect(X, Y, W, H, 18); g.fill();
    if (on) { g.strokeStyle = "#fff"; g.lineWidth = 6; g.stroke(); }
    text(label, X + 26, Y + H - 28, 34, 600);
  }
  function text(s, x, y, size, weight = 400, color = "#f1f3f6", align = "left") {
    g.font = `${weight} ${size}px -apple-system, "Segoe UI", sans-serif`; g.fillStyle = color; g.textAlign = align; g.fillText(s, x, y); }
  const rows = () => screen === "settings" ? [SET.slice(0, 3), SET.slice(3)] : screen === "search" ? [found()]
    : [installed.map(n => [n, (APPS.find(a => a[0] === n) || [0, "#555"])[1]]), SHOWS];
  const found = () => [...installed.map(n => [n, APPS.find(a => a[0] === n)[1]]), ...SHOWS].filter(a => a[0].toLowerCase().includes(query.toLowerCase())).slice(0, 5);
  const boxes = () => {   // everything that can be clicked: [row, col, x, y, w, h, label]
    const out = [];
    if (screen === "home") TOP.forEach((t, i) => out.push([-1, i, 90 + i * 230, 50, 200, 70, t]));
    const [top, w, h, gap] = screen === "settings" ? [260, 540, 200, 40] : screen === "search" ? [420, 330, 220, 26] : [430, 330, 210, 26];
    if (screen !== "app" && screen !== "hdmi") rows().forEach((r, y) => r.forEach((t, x) =>
      out.push([y, x, 90 + x * (w + gap), top + y * (h + (screen === "home" ? 110 : gap)), w, h, Array.isArray(t) ? t[0] : t])));
    return out;
  };
  function draw() {
    const now = performance.now();
    g.fillStyle = "#0b0d12"; g.fillRect(0, 0, 1920, 1080);
    if (screen === "app") {
      const c = app[1], t = playing ? now / 1000 : 0;
      const sky = g.createLinearGradient(0, 0, 0, 1080); sky.addColorStop(0, c); sky.addColorStop(1, "#0d0f15"); g.fillStyle = sky; g.fillRect(0, 0, 1920, 1080);
      g.fillStyle = "rgba(255,236,200,.9)"; g.beginPath(); g.arc(300 + 1300 * at, 380 - 160 * Math.sin(at * Math.PI), 70, 0, 7); g.fill();
      for (let l = 0; l < 3; l++) { g.fillStyle = `rgba(8,10,16,${.35 + l * .2})`; g.beginPath(); g.moveTo(0, 1080);
        for (let x = 0; x <= 1920; x += 40) g.lineTo(x, 700 + l * 100 + 50 * Math.sin(x / (260 - l * 50) + t * (.3 + l * .3) + l * 2)); g.lineTo(1920, 1080); g.fill(); }
      text(app[0], 90, 130, 58, 700); text("A pretend app: nothing here is real", 90, 180, 30, 400, "#cfd5df");
      g.fillStyle = "rgba(255,255,255,.25)"; g.fillRect(90, 990, 1740, 8); g.fillStyle = "#fff"; g.fillRect(90, 990, 1740 * at, 8);
      text(playing ? "Playing" : "Paused", 90, 960, 32, 600);
    } else if (screen === "hdmi") { text("HDMI 1", 960, 520, 70, 700, "#fff", "center"); text("A pretend game console", 960, 580, 32, 400, "#9aa3b2", "center"); }
    else {
      if (screen === "home") { text("Good evening", 90, 250, 62, 700); text("This TV is only drawn. Try the arrows, a click, or typing.", 90, 305, 32, 400, "#9aa3b2");
        text("Your apps", 90, 400, 34, 600, "#cfd5df"); text("Keep watching", 90, 720, 34, 600, "#cfd5df"); }
      if (screen === "settings") text("Settings", 90, 170, 62, 700);
      if (screen === "search") { text("Search", 90, 150, 34, 600, "#9aa3b2"); g.fillStyle = "#1b1f28"; g.beginPath(); g.roundRect(90, 190, 1740, 110, 20); g.fill();
        text(query + "|", 130, 262, 50, 600); if (!found().length) text("Nothing found", 90, 460, 36, 400, "#9aa3b2"); }
      for (const [y, x, X, Y, w, h, label] of boxes()) {
        const on = y === row && x === col;
        if (y < 0) { if (on) { g.fillStyle = "#f1f3f6"; g.beginPath(); g.roundRect(X, Y, w, h, 35); g.fill(); }
          text(label, X + w / 2, Y + 46, 32, 600, on ? "#111" : "#cfd5df", "center"); }
        else tile(X, Y, w, h, screen === "settings" ? "#2b3444" : (rows()[y][x] || [])[1] || "#444", label, on);
      }
    }
    if (now < volUntil) { g.fillStyle = "rgba(15,17,22,.92)"; g.beginPath(); g.roundRect(660, 70, 600, 90, 45); g.fill();
      text(muted ? "Muted" : "Volume " + vol, 710, 127, 34, 600); g.fillStyle = "#3a4150"; g.fillRect(930, 110, 280, 10); g.fillStyle = "#fff"; g.fillRect(930, 110, muted ? 0 : 280 * vol / 100, 10); }
    if (asleep) { g.fillStyle = "#000"; g.fillRect(0, 0, 1920, 1080); }
  }
  // While something moves, pictures go straight to the page's canvas; then one sharp still, like the app.
  let running = false, last = 0;
  function moving() { return performance.now() < Math.max(moveUntil, volUntil) || screen === "app" && playing && !asleep; }
  function loop(now) {
    if (!connected || !sock) { running = false; return; }
    if (now - last > 21) {   // about 45 a second, as at 540p
      if (screen === "app" && playing) at = (at + (now - last) / 60000) % 1;
      last = now; scale = Math.min(1, scale + .16); draw();
      if (stillShown) { liveGen++; setStill(false); }
      ctx.drawImage(tv, 0, 0, cv.width, cv.height); frames++;
    }
    if (moving() || scale < 1) requestAnimationFrame(loop);
    else { running = false; clearTimeout(stillTimer); if (stills) stillTimer = setTimeout(still, 450); }
  }
  function move() { moveUntil = performance.now() + 250; clearTimeout(stillTimer); if (!running) { running = true; last = performance.now() - 30; requestAnimationFrame(loop); } }
  function still() { draw(); tv.toBlob(async b => { const d = new Uint8Array(await b.arrayBuffer()), m = new Uint8Array(9 + d.length); m[0] = 2; m.set(d, 9); if (!running) say(m.buffer); }, "image/jpeg", .9); }

  // ---- what the TV does
  function front() {
    const [p, l] = screen === "app" ? ["demo.app." + app[0].toLowerCase().replace(/\W/g, ""), app[0]] : screen === "hdmi" ? ["demo.hdmi", "HDMI 1"]
      : ["demo.home", { home: "Home", search: "Search", settings: "Settings" }[screen]];
    say({ t: "fg", pkg: p, label: l, mode: "dpad", part: screen !== "app" });
  }
  function go(s, r = 0, c = 0) { screen = s; row = r; col = c; scale = 0; front(); move(); }
  function open(name) { const a = [...APPS, ...SHOWS].find(x => x[0].toLowerCase() === name.toLowerCase()) || Object.values(KEY_APPS).filter(n => n.toLowerCase() === name.toLowerCase()).map(n => [n, "#3d4657"])[0];
    if (!a) return false; wake(); app = a; playing = true; go("app"); return true; }
  function ok() {
    if (screen === "app") { playing = !playing; move(); return; }
    const b = boxes().find(x => x[0] === row && x[1] === col); if (!b) return;
    if (row < 0) { if (b[6] === "Search") { query = ""; go("search"); } else if (b[6] === "Settings") go("settings"); else go("home"); }
    else if (screen === "settings") say({ t: "nav", m: b[6] + ": just a picture in this demo" });
    else open(b[6]);
  }
  function step(dx, dy) {
    if (screen === "app") { if (dx) { at = Math.max(0, Math.min(.999, at + dx * .03)); } move(); return; }
    const n = rows(), low = screen === "home" ? -1 : 0;
    row = Math.max(low, Math.min(n.length - 1, row + dy)); col = Math.max(0, Math.min((row < 0 ? TOP : n[row]).length - 1, col + dx)); scale = 0; move();
  }
  function wake() { if (asleep) { asleep = false; say({ t: "sleep", on: false }); move(); } }
  function key(c) {
    if (c === 224) return wake();
    if (c === 26 || c === 223) { if (asleep) wake(); else { asleep = true; say({ t: "sleep", on: true }); move(); } return; }
    if (asleep) return;
    if (c >= 19 && c <= 22) step(c === 21 ? -1 : c === 22 ? 1 : 0, c === 19 ? -1 : c === 20 ? 1 : 0);
    else if (c === 23 || c === 66) ok();
    else if (c === 3) go("home"); else if (c === 4) go("home", screen === "home" ? 0 : row > 1 ? 0 : row, screen === "home" ? 0 : col);
    else if (c === 24 || c === 25) { vol = Math.max(0, Math.min(100, vol + (c === 24 ? 2 : -2))); muted = false; volUntil = performance.now() + 1500; move(); }
    else if (c === 164) { muted = !muted; volUntil = performance.now() + 1500; move(); }
    else if (c === 85 && screen === "app") { playing = !playing; move(); }
    else if (c === 89 || c === 90) step(c === 89 ? -1 : 1, 0);
    else if (c === 67 && screen === "search") { query = query.slice(0, -1); move(); }
    else if (c === 178) go("hdmi");
    else if (c === 176) go("settings");
    else say({ t: "nav", m: "That button does nothing on the pretend TV" });
  }
  function type(s) { if (screen !== "search") { query = ""; go("search"); } query = (query + s).slice(0, 40); row = col = 0; move(); }

  // ---- the panels
  const icon = ([n, c]) => { const k = document.createElement("canvas"); k.width = k.height = 96; const x = k.getContext("2d"); x.fillStyle = c; x.fillRect(0, 0, 96, 96);
    x.fillStyle = "#fff"; x.font = "700 52px sans-serif"; x.textAlign = "center"; x.fillText(n[0], 48, 66); return k.toDataURL().split(",")[1]; };
  const apps = () => say({ t: "allapps", apps: APPS.filter(a => installed.includes(a[0])).map((a, i) => ({ p: "demo.app." + a[0].toLowerCase(), l: a[0], i: icon(a), ...(i > 2 ? { u: 1 } : {}) })) });
  const info = () => say({ ...DEMO_INFO, t: "info", saved: Math.floor(Date.now() / 1000) });
  const routes = () => say({ t: "routes", home: setupState.home ? true : null, tailscale: setupState.tailscale ? true : null, active: connected ? "home" : "", via: "auto",
    unset: ["home", "tailscale"].filter(k => !setupState[k]) });
  const near = (a, b) => a + Math.round(Math.random() * b);

  // ---- the guided setup: the same steps, with nothing behind them
  const setupMsg = more => { Object.assign(setupState, more); say({ t: "setup", ...setupState, live: connected }); };
  const NONE = { adb: true, busy: "", text: "", err: "", found: null, asking: false, tv: "", home: "192.0.2.44:5555", tailscale: "", ts: {} };
  setupState = { ...NONE };
  let job = 0;
  async function load(what, total, mine) { for (let d = 0; d <= 10; d++) { if (mine !== job) return false; setupMsg({ text: `Downloading ${what}: ${Math.round(total * d / 10)} of ${total} MB` }); await wait(130); } return true; }
  async function setup(a, addr) {
    const mine = ++job, s = setupState, end = m => { if (mine === job) setupMsg({ busy: "", text: "", ...m }); };
    if (["adb", "find", "use", "tsmac", "tstv"].includes(a)) setupMsg({ busy: a, err: "", asking: false, text: "" });
    if (a === "adb") { if (await load("ADB", 17, mine)) end({ adb: true }); }
    else if (a === "find") { setupMsg({ found: null, text: "Looking for TVs..." }); await wait(1500); end({ found: ["192.0.2.44:5555", "192.0.2.51:5555"] }); }
    else if (a === "use") {
      setupMsg({ tv: "", text: "Connecting..." }); await wait(900); if (mine !== job) return;
      setupMsg({ asking: true }); await wait(3500); if (mine !== job) return;   // (someone presses Allow)
      connected = true;
      if (/^100\./.test(addr)) end({ asking: false, tv: "Pretend TV", tailscale: "100.64.0.10:5555" }); else end({ asking: false, tv: "Pretend TV", home: "192.0.2.44:5555" });
      online();
    } else if (a === "stop") setupMsg({ busy: "", asking: false });
    else if (a === "tsmac") { if (await load("Tailscale", 23, mine)) end({ ts: { ...s.ts, mac: "login" } }); }
    else if (a === "tsopen") { await wait(1200); end({ ts: { ...s.ts, mac: "on" } }); linked(); }
    else if (a === "tstv") { if (await load("Tailscale", 108, mine)) { setupMsg({ text: "Installing Tailscale on the TV..." }); await wait(900); end({ ts: { ...s.ts, tv: true } }); } }
    else if (a === "tstvopen") { await wait(1200); end({ ts: { ...s.ts, addr: "100.64.0.10" } }); linked(); }
    else if (a === "forget") { setupMsg({ tailscale: "", ts: { mac: "none", tv: false, addr: "" } }); routes(); }
  }
  function linked() { const t = setupState.ts; if (t.mac === "on" && t.addr) { setupMsg({ ts: { ...t, reach: true }, tailscale: "100.64.0.10:5555" }); routes(); } }
  function online() { say({ t: "status", s: "live", m: "Connected" }); say({ t: "away", why: "" }); routes(); front();
    setTimeout(() => { cov.stale = false; showCover(); move(); }, 30); }
  function fresh() {   // as on a Mac that never had the app
    job++; connected = false; setupState = { ...NONE, adb: false, home: "", ts: { mac: "none", tv: false, addr: "" } };
    closeSetup(); setupMsg({}); routes(); say({ t: "status", s: "", m: "No TV yet" }); say({ t: "away", why: "setup" });
  }
  function skip() { job++; connected = true; setupState = { ...NONE, ts: { mac: "none", tv: false, addr: "" } }; setupMsg({}); online(); closeSetup(); }

  const nameOf = p => KEY_APPS[p] || (APPS.find(a => "demo.app." + a[0].toLowerCase() === p) || [""])[0];

  // ---- a few script commands
  const KEYNAMES = { up: 19, down: 20, left: 21, right: 22, ok: 23, home: 3, back: 4, play: 85, sleep: 223, mute: 164 };
  async function run(src) {
    const mine = ++runner, out = m => say({ t: "script", m }); say({ t: "script", state: "running" }); await wait(50);
    for (const line of src.split(/[\n;]/).map(l => l.trim()).filter(l => l && !l.startsWith("#"))) {
      if (mine !== runner) return;
      const [, w, rest] = line.match(/^(\S+)\s*(.*)$/), arg = rest.replace(/^"|"$/g, ""); out(line);
      if (w in KEYNAMES) for (let i = 0; i < Math.min(20, +rest || 1); i++) { key(KEYNAMES[w]); await wait(180); }
      else if (w === "wait") await wait(Math.min(10, parseFloat(rest) || 1) * 1000);
      else if (w === "type") type(arg);
      else if (w === "look") boxes().forEach(b => out(`  ${b[0] === row && b[1] === col ? ">" : " "} ${b[6]}`));
      else if (w === "open" || w === "click") { if (w === "click") { const b = boxes().find(x => x[6].toLowerCase() === arg.toLowerCase()); if (b) { click(b[2] + 5, b[3] + 5); await wait(400); continue; } }
        if (!open(arg)) { out(`error: no "${arg}" on the pretend TV`); break; } }
      else { out(`error: the demo doesn't know "${w}" (the app does)`); break; }
      await wait(250);
    }
    if (mine === runner) { out("done"); say({ t: "script", state: "idle" }); }
  }
  function click(x, y) { const b = boxes().find(b => x >= b[2] && x <= b[2] + b[4] && y >= b[3] && y <= b[3] + b[5]);
    if (screen === "app") ok(); else if (b) { row = b[0]; col = b[1]; scale = 0; move(); setTimeout(ok, 160); } }
  function record(m) { const n = Object.keys(KEYNAMES).find(k => KEYNAMES[k] === m.c);
    const line = m.t === "enter" ? "ok" : m.t === "key" ? n : m.t === "text" ? `type "${m.s}"` : m.t === "launch" ? `open "${nameOf(m.p)}"` : ""; if (line) say({ t: "rec", line }); }

  let turn = 0;
  function on(m) {
    if (rec) record(m);
    const input = ["key", "enter", "text", "click", "wheel", "search", "launch", "system", "input", "touch"].includes(m.t);
    if (input && !connected) return;
    if (m.t === "key") key(m.c); else if (m.t === "enter") key(23); else if (m.t === "text") { if (!asleep) type(m.s); }
    else if (m.t === "click") click(m.x, m.y);
    else if (m.t === "wheel") { turn += m.dy || 0; if (Math.abs(turn) > 60) { step(0, turn > 0 ? 1 : -1); turn = 0; } }
    else if (m.t === "launch") open(nameOf(m.p));
    else if (m.t === "search") { wake(); query = ""; go("search"); }
    else if (m.t === "system") { wake(); if (m.a === "settings" || m.a === "quick") go("settings"); else say({ t: "nav", m: "Not on the pretend TV" }); }
    else if (m.t === "input") { wake(); go("hdmi"); }
    else if (m.t === "allapps") apps();
    else if (m.t === "uninstall") { const a = APPS.find(a => "demo.app." + a[0].toLowerCase() === m.p); if (a) { installed = installed.filter(n => n !== a[0]); say({ t: "nav", m: a[0] + " uninstalled" }); apps(); if (screen === "home") { col = 0; move(); } } }
    else if (m.t === "closeapp") go("home");
    else if (m.t === "inputs") say({ t: "inputs", list: [{ id: "1", name: "HDMI 1", plugged: true }] });
    else if (m.t === "health") say({ t: "health", wifi: { rssi: near(-58, 6), ssid: "Example Wi-Fi", ghz: 5.2, mbps: 866 }, storage: { free: 7.4e9, total: 16e9 }, memory: { free: 6.6e8, total: 2.5e9 }, uptime: 93000, route: "home network" });
    else if (m.t === "info") info(); else if (m.t === "raw") say({ t: "raw", raw: DEMO_INFO.raw });
    else if (m.t === "xray") say({ t: "xray", w: 3840, h: 2160, hz: 60, app: screen === "app" ? app[0] : "Home", appk: 212000, totalk: 2451288, availk: near(650000, 40000), rssi: -56, ch: 149,
      bps: running ? near(4200000, 900000) : 900, cpu: running ? near(48, 20) : near(9, 6), temp: 58, hot: 0, vh: { sharp: 1080, balanced: 720, smooth: 540 }[quality], fps: running ? near(43, 4) : 0, behind: running ? .1 : null });
    else if (m.t === "quality") { quality = m.q; say({ t: "quality", q: quality }); }
    else if (m.t === "audio") { audio = m.mode; say({ t: "audio", mode: audio }); }
    else if (m.t === "stills") { stills = m.on; say({ t: "stills", on: stills }); if (stills) still(); }
    else if (m.t === "setup" && m.a !== "look") setup(m.a, m.addr || ""); else if (m.t === "setup") setupMsg({});
    else if (m.t === "run") run(m.src); else if (m.t === "stopscript") { runner++; say({ t: "script", m: "stopped" }); say({ t: "script", state: "idle" }); }
    else if (m.t === "scripts" || m.t === "savescript" || m.t === "delscript") {
      const r = { t: "scripts" }; if (m.t === "savescript") { scripts[m.n] = m.src; r.saved = m.n; } if (m.t === "delscript") { delete scripts[m.n]; r.gone = m.n; }
      say({ ...r, list: Object.entries(scripts).map(([n, s]) => ({ n, s })) }); }
    else if (m.t === "record") { rec = m.on; if (!m.on) say({ t: "rec", off: true }); }
    else if (m.t === "reboot") { connected = false; say({ t: "status", s: "reconnecting", m: "Lost the TV. Reconnecting..." }); say({ t: "away", why: "gone" });
      setTimeout(() => { connected = true; screen = "home"; row = col = 0; online(); }, 4000); }
  }
  class Pretend {
    constructor() { sock = this; this.readyState = 0; setTimeout(() => { this.readyState = 1; this.onopen(); this.hello(); }, 60); }
    send(s) { on(JSON.parse(s)); }
    hello() { say({ t: "hello", run: "demo" }); say({ t: "apps", remote: "full", installed: [...Object.keys(KEY_APPS), ...APPS.map(a => "demo.app." + a[0].toLowerCase())] }); say({ t: "quality", q: quality }); say({ t: "stills", on: true });
      say({ t: "shortdelay", on: true, fast: true }); say({ t: "audio", mode: audio }); setupState.ts = { mac: "none", tv: false, addr: "" }; setupMsg({}); online();
      if (location.hash === "#setup") setTimeout(fresh, 100); }
  }
  window.WebSocket = Pretend;
  window.fetch = async () => { draw(); return new Response(await new Promise(ok => tv.toBlob(ok, "image/png"))); };   // (the screenshot button)
  return { fresh, skip, tv, state: () => ({ screen, row, col, query, asleep, connected, playing, app: app && app[0], home: setupState.home, tailscale: setupState.tailscale }) };
})();

addEventListener("DOMContentLoaded", () => {
  const bar = document.createElement("div"); bar.id = "demobar";
  bar.innerHTML = '<span><b>Demo.</b> The TV is only drawn, and nothing leaves this page.</span><button></button>';
  const b = bar.querySelector("button"), label = () => b.textContent = !demo.state().connected ? "Skip the setup" : "Try the setup";
  b.onclick = () => { !demo.state().connected ? demo.skip() : demo.fresh(); setTimeout(label, 50); };
  document.body.append(bar); setInterval(label, 300);
});
