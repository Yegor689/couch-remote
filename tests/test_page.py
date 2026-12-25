"""The page's own code, run by node (skipped without it; no TV and no browser needed)."""
import json
import os
import re
import shutil
import subprocess

from common import ROOT, SERVER_SRC, check, fr, run

HARNESS = r"""
// One page of its own for each state, so that all can be tried at the same time
async function world(name, c, pkg, isBlack) {
const sent = [], handlers = {};
const W = 960, H = 540;
const cv = { addEventListener: (t, f) => handlers[t] = f, setPointerCapture() {}, focus() {},
             getBoundingClientRect: () => ({ left: 0, top: 0, width: 480, height: 270 }) };
let fgPkg = "a.b", black = true, navs = 0, blackFor = 0;
const navigator = { onLine: true };
//COVER_CODE//
const pictureBlack = () => black, showNav = () => navs++;
const send = m => sent.push(m);
const requestAnimationFrame = f => setTimeout(f, 0), cancelAnimationFrame = id => clearTimeout(id);
const wait = ms => new Promise(r => setTimeout(r, ms));
const ev = (x, y, more) => ({ button: 0, pointerId: 1, clientX: x, clientY: y, deltaX: 0, deltaY: 0,
                              deltaMode: 0, preventDefault() {}, ...more });
//POINTER_CODE//
async function press(mode, holdMs, moveTo) {
  fgMode = mode; sent.length = 0;
  handlers.pointerdown(ev(100, 100));
  await wait(holdMs);
  if (moveTo) { handlers.pointermove(ev(...moveTo)); await wait(20); }
  handlers.pointerup(ev(...(moveTo || [100, 100])));
  await wait(20);
  return sent.map(m => m.t + (m.a !== undefined ? m.a : ""));
}
  const out = {};
  if (!name) {
  out.quick_touch = await press("touch", 50);
  out.held_touch = await press("touch", 400);
  out.held_dpad = await press("dpad", 400);
  out.held_then_drag = await press("touch", 400, [140, 100]);
  out.drag = await press("touch", 30, [160, 100]);
  sent.length = 0; handlers.wheel(ev(240, 135, { deltaY: 10 })); await wait(20);
  out.wheel = [...sent];
  out.cov = Object.keys(cov); out.inputs = Object.keys(handlers); out.reasons = REASONS;
  return out;
  }
  // One message over the picture against every input: which of them reach the TV
  Object.assign(cov, c); fgPkg = pkg || "a.b"; black = isBlack !== false; blackFor = black ? 3 : 0; navs = 0;
  const took = [], tried = 6, note = (what, n) => { if (n) took.push(what); };
  note("click", (await press("touch", 50)).length);
  note("hold", (await press("touch", 300)).length);
  note("drag", (await press("touch", 30, [160, 100])).length);
  for (const [what, button] of [["right", 2], ["middle", 1]]) {
    sent.length = 0; handlers.pointerdown(ev(9, 9, { button })); handlers.pointerup(ev(9, 9, { button })); note(what, sent.length); }
  sent.length = 0; handlers.wheel(ev(9, 9, { deltaY: 10 })); await wait(20); note("two fingers", sent.length);
  return { took: took.join(" "), said: navs === tried - took.length };
}
(async () => {
  const out = await world();
  const states = {
    "away: gone": [{ away: "gone" }], "away: unready": [{ away: "unready" }], asleep: [{ asleep: true }],
    saver: [{ saver: true }], waking: [{ asleep: true, waking: true }], stale: [{ stale: true }],
    ...Object.fromEntries(out.reasons.map(why => ["blank: " + why, [{ blank: { why, app: "X" } }]])),
    "AirPlay just opened": [{}, "com.mediatek.AirplayAPK"], "HDMI just opened": [{}, "com.amazon.tv.inputpreference.service"],
    "AirPlay's own screen": [{}, "com.mediatek.AirplayAPK", false], "dark app": [{}], "ordinary app": [{}, "a.b", false] };
  out.table = Object.fromEntries(await Promise.all(Object.entries(states).map(async ([n, s]) => [n, await world(n, ...s)])));
  console.log(JSON.stringify(out));
})();
"""


