// What the page's buttons, keys and menus do, on the stand-in browser of fake_page.js.
// Only behaviour that would hurt if it broke; not how things look or are worded.
// Run by test_page.py, which gives the page on stdin and reads the results.
"use strict";
const { openPage } = require("./fake_page.js");
const PAGE = require("fs").readFileSync(0, "utf8");
const cut = PAGE.indexOf("<script>"), JS = PAGE.slice(cut + 8, PAGE.indexOf("</script>")), HTML = PAGE.slice(0, cut);
const results = [], pages = [];
const same = (a, b) => JSON.stringify(a) === JSON.stringify(b);
const check = (name, ok, got = "") => results.push([name, !!ok, typeof got === "string" ? got : JSON.stringify(got)]);
const open = opts => { const p = openPage(HTML, JS, opts); pages.push(p); return p; };
const wait = ms => new Promise(r => setTimeout(r, ms));
const APPS = [{ p: "a.mine", l: "Mine", u: 1 }, { p: "com.tailscale.ipn", l: "Tailscale", k: "it connects this Mac" }, { p: "a.tv", l: "Built in" }];

const tests = {
  opening() {
    const out = open({ app: false });
    check("outside the app: no connection to the server", !out.sockets.length && /not in the app/.test(out.error), String(out.error));
    const p = open();
    check("the page's script runs", !p.error, String(p.error && p.error.stack));
    check("connects with the token, and says it is in view", p.sockets[0].url === "ws://127.0.0.1:1/ws?t=tok%2Ben" && same(p.sent[0], { t: "visible", on: true }), p.sent);
    p.document.hidden = true; let got = p.took(() => p.fire(p.document, "visibilitychange"));
    check("hidden: tells the server, which lets the TV rest", same(got, [{ t: "visible", on: false }]), got);
    p.say({ t: "hello", run: "one" }); p.say({ t: "hello", run: "one" });
    check("the same server again: no reload", !p.reloaded);
    p.say({ t: "hello", run: "two" }); check("a new server version: the page reloads", p.reloaded);
  },
  async remote() {
    const p = open(), buttons = p.document.querySelectorAll("#remote [data-k]");
    check("the remote's buttons are found", buttons.length > 15, buttons.length);
    const wrong = buttons.filter(b => !same(p.took(() => p.press(b)), [{ t: "key", c: +b.dataset.k }]));
    check("every button sends its own key, once", !wrong.length, wrong.map(b => b.title));
    const key = title => (buttons.find(b => b.title === title) || { dataset: {} }).dataset.k;
    const want = { Up: 19, Down: 20, Left: 21, Right: 22, OK: 23, Back: 4, Home: 3, Menu: 82, Mute: 164, "Volume up": 24, "Volume down": 25, "Play / pause": 85, "Live TV": 170 };
    check("the keys are the right ones", Object.entries(want).every(([t, k]) => +key(t) === k), Object.keys(want).filter(t => +key(t) !== want[t]));
    const vol = buttons.find(b => b.title === "Volume up"), ok = buttons.find(b => b.title === "OK");
    p.sent.length = 0;
    p.fire(vol, "pointerdown");
    for (let i = 0; i < 60 && p.sent.length < 2; i++) await wait(50);   // up to 3 s: a busy machine's timers run late
    const held = p.sent.length;
    p.fire(p.window, "blur"); await wait(250);
    check("a held volume button repeats, and stops when the window loses the focus", held >= 2 && p.sent.length - held <= 1, [held, p.sent.length]);
    p.sent.length = 0; p.fire(ok, "pointerdown"); await wait(700); p.fire(ok, "pointerup");
    check("OK held doesn't repeat", p.sent.length === 1, p.sent);
    p.say({ t: "apps", installed: ["com.netflix.ninja"], remote: "full" });
    const app = n => p.document.querySelectorAll("#remote [data-slot]").find(b => b.title.startsWith(n));
    const launched = b => p.took(() => p.press(b)).filter(m => m.t === "launch");
    check("an app button: opens it if the TV has it, else asks for another app",
      same(launched(app("Netflix")), [{ t: "launch", p: "com.netflix.ninja" }]) && !launched(app("Disney")).length && !p.$("pickbar").hidden);
    p.say({ t: "allapps", apps: APPS });
    const chosen = p.took(() => p.press(p.$("applist").children.find(b => b.textContent.includes("Mine"))));
    check("...choosing one only sets the button, for next time too", !chosen.filter(m => m.t === "launch").length && app("Mine")
      && open({ stored: Object.fromEntries(p.stored) }).document.querySelectorAll("#remote [data-slot]").some(b => b.title.startsWith("Mine")), chosen);
    const odd = open({ stored: { appButtons: JSON.stringify([{ p: "a.odd", l: "<img src=x onerror=1>" }, null, null, null, null]) } });
    check("an app's name on the remote is text, never part of the page",
      odd.$("remote").textContent.includes("<img src=x") && !odd.$("remote").querySelectorAll("img").length);
  },
  keyboard() {
    const p = open(), got = (k, more) => p.took(() => p.key(k, more));
    const want = { ArrowUp: 19, ArrowDown: 20, ArrowLeft: 21, ArrowRight: 22, Escape: 4, Backspace: 67 };
    const wrong = Object.entries(want).filter(([k, c]) => !same(got(k), [{ t: "key", c }]));
    check("arrows, Esc and Backspace", !wrong.length, wrong);
    check("Enter asks for OK or Next", same(got("Enter"), [{ t: "enter" }]));
    check("letters are typed", same(got("a"), [{ t: "text", s: "a" }]) && same(got("\u0439"), [{ t: "text", s: "\u0439" }]));
    check("Ctrl-H is Home, on a Russian layout too", same(got("h", { ctrlKey: true }), [{ t: "key", c: 3 }]) && same(got("\u0440", { ctrlKey: true, code: "KeyH" }), [{ t: "key", c: 3 }]));
    check("the Mac's own shortcuts stay the Mac's", !got("q", { metaKey: true }).length && !got("a", { altKey: true }).length && !got("c", { ctrlKey: true }).length && !got("Shift").length);
    const paste = s => p.took(() => p.fire(p.document.body, "paste", { clipboardData: { getData: () => s } }));
    check("pasted lines become one", same(paste("one\r\ntwo\tthree\n"), [{ t: "text", s: "one two three" }]), paste("one\r\ntwo\tthree\n"));
    check("nothing, or far too much, isn't pasted", !paste("\n").length && !paste("x".repeat(5001)).length && paste("x".repeat(5000)).length === 1);
    p.press(p.$("morebtn")); p.$("appq").focus();
    check("typing into the page's own search box isn't typed on the TV", !got("a").length && !got("Backspace").length && !got("ArrowDown").length);
    check("Esc closes the panel first, then is Back", !got("Escape").length && !p.$("more").classList.contains("open") && same(got("Escape"), [{ t: "key", c: 4 }]));
    for (const [button, menu] of [["setbtn", "settings"], ["soundbtn", "soundmenu"]]) {
      p.press(p.$(button)); const was = p.$(menu).classList.contains("open");
      check(`Esc closes ${menu} without pressing Back`, was && !got("Escape").length && !p.$(menu).classList.contains("open")); }
    p.press(p.$("setbtn"));
    check("a click on the picture that closes the settings isn't sent to the TV", !p.took(() => p.press(p.$("screen"))).length && !p.$("settings").classList.contains("open"));
  },
  dangerous() {   // what can't be taken back takes a deliberate second step
    const p = open(), r = p.$("reboot");
    p.press(p.$("morebtn")); p.press(p.document.querySelectorAll("#mtabs button")[1]);
    check("Restart: the first click only asks", !p.took(() => p.press(r)).length && r.classList.contains("armed"));
    check("...the second one restarts", same(p.took(() => p.press(r)), [{ t: "reboot" }]) && !r.classList.contains("armed"));
    p.press(p.$("morebtn")); p.press(p.document.querySelectorAll("#mtabs button")[1]); p.press(r);
    p.press(p.$("mclose")); p.press(p.$("morebtn"));
    check("...closing the panel in between forgets the first", !r.classList.contains("armed") && !p.took(() => p.press(r)).length);
    p.press(p.document.querySelectorAll("#mtabs button")[0]); p.say({ t: "allapps", apps: APPS });
    const tile = name => p.$("applist").children.find(b => b.textContent.includes(name));
    check("a click on an app opens it", same(p.took(() => p.press(tile("Mine"))), [{ t: "launch", p: "a.mine" }]));
    p.press(p.$("morebtn"));
    check("a right-click asks before uninstalling, with Cancel ready for Enter", !p.took(() => p.fire(tile("Mine"), "contextmenu")).length
      && p.$("appmenu").classList.contains("open") && p.document.activeElement === p.$("appno"));
    check("...Uninstall does it", same(p.took(() => p.press(p.$("appdo"))), [{ t: "uninstall", p: "a.mine" }]) && !p.$("appmenu").classList.contains("open"));
    for (const name of ["Tailscale", "Built in"]) { p.fire(tile(name), "contextmenu");
      check(`${name}: no Uninstall button`, p.$("appmenu").classList.contains("open") && p.$("appdo").style.display === "none"); }
  },
  privacy() {
    const p = open(), dots = "\u2022".repeat(8);
    const text = () => p.$("p-tv").textContent, raw = [["property", "ro.serialno", "SERIAL99"], ["settings global", "device_name", "Den TV"],
      ["property", "x.router", "at 192.168.7.7"], ["property", "ro.copy", "the SERIAL99 again"], ["property", "ro.color", "greenish"]];
    p.press(p.$("morebtn")); p.press(p.document.querySelectorAll("#mtabs button")[1]);
    p.say({ t: "health", wifi: { rssi: -60, ssid: "HomeNet" } });
    p.say({ t: "info", sections: [{ title: "TV", sum: "", rows: [["Serial number", "SERIAL99"], ["Model", "M1"]] }], raw });
    check("the serial number and the Wi-Fi's name are covered, other rows aren't", !/SERIAL99|HomeNet/.test(text()) && text().includes(dots) && text().includes("M1"), text());
    const search = s => { p.type(p.$("propq"), s); return p.$("proplist").textContent; };
    check("also wherever else a setting has them", !/SERIAL99|Den TV|192\.168/.test(search("ro") + search("name") + search("router")), search("ro"));
    check("searching for a covered value finds nothing", !search("serial99").includes("ro.serialno") && !search("192.168").includes("x.router"), search("serial99"));
    check("an ordinary value is shown and found", search("greenish").includes("ro.color"));
    const covered = p.$("p-tv").querySelectorAll(".stat").find(r => r.textContent.includes("Serial")).lastChild;
    p.press(covered); const shown = covered.textContent; p.press(covered);
    check("a click shows it, another covers it", shown === "SERIAL99" && covered.textContent === dots, shown);
    p.say({ t: "raw", raw }); p.say({ t: "raw", raw: raw.map(r => r[1] === "ro.serialno" ? [r[0], r[1], "OTHER123"] : r) });
    const kept = [...p.stored.values()].join(" ");
    check("covered values aren't kept in the page's memory", kept.includes("greenish") && !/SERIAL99|OTHER123|Den TV|192\.168/.test(kept), kept);
    const evil = '<img src=x onerror="boom()">';
    p.press(p.document.querySelectorAll("#xrayseg button")[1]);
    p.say({ t: "xray", fps: 1, totalk: 100, availk: 50, appk: 10, app: evil });
    p.say({ t: "allapps", apps: [{ p: "e.e", l: evil }] }); p.say({ t: "script", m: evil }); p.say({ t: "nav", m: evil });
    check("an app's name is text, never part of the page", p.$("xray").textContent.includes("<img") && !p.document.querySelectorAll("img").length);
  },
  messages() {   // over the picture, and what they allow
    const p = open(), cover = () => p.$("cover").classList.contains("on") && p.$("cover").textContent;
    p.say({ t: "status", s: "live", m: "Connected" });
    check("nothing to say: no message", !cover());
    p.say({ t: "sleep", on: true });
    const wake = p.$("cover").querySelectorAll("button")[0];
    check("asleep: Wake on the picture sends the wake key", cover() && same(p.took(() => p.press(wake)), [{ t: "key", c: 224 }]));
    p.say({ t: "sleep", on: false }); check("awake again: the message goes", !cover(), String(cover()));
    p.say({ t: "away", why: "gone" }); const gone = cover(); p.say({ t: "away", why: "unready" }); const unready = cover();
    check("out of reach, or not ready: two messages", gone && unready && gone !== unready, [gone, unready]);
    p.took(() => p.press(p.$("shot"))); check("no screenshot of a TV out of reach", !p.fetched);
    p.say({ t: "away", why: "" }); p.press(p.$("shot")); check("a screenshot asks with the token", p.fetched === "/shot?t=tok%2Ben", p.fetched);
    p.say({ t: "health", err: "The TV did not answer" }); p.say({ t: "inputs", err: "x" }); p.say({ t: "info", err: "x" });
    p.say({ t: "raw", err: "x" }); p.say({ t: "xray", err: "x" }); p.say({ t: "allapps", err: "x" }); p.say({ t: "closeapp", err: "It broke" });
    check("a job that failed says so", p.$("nav").textContent === "It broke", p.$("nav").textContent);
  },
  settings() {
    const p = open(), on = id => p.document.querySelectorAll(`#${id} button`).filter(b => b.classList.contains("on")).map(b => b.textContent);
    const pick = (id, i) => p.took(() => p.press(p.document.querySelectorAll(`#${id} button`)[i]));
    check("a picture size is asked for, and shown once the server has it", same(pick("quality", 0), [{ t: "quality", q: "sharp" }]) && !on("quality").length);
    p.say({ t: "quality", q: "sharp" }); check("1080p: no Sharp still and no Shorten delay", same(on("quality"), ["1080p"]) && p.$("stillsrow").hidden && p.$("delayrow").hidden);
    p.say({ t: "quality", q: "smooth" }); check("540p: both again", !p.$("stillsrow").hidden && !p.$("delayrow").hidden);
    p.say({ t: "shortdelay", on: true, fast: true }); check("with x264: no Shorten delay", p.$("delayrow").hidden);
    check("sound", same(pick("soundmenu", 2), [{ t: "audio", mode: "mac" }]) && !p.$("soundmenu").classList.contains("open"));
    p.say({ t: "routes", via: "auto", active: "tailscale", home: false, tailscale: true, unset: [] });
    check("a route that can't be reached, or is in use, can't be clicked", !pick("routes", 0).length && !pick("routes", 1).length);
    p.say({ t: "routes", via: "auto", active: "tailscale", home: true, tailscale: true, unset: [] });
    check("one that can be reached can", same(pick("routes", 0), [{ t: "via", v: "home" }]));
    p.say({ t: "inputs", list: [{ id: "1", name: "HDMI 1", plugged: false }, { id: "2", name: "HDMI 2", plugged: true }] });
    check("only inputs with something plugged in", p.$("inlist").textContent === "HDMI 2" && same(p.took(() => p.press(p.$("inlist").firstChild)), [{ t: "input", id: "2" }]), p.$("inlist").textContent);
  },
  setup() {
    const p = open(), base = { t: "setup", adb: true, busy: "", text: "", err: "", found: null, asking: false, tv: "", home: "", tailscale: "", live: false, ts: {} };
    const button = a => p.$("setup").querySelectorAll("[data-a]").find(b => b.dataset.a === a);
    p.say(base); p.say({ t: "away", why: "setup" });
    check("a new Mac: the setup opens by itself", p.$("setup").classList.contains("on") && button("on"));
    check("while it is open no key goes to the TV", !p.took(() => { p.key("ArrowUp"); p.key("a"); p.key("Escape"); }).length && p.$("setup").classList.contains("on"));
    check("ADB debugging is on: looks for the TV", same(p.took(() => p.press(button("on"))), [{ t: "setup", a: "find" }]));
    p.say({ ...base, found: ["192.0.2.44:5555"] });
    check("Connect takes the TV that was found", same(p.took(() => p.press(button("use"))), [{ t: "setup", a: "use", addr: "192.0.2.44:5555" }]));
    p.say({ ...base, home: "192.0.2.44:5555", tv: "<img src=x>", live: true });
    check("connected: the TV's name is text, never part of the page", button("close") && !p.$("setup").querySelectorAll("img").length);
    p.press(button("close")); check("done: the keys work", !p.$("setup").classList.contains("on") && same(p.took(() => p.key("ArrowUp")), [{ t: "key", c: 19 }]));
    p.say({ t: "routes", via: "auto", active: "home", home: true, tailscale: null, unset: ["tailscale"] });
    p.press(p.document.querySelectorAll("#routes button")[1]);
    check("Tailscale isn't set up: its button opens the setup", p.$("setup").classList.contains("on") && button("typed"));
  },
  scripts() {   // nothing typed is ever lost
    const p = open(), box = p.$("scr");
    p.say({ t: "scripts", list: [{ n: "Bedtime", s: "home" }] });
    p.type(box, "not saved yet"); p.$("scrpick").value = "Bedtime"; p.$("scrpick").onchange();
    const other = box.value; p.$("scrpick").value = ""; p.$("scrpick").onchange();
    check("picking another script and back keeps what was typed", other === "home" && box.value === "not saved yet", [other, box.value]);
    const again = open({ stored: Object.fromEntries(p.stored) });
    check("...also after the page is closed", again.$("scr").value === "not saved yet", again.$("scr").value);
    p.$("scrname").value = ""; let got = p.took(() => p.press(p.$("scrsave"))); const asked = !got.length && p.$("scrhead").classList.contains("naming");
    p.$("scrname").value = " bedtime "; const first = p.took(() => p.press(p.$("scrsave")));
    check("saving asks for a name, and before replacing another script", asked && !first.length, [asked, first]);
    got = p.took(() => p.press(p.$("scrsave")));
    check("...then saves", same(got, [{ t: "savescript", n: "bedtime", src: "not saved yet" }]), got);
    p.say({ t: "scripts", err: "Could not write the script file", list: [{ n: "Bedtime", s: "home" }] });
    const later = open({ stored: Object.fromEntries(p.stored) });
    check("a failed save keeps the text, also for next time", box.value === "not saved yet" && later.$("scr").value === "not saved yet"
      && p.$("nav").textContent === "Could not write the script file", [box.value, later.$("scr").value]);
    p.press(p.$("scrsave")); if (p.$("scrsave").classList.contains("armed")) p.press(p.$("scrsave"));
    p.say({ t: "scripts", saved: "Bedtime", list: [{ n: "Bedtime", s: "not saved yet" }] });
    check("a script that was saved is the one shown", p.$("scrpick").value === "Bedtime" && box.value === "not saved yet", p.$("scrpick").value);
    p.type(box, "not saved yet, edited");
    check("Delete asks first", !p.took(() => p.press(p.$("scrdel"))).length && same(p.took(() => p.press(p.$("scrdel"))), [{ t: "delscript", n: "Bedtime" }]));
    p.say({ t: "scripts", gone: "Bedtime", list: [] });
    check("...and the script is gone, with its unsaved changes", !p.$("scrpick").textContent.includes("Bedtime") && box.value === "", [p.$("scrpick").textContent, box.value]);
    p.type(box, "home"); const run = p.took(() => p.press(p.$("scrrun"))); p.say({ t: "script", state: "running" });
    check("Run, and Stop while it runs", same(run, [{ t: "run", src: "home" }]) && same(p.took(() => p.press(p.$("scrrun"))), [{ t: "stopscript" }]), run);
    p.say({ t: "script", state: "idle" }); p.press(p.$("recbtn"));
    p.say({ t: "rec", line: "down" }); p.say({ t: "rec", line: "down 2", again: true }); p.say({ t: "rec", off: true });
    check("Record adds its lines after the script", box.value === "home\ndown 2\n", box.value);
  },
};
(async () => {
  await Promise.all(Object.entries(tests).map(async ([name, f]) => { try { await f(); } catch (e) { check(`page ${name} broke off`, false, e.stack.split("\n").slice(0, 4).join(" ")); } }));
  pages.forEach(p => p.close());
  console.log(JSON.stringify(results));
})();