# What the picture may send with each message over it, or none. A new message, or a new kind of
# input, fails the test until it is decided here what a click there should do.
EVERYTHING, CLICKS = "click hold drag right middle two fingers", "click hold"
MAY_SEND = {
    "away: gone": "", "away: unready": "", "asleep": "", "saver": "", "waking": "", "stale": "",
    "blank: airplay": "", "blank: hdmi": "", "AirPlay just opened": "", "HDMI just opened": "",
    "blank: protected": CLICKS, "blank: direct": CLICKS, "AirPlay's own screen": "click hold right middle",
    "dark app": EVERYTHING, "ordinary app": EVERYTHING,
}


def blind_tests(out, reasons):
    for name, got in out["table"].items():
        want = MAY_SEND.get(name)
        check(f"picture, {name}: sends {want or 'nothing'}", got["took"] == want, got["took"] if want is not None else "not decided in MAY_SEND")
        check(f"picture, {name}: says so when it sends nothing", got["said"], got)
    check("every message over the picture is in the table", out["cov"] == ["away", "asleep", "saver", "waking", "blank", "stale"], out["cov"])
    server = set(re.findall(r'"(\w+)"', re.search(r"def blank_reason.*?\n\n\n", SERVER_SRC, re.S).group(0).split('"""')[2])) \
        & {"hdmi", "airplay", "protected", "direct"} | set(re.findall(r'return "(\w+)"', re.search(r"def blank_reason.*?\n\n\n", SERVER_SRC, re.S).group(0)))
    check("every reason the server gives has its message", server == set(reasons), (server, reasons))
    check("every input on the picture is tried", sorted(out["inputs"]) == sorted(
        ["pointerdown", "pointermove", "pointerup", "pointercancel", "contextmenu", "wheel"]), out["inputs"])


def page_tests():
    node = shutil.which("node")
    if not node:
        print("SKIP page pointer tests (node not found)")
        return
    src = SERVER_SRC
    js = src[src.index("<script>") + 8:src.index("</script>")]
    code = js[js.index("// ---- pointer on the video"):js.index("// ---- keyboard")]
    cover = re.search(r"^const cov = .*$", js, re.M).group(0) + "\n" + js[js.index("function coverNow()"):js.index("let coverSaid")]
    reasons = re.findall(r"^    (\w+): \[", cover[cover.index("const reason ="):], re.M)
    cover += f"\nconst REASONS = {json.dumps(reasons)};"
    r = subprocess.run([node, "-e", HARNESS.replace("//COVER_CODE//", cover).replace("//POINTER_CODE//", code)],
                       capture_output=True, text=True, timeout=30)
    if r.returncode:
        check("page pointer code runs", False, r.stderr.strip()[-300:])
        return
    out = json.loads(r.stdout)
    check("quick click stays a click", out["quick_touch"] == ["click"], out["quick_touch"])
    check("held press in a touch app is a long press", out["held_touch"] == ["touch0", "touch1"], out["held_touch"])
    check("held press on Fire OS stays a click", out["held_dpad"] == ["click"], out["held_dpad"])
    h = out["held_then_drag"]
    check("long press then move drags", h[0] == "touch0" and "touch2" in h and h[-1] == "touch1", h)
    check("plain drag still a drag", out["drag"][0] == "touch0" and out["drag"][-1] == "touch1", out["drag"])
    blind_tests(out, reasons)
    w = out["wheel"][0] if out["wheel"] else {}
    check("wheel sends k (TV px per page px)", w.get("t") == "wheel" and w.get("k") == 2 and w.get("dy") == 10, w)


def black_page_tests():
    """How often the page asks why its picture is black (each answer is ~0.5 s of work for the TV)."""
    node = shutil.which("node")
    if not node:
        return
    src = SERVER_SRC
    code = src[src.index("let blackFor = 0;"):src.index("function pictureBlack()")] + \
        src[src.index("function watchBlack()"):src.index("setInterval(watchBlack")] + \
        re.search(r"^function blankAgain.*$", src, re.M).group(0)
    r = subprocess.run([node, "-e", """
      const document = {hidden: false}, cov = {blank: null}, decoder = {}, $ = () => ({className: "live"});
      let black = true, asks = [], now = 0, why = "";
      const pictureBlack = () => black, showCover = () => {}, send = () => { asks.push(now); cov.blank = {why}; };
      """ + code + """
      const run = (w, secs, at = -1) => { why = w; asks = []; now = 0; black = false; watchBlack(); black = true;
        for (now = 1; now <= secs; now++) { if (now === at) blankAgain(); watchBlack(); } return asks; };
      console.log(JSON.stringify([run("protected", 130), run("hdmi", 12), run("", 50), run("protected", 40, 30)]));
    """], capture_output=True, text=True, timeout=30)
    got = json.loads(r.stdout) if r.returncode == 0 else r.stderr[-300:]
    check("black picture: asked twice, then once a minute; HDMI every 4 s; no reason every 20 s; again with a new app",
          got == [[2, 6, 66, 126], [2, 6, 10], [2, 6, 26, 46], [2, 6, 31, 35]], got)


def page_name_tests():
    """Two page functions with one name: the later one silently replaces the first."""
    src = SERVER_SRC
    js = src[src.index("<script>"):src.index("</script>")]
    names = re.findall(r"^(?:async )?function (\w+)", js, re.M)
    twice = sorted({n for n in names if names.count(n) > 1})
    check("page: no two functions share a name", len(names) > 50 and not twice, twice)


def buttons_tests():
    """The whole page on a stand-in browser: page_checks.js."""
    node = shutil.which("node")
    if not node:
        return
    r = subprocess.run([node, os.path.join(ROOT, "tests", "page_checks.js")], input=fr.PAGE, capture_output=True, text=True, timeout=30)
    try:
        results = json.loads(r.stdout)
    except ValueError:
        check("page_checks.js runs", False, r.stderr.strip()[-600:])
        return
    for name, ok, got in results:
        check(name, ok, got)


def contract_tests():
    """The page and the server know the same messages, both ways."""
    js = fr.PAGE[fr.PAGE.index("<script>"):]
    server = SERVER_SRC.replace(fr.PAGE, "")
    sends = set(re.findall(r'\{\s*t:\s*"(\w+)"', js)) | set(re.findall(r'data-act="(\w+)"', fr.PAGE))
    act = server[server.index("    async def websocket("):]
    takes = set(re.findall(r't == "(\w+)"', act)) | set(re.findall(r'm\.get\("t"\) == "(\w+)"', act)) | {"note"} \
        | {w for group in re.findall(r"t in \(([^)]*)\)", act) for w in re.findall(r'"(\w+)"', group)}
    check("the server knows every message the page sends", len(sends) > 25 and not sends - takes, sends - takes)
    check("every message the server knows is still sent by the page", not takes - sends, takes - sends)
    tells = set(re.findall(r'"t": "(\w+)"|\bt="(\w+)"', server))
    tells = {a or b for a, b in tells}
    hears = set(re.findall(r'm\.t === "(\w+)"', js))
    asked = {"key", "enter", "text"} | takes   # (scripts use the page's own messages; a failed job is told under its name)
    check("the page knows every message the server sends", len(tells) > 20 and not tells - hears - asked, tells - hears - asked)
    check("every message the page knows is still sent by the server", not hears - tells, hears - tells)


run(page_tests, black_page_tests, page_name_tests, buttons_tests, contract_tests)
