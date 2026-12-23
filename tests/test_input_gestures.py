"""Offline tests for pointer input (no TV needed).

Run:  python3 tests/test_input_gestures.py

- Two-finger scrolling in touch apps moves a finger (Device.wheel_drag); on Fire OS
  screens it presses arrow keys.
- The bar's app name tells Fire TV's Settings from its Home (same package).
- Enter taps the TV keyboard's action key (Next) while the keyboard is up, else presses OK.
- Scripts: `if focused` checks only the highlighted item, `enter` goes the Mac's Enter way,
  and look's first line says when the keyboard is up.
- The page's pointer code (run with node against a fake canvas): a quick click stays a
  click, a press held still in a touch app becomes a long press, D-pad screens never get one.
"""
import asyncio
import base64
import json
import os
import shutil
import subprocess
import sys
import re
import struct
import tempfile
import types

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
import firetv_remote as fr  # noqa: E402

with open(os.path.join(HERE, "..", "firetv_remote.py"), encoding="utf-8") as _f:
    SERVER_SRC = _f.read()
failures = 0


def check(name, cond, detail=""):
    global failures
    print(("PASS " if cond else "FAIL ") + name + (f"  ({detail})" if detail and not cond else ""))
    if not cond:
        failures += 1


def make_device(pkg):
    args = types.SimpleNamespace(serial=None, via="auto", home="192.0.2.10:5555",
                                 tailscale="100.64.0.10:5555", quality="smooth", bitrate=0, fps=60)
    hub = types.SimpleNamespace(clients=set(), sent=[], resting=False)
    hub.broadcast_json = hub.sent.append
    try:
        asyncio.get_running_loop()
    except RuntimeError:   # (Python 3.9: a Device made outside a loop needs one to be set)
        asyncio.set_event_loop(asyncio.new_event_loop())
    d = fr.Device(fr.Adb("/bin/false", args.home), args, hub)
    d.w, d.h = 960, 540
    d.fg_pkg = pkg
    d.touches, d.keys = [], []
    d.touch = lambda a, x, y, pointer=fr.POINTER_FINGER: d.touches.append((a, int(x), int(y), pointer))
    d.key = lambda code, repeat=0: d.keys.append(code)
    return d


async def scroll(d, n, dy, x=480, y=430, k=1.0, gap=0.01):
    for _ in range(n):
        d.wheel(x, y, 0, dy, k)
        await asyncio.sleep(gap)


async def wheel_tests():
    # A two-finger swipe up in a touch app: one finger down at the pointer, moving up, then lifted.
    d = make_device("app.lawnchair")
    await scroll(d, 10, 18)
    check("finger goes down at the pointer", d.touches[0] == (fr.TOUCH_DOWN, 480, 430, fr.WHEEL_FINGER), d.touches[:1])
    moves = [t for t in d.touches if t[0] == fr.TOUCH_MOVE]
    check("finger follows the fingers up", len(moves) == 10 and moves[-1][2] == 430 - 180, moves[-1:])
    check("no lift while scrolling", not any(t[0] == fr.TOUCH_UP for t in d.touches))
    await asyncio.sleep(0.2)
    check("lifted after the scroll stops", d.touches[-1] == (fr.TOUCH_UP, 480, 250, fr.WHEEL_FINGER), d.touches[-1:])
    check("all on the scroll finger's own pointer", all(t[3] == fr.WHEEL_FINGER for t in d.touches))

    # The next scroll is a new finger.
    d.touches.clear()
    await scroll(d, 2, -18)
    check("a new scroll starts a new finger", d.touches[0][0] == fr.TOUCH_DOWN)
    await asyncio.sleep(0.2)

    # Page pixels are scaled into TV pixels.
    d.touches.clear()
    await scroll(d, 1, 10, k=2.0)
    check("k scales the move", d.touches[1] == (fr.TOUCH_MOVE, 480, 410, fr.WHEEL_FINGER), d.touches[:2])
    await asyncio.sleep(0.2)

    # A long scroll reaching the top edge lifts and carries on from the pointer.
    d.touches.clear()
    await scroll(d, 30, 30, y=300)
    ups = [t for t in d.touches if t[0] == fr.TOUCH_UP]
    downs = [t for t in d.touches if t[0] == fr.TOUCH_DOWN]
    check("edge: lifted and put down again", len(ups) >= 1 and len(downs) >= 2, f"{len(ups)} up, {len(downs)} down")
    check("edge: stays on screen", all(0 <= t[1] < d.w and 0 <= t[2] < d.h for t in d.touches))
    await asyncio.sleep(0.2)
    check("edge: ends lifted", d.touches[-1][0] == fr.TOUCH_UP)

    # Fire OS screens: arrow keys, no touches.
    d = make_device(fr.LAUNCHER_PKG)
    await scroll(d, 12, 30, gap=0.13)
    check("Fire OS: scrolling presses arrows", d.keys and set(d.keys) == {fr.KC_DOWN}, d.keys)
    check("Fire OS: no touches", not d.touches)


async def enter_tests():
    async def enter_with(reply, available=True):
        d = make_device("com.android.chrome")
        d.ctrl_writer = object()
        asked = []

        async def ask(command, expect, background=False):
            asked.append(command)
            return reply
        d.reader = types.SimpleNamespace(available=available, ask=ask)
        await d.enter()
        return d, asked

    d, asked = await enter_with({"up": 1, "x": 994, "y": 719, "w": 1920})
    check("Enter asks the helper for the keyboard", asked == ["ime"], asked)
    check("keyboard up: taps its action key (scaled to the video)",
          [t[:3] for t in d.touches] == [(fr.TOUCH_DOWN, 497, 359), (fr.TOUCH_UP, 497, 359)] and not d.keys,
          (d.touches, d.keys))
    d, _ = await enter_with({"up": 0})
    check("no keyboard: OK", d.keys == [fr.KC_CENTER] and not d.touches, (d.keys, d.touches))
    d, _ = await enter_with({"up": 1})
    check("keyboard without an action key: OK", d.keys == [fr.KC_CENTER] and not d.touches)
    d, asked = await enter_with({"up": 1, "x": 1, "y": 1, "w": 1920}, available=False)
    check("no helper: OK", d.keys == [fr.KC_CENTER] and not asked)


async def script_tests():
    """The script runner: if focused, enter, and look's first line."""
    d = make_device(fr.LAUNCHER_PKG)
    d.ctrl_writer = object()
    sent, out = [], []
    d.hub.device = d
    d.hub.web = types.SimpleNamespace(on_message=sent.append)
    sc = fr.Script(d.hub, out.append)
    # These check what scripts do, not their pacing: no pauses between steps.
    fr.SCRIPT_KEY_GAP, fr.SCRIPT_UNTIL_MAX, fr.SCRIPT_HIGHLIGHT_WAIT = 0, 10, 0.3

    async def no_pause(t=0):
        await asyncio.sleep(0)
    sc.settle = no_pause
    screen = [(0, 0, 100, 50, True, "About"), (0, 60, 100, 110, False, "Sleep")]

    async def texts():
        return screen
    sc.texts = texts

    await sc.run(fr.parse_script('if focused "About"; ok; end; if focused "Sleep"; back; end'))
    check("if focused: only the highlighted item counts", sent == [{"t": "key", "c": 23}], sent)
    sent.clear()
    await sc.run(fr.parse_script('if "Sleep"; ok; end'))
    check("plain if still sees the whole screen", sent == [{"t": "key", "c": 23}], sent)

    sent.clear()
    await sc.run(fr.parse_script("enter"))
    check("script enter goes the way the Mac's Enter does", sent == [{"t": "enter"}], sent)

    async def nothing():
        return None
    d.read_foreground = nothing
    for up, want in ((1, "on screen (Home, keyboard up):"), (0, "on screen (Home):")):
        async def ime(up=up):
            return {"up": up}
        d.ime_state = ime
        out.clear()
        await sc.run(fr.parse_script("look"))
        check(f"look header (keyboard {'up' if up else 'down'})", out[0] == want, out[:1])

    # conditions: keyboard and screen
    sent.clear()
    await sc.run(fr.parse_script('if keyboard; ok; else; back; end; if screen "Home"; home; end; if screen "Set"; menu; end'))
    check("if keyboard / if screen", sent == [{"t": "key", "c": 4}, {"t": "key", "c": 3}], sent)

    # screen matches a name from its start only: Settings is not Quick settings
    d.fg_pkg = "com.amazon.tv.quicksettings.ui"
    sent.clear()
    await sc.run(fr.parse_script('if screen "Settings"; ok; end; if screen "Quick"; back; end; if screen "Quick settings"; home; end'))
    check("screen: Settings does not match Quick settings", sent == [{"t": "key", "c": 4}, {"t": "key", "c": 3}], sent)
    d.fg_pkg = fr.LAUNCHER_PKG

    # repeat until: down moves the highlight along a list until About has it
    items = ["Network", "Display", "About", "Sleep"]
    at = [0]

    def lst():
        return [(0, i * 60, 100, i * 60 + 50, i == at[0], t) for i, t in enumerate(items)]

    def on_msg(m):
        sent.append(m)
        if m == {"t": "key", "c": 20}:
            at[0] = min(at[0] + 1, len(items) - 1)

    async def list_texts():
        return lst()
    sc.texts = list_texts
    d.hub.web.on_message = on_msg
    sent.clear()
    await sc.run(fr.parse_script('repeat until focused "About"; down; end; ok'))
    check("repeat until stops as soon as it is true", sent == [{"t": "key", "c": 20}] * 2 + [{"t": "key", "c": 23}], sent)
    sent.clear()
    try:
        await sc.run(fr.parse_script('repeat until focused "Nowhere"; down; end; ok'))
        check("repeat until gives up", False, sent[-1:])
    except fr.ScriptError as e:
        presses = [m for m in sent if m == {"t": "key", "c": 20}]
        check("repeat until gives up after its round limit, without the ok after it",
              len(presses) == fr.SCRIPT_UNTIL_MAX and {"t": "key", "c": 23} not in sent
              and f"did not get the highlight after {fr.SCRIPT_UNTIL_MAX} rounds" in str(e), (len(presses), str(e)))

    # click waits for its text; "on" does not find "Controllers"
    screen[:] = [(0, 0, 100, 50, True, "About")]
    sc.texts = texts
    d.hub.web.on_message = sent.append

    async def appear():
        await asyncio.sleep(0.4)
        screen.append((200, 200, 400, 260, False, "Sign in"))
    sent.clear()
    out.clear()
    task = asyncio.ensure_future(appear())
    await sc.run(fr.parse_script('click "Sign in" 3s'))
    await task
    check("click waits for the text to show up", [m["t"] for m in sent] == ["click"] and
          any("waiting for" in o for o in out), (sent, out))
    screen[:] = [(0, 0, 100, 50, False, "Controllers")]
    try:
        await sc.run(fr.parse_script('click "on" 0.4s'))
        check("click matches at word starts only", False, "it clicked")
    except fr.ScriptError as e:
        check("click matches at word starts only", 'did not show up after 0.4s' in str(e), str(e))

    # highlight: moves the highlight without OK, and checks that it landed
    screen[:] = [(0, 0, 100, 50, True, "Network"), (0, 60, 100, 110, False, "About")]
    calls = []

    async def fake_move(x, y, press=True):
        calls.append(press)
        screen[:] = [(l, t, r, b, txt == "About", txt) for l, t, r, b, _, txt in screen]
    d.dpad_click = fake_move
    sent.clear()
    await sc.run(fr.parse_script('highlight "About"'))
    check("highlight moves without pressing OK", calls == [False] and sent == [], (calls, sent))

    async def no_move(x, y, press=True):
        pass
    d.dpad_click = no_move
    screen[:] = [(0, 0, 100, 50, True, "Network"), (0, 60, 100, 110, False, "About")]
    try:
        await sc.run(fr.parse_script('highlight "About"'))
        check("highlight says when the highlight did not move", False, "no error")
    except fr.ScriptError as e:
        check("highlight says when the highlight did not move", "could not move the highlight" in str(e), str(e))

    # stop: ends the script, which still counts as done
    d.hub.scripts, d.hub.clients, d.hub.viewer_event = 0, set(), asyncio.Event()
    d.hub.update_viewers = lambda: None
    out2 = []
    r = await fr.run_script(d.hub, 'back; stop "enough"; home', out2.append)
    check("stop ends the script as done", r == "done" and out2[-2:] == ['stop "enough"', "done"]
          and "home" not in out2, (r, out2))


async def system_tests():
    """The More panel's System buttons: each opens its screen the right way; unknown names do nothing."""
    d = make_device(fr.LAUNCHER_PKG)
    started, shells, said = [], [], []
    d.start_app = started.append
    d.say = said.append

    async def shell(cmd, timeout=30):
        shells.append(cmd)
        return 0, "Starting: Intent { cmp=com.amazon.tv.launcher/.ui.MainSettingsActivity }"
    d.adb = types.SimpleNamespace(shell=shell)
    for name in ("settings", "quick", "ambient", "devtools"):
        await d.open_system(name)
    check("Settings and Dev tools are started by their activities",
          shells == ["am start -n com.amazon.tv.launcher/.ui.MainSettingsActivity", "am start -n com.amazon.ssm/.ControlPanel"], shells)
    check("Quick settings is the TV's Settings key", d.keys == [176], d.keys)
    check("Ambient starts as an app", started == ["com.amazon.screensaver"], started)

    async def failing(cmd, timeout=30):
        return 0, "Error: Activity class does not exist."
    d.adb.shell = failing
    await d.open_system("settings")
    check("a failed start says so", said == ["Couldn't open Settings"], said)

    hub = types.SimpleNamespace(device=d)
    web = types.SimpleNamespace(hub=hub)
    d.note_input = lambda: None
    ran = []
    d.more = lambda kind, fn: ran.append(kind)
    fr.Web.on_message(web, {"t": "system", "a": "settings"})
    fr.Web.on_message(web, {"t": "system", "a": "rm -rf"})
    check("only known System buttons run", ran == ["system"], ran)


async def xray_tests():
    """The page's X-Ray: the helper's reading becomes names, a speed and a Wi-Fi channel."""
    d = make_device(fr.LAUNCHER_PKG)
    d.fg_act = "com.amazon.tv.launcher.ui.HomeActivity_vNext"
    readings = [{"w": 3840, "h": 2160, "hz": 60.0, "total": 2451288, "avail": 735856, "pkg": fr.LAUNCHER_PKG,
                 "app": 175456, "cpu": 1000, "idle": 400, "temp": 70, "hot": 0, "rx": 1_000_000, "rssi": -72, "freq": 5660, "ssid": "net", "ms": 50},
                {"w": 3840, "h": 2160, "hz": 60.0, "total": 2451288, "avail": 735856, "pkg": fr.LAUNCHER_PKG,
                 "app": 175456, "cpu": 1400, "idle": 500, "temp": 71, "hot": 0, "rx": 1_125_000, "rssi": -72, "freq": 5660, "ssid": "net", "ms": 50}]

    class Reader:
        async def ask(self, cmd, expect, background=False):
            return readings.pop(0)
    d.reader = Reader()
    await d.read_xray()
    first = d.hub.sent[-1]
    check("X-Ray: first reading has no speed yet", first["t"] == "xray" and first["bps"] is None, first)
    check("X-Ray: the app in front by name, channel from MHz",
          first["app"] == "Home" and first["ch"] == 132 and first["appk"] == 175456, first)
    d.xray_rx = (d.xray_rx[0] - 1.0, d.xray_rx[1])      # as if one second had passed
    await d.read_xray()
    bps = d.hub.sent[-1]["bps"]
    check("X-Ray: processor load from the ticks in between (300 busy of 400 = 75%)",
          first["cpu"] is None and d.hub.sent[-1]["cpu"] == 75 and d.hub.sent[-1]["temp"] == 71, d.hub.sent[-1])
    check("X-Ray: the Wi-Fi's name is not sent", "net" not in d.hub.sent[-1].values(), d.hub.sent[-1])
    check("X-Ray: no frames lately: still, and no delay", d.hub.sent[-1]["fps"] == 0 and d.hub.sent[-1]["behind"] is None)
    now = fr.time.monotonic()
    d.hub.frame_log = [(now - 3, 0, 9)] + [(now - i / 10, 0, 9) for i in range(10)]
    d.behind = (now, 0.34)
    readings.append(dict(rx=-1, pkg=fr.LAUNCHER_PKG))
    await d.read_xray()
    check("X-Ray: frames sent in the last 2 s, and how far behind", d.hub.sent[-1]["fps"] == 5 and d.hub.sent[-1]["behind"] == 0.3
          and d.hub.sent[-1]["cpu"] is None, d.hub.sent[-1])
    check("X-Ray: speed from the bytes received in between (125 kB in 1 s = 1 Mbps)",
          bps is not None and 990_000 <= bps <= 1_000_000, bps)
    check("Wi-Fi channels", [fr.wifi_channel(f) for f in (2412, 2437, 2484, 5180, 5660, 5955, None)]
          == [1, 6, 14, 36, 132, 1, None])

    class Broken:
        async def ask(self, cmd, expect, background=False):
            raise RuntimeError("no helper")
    d.reader = Broken()
    d.hub.sent.clear()
    d.more("xray", d.read_xray)
    await d.more_tasks["xray"]
    check("X-Ray: a failed reading tells the page", d.hub.sent and d.hub.sent[-1].get("err"), d.hub.sent)


def short_delay_tests():
    """The frame cap: always at 1080p, at 720p and 540p only with Shorten delay on."""
    import tempfile
    fr.SHORT_DELAY_FILE = os.path.join(tempfile.mkdtemp(), ".shortdelay")   # not the real setting
    d = make_device(fr.LAUNCHER_PKG)
    restarts = []
    d.restart_stream = restarts.append
    d.short_delay = True
    caps = {}
    for q in ("sharp", "balanced", "smooth"):
        d.quality = q
        caps[q] = d.frame_cap()
    check("caps with Shorten delay on", caps == {q: v[2] for q, v in fr.QUALITY.items()}, caps)
    d.quality = "smooth"
    d.set_short_delay(False)
    check("off: no cap at 540p, and the stream restarts", d.frame_cap() == 60 and len(restarts) == 1, restarts)
    check("off: saved and told to the pages", open(fr.SHORT_DELAY_FILE).read().strip() == "off"
          and d.hub.sent[-1] == {"t": "shortdelay", "on": False, "fast": False}, d.hub.sent[-1:])
    d.quality = "sharp"
    check("off: 1080p keeps its cap", d.frame_cap() == fr.QUALITY["sharp"][2])
    d.set_short_delay(True)
    check("at 1080p switching it doesn't restart the stream", len(restarts) == 1, restarts)
    d.set_fast(True)
    d.quality = "smooth"
    d.set_short_delay(False)
    check("x264: no cap at any size, and switching it restarts nothing", len(restarts) == 1 and
          all(d.frame_cap() == 60 for d.quality in fr.QUALITY), restarts)


async def wake_tests():
    """Opening something on a sleeping TV wakes it first, then opens it once it is awake."""
    fr.WAKE_SETTLE = 0
    d = make_device(fr.LAUNCHER_PKG)
    order = []
    d.key = lambda code, repeat=0: order.append(("key", code))
    d.start_app = lambda pkg: order.append(("start", pkg))
    reads = []

    async def read_foreground():
        reads.append(1)
        if len(reads) >= 2:
            d.tv_asleep = False   # awake on the second look
    d.read_foreground = read_foreground
    d.tv_asleep = True
    await d.open_app("com.netflix.ninja")
    check("asleep: wake key, wait until awake, then open", order == [("key", fr.KC_WAKEUP), ("start", "com.netflix.ninja")]
          and len(reads) == 2, (order, reads))
    order.clear()
    await d.open_app("com.netflix.ninja")
    check("awake: opens at once, no wake key", order == [("start", "com.netflix.ninja")], order)


def lag_tests():
    """LagGuard: restart the TV's encoder once frames queue, at most every few seconds."""
    g = fr.LagGuard(limit=0.4, gap=3.0)
    # frames 0.1 s apart, arriving 0.05 s after capture plus the clocks' offset (1000 s)
    r = [g.frame(int(i * 0.1 * 1e6), 1000.05 + i * 0.1) for i in range(10)]
    check("keeping up: no restart", not any(r), r)
    check("falling 0.5 s behind: restart", g.frame(int(1.0e6), 1000.05 + 1.0 + 0.5) > 0.4)
    check("...and says how far (X-Ray shows it)", abs(g.behind - 0.5) < 0.01, g.behind)
    check("...not again within 3 s", not g.frame(int(1.1e6), 1000.05 + 1.1 + 0.6))
    check("...nor after 3 s while the encoder hasn't acted on it", not g.frame(int(4.6e6), 1000.05 + 4.6 + 0.6))
    check("...again after 6 s", g.frame(int(7.6e6), 1000.05 + 7.6 + 0.6) > 0.4)
    check("...then 12 s, never over 24 s", g.wait == 12 and [g.frame(0, 1000.05 + s) and g.wait for s in (30, 60, 90)] == [24, 24, 24], g.wait)
    g.restart()
    check("...and 3 s again once it did", g.wait == 3)
    check("a new encoder (pts from 0): a new baseline, no restart", not g.frame(0, 2000.0) and not g.frame(100000, 2000.15))


async def pause_tests():
    """The picture has its own program on the TV, stopped while no page is in view; control and
    sound stay. Either program ending, or closing the control socket, ends the session."""
    fr.PAUSE_AFTER = 0.08
    d = make_device(fr.LAUNCHER_PKG)
    d.hub = fr.Hub()
    d.hub.device, d.quality, d.audio_mode, d.installed = d, "balanced", "off", set()
    d.reader.available = False
    started, stopped, x264_broken = [], [], False

    async def nothing(*a, **k):
        return 0, ""
    d.pick_route = d.adb.run = d.adb.shell = nothing

    class Writer:
        def __init__(self, reader):
            self.reader, self.sent = reader, b""

        def write(self, data):
            self.sent += data

        def close(self):
            if not self.reader.at_eof():
                self.reader.feed_eof()

    async def launch_program(opts, fast=False):
        prog = fr.Program(len(started) + 1)
        prog.video, prog.fast = "video=false" not in opts, fast
        gone = asyncio.Event()
        prog.proc = types.SimpleNamespace(returncode=None, wait=gone.wait, exit=gone.set)
        d.programs.append(prog)
        started.append(prog)
        return prog

    async def connect_program(prog, sockets):
        for _ in range(sockets):
            r = asyncio.StreamReader()
            prog.sockets.append((r, Writer(r)))
        if prog.video and prog.fast and x264_broken:
            prog.sockets[0][0].feed_eof()
        elif prog.video:
            prog.sockets[0][0].feed_data(b"h264")

    async def stop_program(prog):
        stopped.append(prog)
        if prog in d.programs:
            d.programs.remove(prog)
    d.launch_program, d.connect_program, d.stop_program = launch_program, connect_program, stop_program

    def running():   # (a program without sockets only waits)
        return sorted(("video" if p.video else "control") if p.sockets else "waiting" for p in d.programs)

    async def run():
        started.clear()
        task = asyncio.ensure_future(d.session())
        await asyncio.sleep(0.02)
        return task

    async def ended(task):
        await asyncio.wait([task], timeout=0.3)
        return task.done() and isinstance(task.exception(), (ConnectionError, asyncio.IncompleteReadError))

    d.hub.video_wanted.set()
    task = await run()
    check("in view: control and picture run", running() == ["control", "video"], running())
    video = next(p for p in started if p.video)
    d.reset_video()
    check("a new picture starts with a key frame: no restart for one", video.sockets[1][1].sent == b"")
    video.sockets[0][0].feed_data(struct.pack(">QI", 1 << 61, 1) + b"k")
    await asyncio.sleep(0.01)
    d.reset_video()
    d.reset_video()
    check("then one encoder restart, on the picture's own socket, however many ask",
          video.sockets[1][1].sent == bytes([fr.MSG_RESET_VIDEO]), video.sockets[1][1].sent)
    d.hub.video_wanted.clear()
    await asyncio.sleep(0.03)
    d.hub.video_wanted.set()
    await asyncio.sleep(0.12)
    check("a quick look away: the picture goes on", not stopped and running() == ["control", "video"])
    d.hub.video_wanted.clear()
    await asyncio.sleep(0.2)
    check("out of view: the picture's program is stopped, the next one waits, control stays",
          stopped == [video] and running() == ["control", "waiting"] and not task.done(), running())
    fr.Device.touch(d, fr.TOUCH_DOWN, 640, 360)
    x, y, w, h = struct.unpack(">BBqiiHHHii", d.ctrl_writer.sent[-32:])[3:7]
    check("clicks work without a picture, in screen positions", (x, y, w, h) == (960, 540, 1920, 1080), (x, y, w, h))
    d.hub.video_wanted.set()
    await asyncio.sleep(0.05)
    check("in view again: a new picture, the same control", running() == ["control", "video"] and not task.done())
    next(p for p in d.programs if p.video).sockets[0][0].feed_eof()
    check("the picture ending by itself ends the session", await ended(task))
    await d.cleanup()
    check("...and everything is tidied up", not d.programs)

    d.hub.video_wanted.clear()
    task = await run()
    check("nothing in view: no picture is started", running() == ["control", "waiting"])
    d.programs[0].proc.returncode = 1
    d.hub.video_wanted.set()
    await asyncio.sleep(0.03)
    check("the waiting program ended: another one is started", running() == ["control", "video"], running())
    d.hub.video_wanted.clear()
    check("...but the picture's size is known", (d.w, d.h) == (1280, 720), (d.w, d.h))
    d.ctrl_writer.close()
    check("out of view: a settings change or the idle disconnect ends it", await ended(task))
    await d.cleanup()
    task = await run()
    next(p for p in started if not p.video).proc.exit()
    check("out of view: the TV dropping off ends it", await ended(task))
    await d.cleanup()

    # x264 (Device.fast), and Android's encoder when it can't start
    async def nothing_said(*a):
        pass
    d.reader.available, d.reader.stop, d.warm_reader = True, nothing_said, nothing_said
    d.hub.video_wanted.set()
    task = await run()
    video = next(p for p in d.programs if p.video)
    check("the picture comes from x264", d.fast and video.fast and running() == ["control", "video"], running())
    config = struct.pack(">QI", 1 << 62, 8) + b"\0\0\0\1\x67\x42\xc0\x1f"

    def late():   # two frames, the second 4 s behind the first
        return struct.pack(">QI", 1 << 61 | 9_000_000, 1) + b"k" + struct.pack(">QI", 5_000_000, 1) + b"f"
    video.sockets[0][0].feed_data(config + late())
    await asyncio.sleep(0.02)
    check("x264 behind: no key frame asked for, it has no queue to drop", d.behind[1] > 3 and not video.sockets[1][1].sent, d.behind)
    video.sockets[0][0].feed_eof()
    video.last = "the encoder stopped (signal 9)"
    check("x264 ending after a picture: connect again", await ended(task) and d.fast)
    check("...and the log says why", "the encoder stopped (signal 9)" in repr(task.exception()), task.exception())
    await d.cleanup()
    task = await run()
    next(p for p in d.programs if p.video).sockets[0][0].feed_data(config)
    await asyncio.sleep(0.02)
    next(p for p in d.programs if p.video).sockets[0][0].feed_eof()
    await asyncio.sleep(0.03)
    check("x264 ending before any picture: Android's encoder instead, same session", not d.fast and not task.done())
    video = next(p for p in d.programs if p.video)
    video.sockets[0][0].feed_data(config + late())
    await asyncio.sleep(0.02)
    check("Android's encoder behind: it is restarted", video.sockets[1][1].sent == bytes([fr.MSG_RESET_VIDEO]))
    d.ctrl_writer.close()
    await ended(task)
    await d.cleanup()
    used = []
    for _ in range(fr.FAST_ENDS):   # (once above already)
        task = await run()
        used.append(d.fast)
        video = next(p for p in d.programs if p.video)
        video.sockets[0][0].feed_data(config + late())
        await asyncio.sleep(0.02)
        video.sockets[0][0].feed_eof()
        await ended(task)
        await d.cleanup()
    check("x264 breaking off again and again: no more of it", used == [True, True, False], used)
    d.fast_ends = 0
    # What x264's program says of the TV, for the journal
    noted, fr.note = [], lambda kind, **what: noted.append((kind, what))
    task = await run()
    video = next(p for p in d.programs if p.video)
    video.sockets[0][0].feed_data(config + late())
    await asyncio.sleep(0.02)

    class Out:   # its printed lines
        async def __aiter__(self):
            while bytes([fr.MSG_STATS]) not in video.sockets[1][1].sent:
                await asyncio.sleep(0.005)
            video.sockets[0][0].feed_data(late())   # (frames still come meanwhile)
            await asyncio.sleep(0.01)
            yield b'STATS {"busy":80,"ssid":"x","taken":2}\n'
    video.proc.stdout = Out()
    reads = asyncio.ensure_future(d.pipe_server_log(video))
    d.hub.video_wanted.clear()
    await asyncio.sleep(0.2)
    got = [w for k, w in noted if k == "picture" and "frames" in w]
    check("a short look is summed up when it ends, with the TV's figures and nothing else", len(got) == 1 and got[0]["frames"] == 2
          and got[0]["tv"] == {"busy": 80, "taken": 2} and video.last == "", got)
    fr.note = fr.journal.note
    reads.cancel()
    d.hub.video_wanted.set()
    d.ctrl_writer.close()
    await ended(task)
    await d.cleanup()
    x264_broken = True
    task = await run()
    await asyncio.sleep(0.03)
    video = next(p for p in d.programs if p.video)
    check("x264 can't start: Android's encoder instead, same session", not d.fast and not video.fast
          and running() == ["control", "video"] and not task.done(), running())
    d.ctrl_writer.close()
    await ended(task)
    await d.cleanup()


async def wake_key_tests():
    """Live TV on a sleeping TV wakes it first; the last app clicked meanwhile is the one opened."""
    d = make_device(fr.LAUNCHER_PKG)
    order = []

    async def wake_first():
        order.append("wake")
        await asyncio.sleep(0.01)
        d.tv_asleep = False
    d.wake_first, d.tv_asleep = wake_first, True
    d.start_app = order.append
    web = types.SimpleNamespace(hub=types.SimpleNamespace(device=d))
    fr.Web.on_message(web, {"t": "key", "c": fr.KC_LIVE_TV})
    await d.more_tasks["launch"]
    check("Live TV asleep: wake, then the key", order == ["wake"] and d.keys == [fr.KC_LIVE_TV], (order, d.keys))
    d.keys.clear()
    d.tv_asleep, d.model_keys = False, fr.MODEL_KEYS["AFTKM"]
    for code in (fr.KC_LIVE_TV, fr.KC_RECENTS, 3):
        fr.Web.on_message(web, {"t": "key", "c": code})
    check("a stick's own codes for Live TV and Recent apps", d.keys == [300, 307, 3], d.keys)
    d.tv_asleep = True
    order.clear()
    d.all_apps, d.installed = [{"p": p, "l": p} for p in ("a.a", "c.c")], {"b.b"}   # (b: on the TV, not listed yet)
    d.launch("not.there")
    check("an app that isn't on the TV is never started", not order and "launch" not in {k for k, t in d.more_tasks.items() if not t.done()})
    for p in ("a.a", "b.b", "c.c"):
        d.launch(p)
    await d.more_tasks["launch"]
    check("clicks during the wake-up: the last one wins", order == ["wake", "a.a", "wake", "c.c"], order)


def blank_tests():
    """Why the picture is black, from what the TV reported with each kind on screen."""
    plain = "sideband stream=0x0\n isSecure=false geomUsesSourceCrop=false\n hasProtectedContent=false"
    found = lambda text: "\n".join(re.findall(re.search(r"-oE '(.*?)'", fr.BLANK_CMD).group(1), text))  # noqa: E731
    for name, pkg, text, want in (
            ("AirPlay", "com.mediatek.AirplayAPK", plain + "\nsideband stream=0xeb159690", "airplay"),
            ("Live TV", "com.amazon.tv.livetv", plain + "\nisOpaque=true hasProtectedContent=true", "protected"),
            ("a screen that blocks capture", "a.b", plain + "\nisSecure=true geomUsesSourceCrop=false", "protected"),
            ("an HDMI input, even if the TV is too busy to say more", fr.HDMI_PKG, "", "hdmi"),
            ("other video sent past Android", "a.b", plain + "\nsideband stream=0x00eb159690", "direct"),
            ("AirPlay's waiting screen", "com.mediatek.AirplayAPK", plain, ""),
            ("an app that is just dark", "a.b", plain + "\n isEnabled=false isSecure=true usesDevice", "")):
        got = fr.blank_reason(pkg, found(text))
        check(f"black picture: {name}", got == want, got)


async def saver_tests():
    """The screensaver's picture is paused unless it is wanted."""
    d = make_device(fr.LAUNCHER_PKG)
    d.hub = fr.Hub()
    d.hub.device = d
    page = types.SimpleNamespace(visible=True, send=lambda *a: None)
    d.hub.clients = [page]
    d.hub.update_viewers()

    def front(pkg, act):
        d.fg_pkg, d.fg_act = pkg, act
        d.check_rest()
        return d.hub.video_wanted.is_set()
    saver = (fr.SAVER_PKG, fr.SAVER_PKG + ".MainActivity")
    check("Home: picture", front(fr.LAUNCHER_PKG, "x.Home"))
    check("screensaver: no picture, still connected", not front(*saver) and d.hub.viewer_event.is_set())
    check("its settings: picture", front(fr.SAVER_PKG, fr.SAVER_PKG + ".SettingsActivity"))
    front(*saver)
    d.note_input()
    check("an input: picture at once", d.hub.video_wanted.is_set())
    d.rest_after = 0
    check("...paused again if the screensaver goes on", not front(*saver))
    d.show_saver()
    check("Show: picture, and it stays", front(*saver) and front(*saver))
    front(fr.LAUNCHER_PKG, "x.Home")
    check("the next screensaver is paused again", not front(*saver))
    front(fr.LAUNCHER_PKG, "x.Home")
    d.note_input()
    check("opened from here (Ambient): paused at once too", not front(*saver))


def hdmi_tests():
    """Which HDMI input is in use, from the TV's own lines."""
    hw = "\n".join(f"    TvInputHardwareInfo {{id={i}, type=9, audio_type=0, audio_addr=null, hdmi_port={n}, "
                   f"cable_connection_status={c}}}" for i, n, c in ((15, 1, 2), (16, 2, 1)))
    out = lambda i: ("  mHardwareInputIdMap: x\n  sessionStateMap: ITvInputSession -> SessionState\n"  # noqa: E731
                     f"      inputId: com.tcl.tvinput/.TvPassThroughService/HW{i}\n      sessionId: e6\n" + hw)
    check("HDMI 1, nothing plugged in", fr.hdmi_now(out(15)) == ("HDMI 1", False), fr.hdmi_now(out(15)))
    check("HDMI 2, plugged in", fr.hdmi_now(out(16)) == ("HDMI 2", True))
    check("the tuner, or no input: not HDMI", fr.hdmi_now(out(2)) is None and fr.hdmi_now("") is None)


async def name_tests():
    """An app that isn't in the app list gets its name from the TV, asked for once."""
    d = make_device("com.tcl.thing")
    d.hub.broadcast_json = d.hub.sent.append
    asked = []

    async def shell(cmd, timeout=0):
        asked.append(cmd)
        return 0, "name=TCL Thing\n"
    d.adb.shell = shell
    d.name_app()
    check("name: not before the app list is known", not asked)
    d.all_apps = []
    d.name_app()
    d.name_app()
    await asyncio.sleep(0.01)
    check("name: asked once, shown in the bar", len(asked) == 1 and d.fg_label() == "TCL Thing", (asked, d.fg_label()))


async def away_tests():
    """Why the TV can't be reached goes to the pages once, not at every try."""
    d = make_device(fr.LAUNCHER_PKG)
    state = [False]

    async def port_open(addr, timeout=2.0):
        return state[0]

    async def run(*a, **k):
        return 1, "error: device unauthorized."
    d.port_open, d.adb.run = port_open, run
    for _ in range(2):
        try:
            await d.pick_route()
        except RuntimeError:
            pass
    state[0] = True
    try:
        await d.pick_route()
    except RuntimeError:
        pass
    got = [m["why"] for m in d.hub.sent if m["t"] == "away"]
    check("away: gone, then answering but not ready", got == ["gone", "unready"], got)


def health_tests():
    """The TV tab's Status from the helper's health answer, in the shell parser's form."""
    h = fr.health_from_helper({"ssid": "net", "rssi": -72, "freq": 5660, "mbps": 526, "memtotal": 2451288,
                               "memavail": 565940, "disktotal": 22889340928, "diskfree": 18533502976, "up": 81097})
    check("Status from the helper", h == {"wifi": {"ssid": "net", "rssi": -72, "ghz": 5.7, "mbps": 526},
          "storage": {"total": 22889340928, "free": 18533502976},
          "memory": {"total": 2451288 * 1024, "free": 565940 * 1024}, "uptime": 81097}, h)
    check("Status from the helper: wired, nothing else known", fr.health_from_helper({"up": 5}) == {"uptime": 5})


async def viewer_tests():
    """Connected while a page is open or a script runs; video read only while a page is in view."""
    class Page:
        visible = True
    hub = fr.Hub()
    page = Page()
    hub.clients.add(page)
    hub.update_viewers()
    check("a page in view: connected, video on", hub.watching() and hub.viewer_event.is_set() and hub.video_wanted.is_set())
    page.visible = False
    hub.update_viewers()
    check("hidden: still connected, video paused", hub.viewer_event.is_set() and not hub.video_wanted.is_set())
    page.visible = True
    hub.update_viewers()
    check("in view again: video on", hub.video_wanted.is_set())
    hub.clients.clear()
    hub.scripts = 1
    hub.update_viewers()
    check("a script alone: connected, no video", hub.viewer_event.is_set() and not hub.video_wanted.is_set())
    hub.scripts = 0
    hub.update_viewers()
    check("nothing: the idle clock runs", not hub.viewer_event.is_set())


def label_tests():
    d = make_device(fr.LAUNCHER_PKG)
    d.fg_act = "com.amazon.tv.launcher.ui.HomeActivity_vNext"
    check("launcher home is Home", d.fg_label() == "Home", d.fg_label())
    d.fg_act = "com.amazon.tv.launcher.ui.MainSettingsActivity"
    check("launcher settings is Settings", d.fg_label() == "Settings", d.fg_label())
    d.fg_act = ""
    check("no activity known: Home", d.fg_label() == "Home", d.fg_label())
    check("fg message carries the name", d.fg_msg()["label"] == "Home")


# ---- the page's pointer code, run by node against a fake canvas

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


async def order_tests():
    """Inputs reach the TV in the order they were made, also while Enter asks about the keyboard."""
    def start():
        d = make_device("com.android.chrome")
        d.wire = []
        d.key = lambda code, repeat=0: d.wire.append(code)
        d.ctrl_writer = types.SimpleNamespace(write=lambda b: d.wire.append(
            ("text", b[5:].decode()) if b[0] == fr.MSG_TEXT else b))
        web = types.SimpleNamespace(hub=types.SimpleNamespace(device=d))

        async def ask(command, expect, background=False):
            await asyncio.sleep(0.03)
            if command.startswith("put "):
                d.wire.append(("put", base64.b64decode(command[4:]).decode()))
                return {"put": d.takes}
            return {"up": 0}
        d.takes = 1
        d.reader = types.SimpleNamespace(available=True, ask=ask)
        return d, lambda **m: fr.Web.on_message(web, m)

    async def done(d):
        await asyncio.sleep(0)
        while d.waiting or d.turn and not d.turn.done():
            await asyncio.sleep(0.01)
    d, send = start()
    send(t="enter"); send(t="key", c=20); send(t="text", s="a"); send(t="enter"); send(t="enter"); send(t="key", c=22)  # noqa: E702
    await done(d)
    check("Enter, Down, a, Enter, Enter, Right arrive in that order", d.wire == [23, 20, ("text", "a"), 23, 23, 22], d.wire)

    d, send = start()
    send(t="enter"); send(t="key", c="bad"); send(t="key", c=20)  # noqa: E702
    await done(d)
    check("a bad message doesn't hold up the next ones", d.wire == [23, 20], d.wire)

    # Text: Latin letters are typed, others pasted
    d, send = start()
    send(t="text", s="caf\u00e9 " + "x" * 400)
    check("long Latin text is typed whole, in parts scrcpy takes",
          "".join(x[1] for x in d.wire) == "caf\u00e9 " + "x" * 400 and all(x[0] == "text" and len(x[1].encode()) <= 300 for x in d.wire), d.wire)
    d, send = start()
    long = "\u043f\u0440\u0438\u0432\u0435\u0442 " * 60
    send(t="text", s=long)
    await done(d)
    check("Cyrillic is put into the box, whole", d.wire == [("put", long)] and not d.hub.sent, d.wire)
    d.takes = 0
    send(t="text", s=long)
    await done(d)
    check("a box that refuses it: says so", "Latin" in d.hub.sent[-1].get("m", ""), d.hub.sent)
    d, send = start()
    for c in "\u043c\u0438\u0440":
        send(t="text", s=c)
    send(t="enter")
    await done(d)
    check("typed quickly: one after the other, and Enter comes last",
          d.wire == [("put", "\u043c"), ("put", "\u0438\u0440"), 23], d.wire)
    check("which characters have a key", [fr.has_key(c) for c in "aZ9 \u00e9\u00f1\u0439\u044f\u2026\U0001f600"] == [True] * 6 + [False] * 4)


async def close_tests():
    """Close app never force-stops a part of the TV."""
    async def close(pkg, user=()):
        d = make_device(pkg)
        d.all_apps, d.user_pkgs, ran = [{"p": "com.amazon.firebat", "l": "Prime Video"}], set(user), []

        async def shell(command, timeout=0):
            ran.append(command)
            return 0, ""
        d.adb.shell = shell
        await d.close_app()
        return ran, d.keys
    for pkg in (fr.HDMI_PKG, "com.android.systemui", "com.amazon.tv.quicksettings.ui", "com.amazon.tv.livetv", "com.android.permissioncontroller"):
        got = await close(pkg)
        check(f"close with {pkg} in front goes Home", got == ([], [3]), got)
    for pkg, user in (("com.amazon.firebat", ()), ("com.netflix.ninja", ()), ("com.android.chrome", ("com.android.chrome",)), ("com.mediatek.AirplayAPK", ())):
        got = await close(pkg, user)
        check(f"close with {pkg} in front stops it", got == ([f"am force-stop {pkg}"], []), got)


async def unreadable_tests():
    """A screen that can't be read: nothing is pressed, and an old dump is never used."""
    check("the old dump is removed before a new one", fr.UI_DUMP_CMD.startswith(f"rm -f {fr.UI_DUMP};"), fr.UI_DUMP_CMD)
    for name, err, dumps in (("no window", RuntimeError("no active window"), 0), ("the reader and the dump both fail", RuntimeError("exited"), 1)):
        d = make_device(fr.LAUNCHER_PKG)
        ran = []

        async def fail(*a, **k):
            raise err

        async def shell(command, timeout=0):
            ran.append(command)
            return 0, "cat: no such file"
        d.reader = types.SimpleNamespace(available=True, click=fail, read=fail, ask=fail)
        d.adb.shell = shell
        ok = await d.dpad_click(100, 100)
        check(f"click, {name}: nothing pressed, and it says so",
              ok is False and not d.keys and len(ran) == dumps and d.hub.sent[-1].get("m") == fr.UNREADABLE, (ok, d.keys, ran, d.hub.sent))


async def news_tests():
    """The helper's own news ({"ev"}) between answers, and what the server does with it."""
    adb = types.SimpleNamespace(on_timeout=lambda what: None)
    rd = fr.ScreenReader(adb)
    out, news = asyncio.StreamReader(), []

    class In:
        def write(self, b):
            if b == b"pkg\n":
                out.feed_data(b'{"ev":1}\n{"n":["left over"]}\n{"pkg":"a.b"}\n{"ev":1}\n')
            if b == b"die\n":
                out.feed_eof()

        async def drain(self):
            pass
    rd.proc = types.SimpleNamespace(stdin=In(), stdout=out, returncode=None, kill=lambda: None)
    rd.on_change = lambda: news.append(1)
    fr.spawn(rd.listen(rd.proc))
    got = await rd.ask("pkg", "pkg")
    await asyncio.sleep(0)
    check("news between answers isn't taken for one", got == {"pkg": "a.b"} and len(news) == 2, (got, news))
    try:
        await asyncio.wait_for(rd.ask("die", "pkg"), 1)
        said = ""
    except Exception as e:  # noqa: BLE001
        said = repr(e)
    check("the helper ending fails the request at once", "exited" in said and rd.proc is None, said)

    d = make_device("a.b")
    d.hub.scripts, d.ctrl_writer = 0, object()
    d.hub.clients.add(1)
    d.name_app = lambda: None
    d.all_apps, d.fg_act = [], "x"
    answers = [{"pkg": "a.b", "ap": "c.d", "act": "y", "awake": True}] * 2 + [{"pkg": "c.d", "ap": "c.d", "act": "y", "awake": True}]
    asked = []

    async def ask(command, expect, background=False):
        asked.append(d.fg_pkg)
        return answers[min(len(asked), len(answers)) - 1]
    d.reader = types.SimpleNamespace(available=True, running=True, ask=ask)
    settle, fr.FG_SETTLE = fr.FG_SETTLE, 0.01
    task = asyncio.ensure_future(d.poll_foreground())
    await asyncio.sleep(0.05)
    check("no news: the TV isn't asked", not asked, asked)
    d.changed.set()
    await asyncio.sleep(0.1)
    check("news: asked at once, until the new screen's window is up", d.fg_pkg == "c.d" and len(asked) == 3, (d.fg_pkg, asked))
    check("the half-opened screen was never shown", [m["pkg"] for m in d.hub.sent if m.get("t") == "fg"] == ["c.d"], d.hub.sent)
    asked.clear()
    answers[:] = [{"pkg": "panel", "ap": "c.d", "act": "y", "awake": True}]
    d.changed.set()
    await asyncio.sleep(0.15)
    check("a panel over an app is shown too", d.fg_pkg == "panel" and len(asked) == fr.FG_TRIES, (d.fg_pkg, len(asked)))
    task.cancel()
    fr.FG_SETTLE = settle


async def copy_tests():
    """Our files are copied to the TV only when it doesn't have the same ones."""
    async def copied(there):
        d = make_device("a.b")
        d.audio_mode, d.reader.available, pushed = "off", True, []

        async def run(*a, **k):
            pushed.append(os.path.basename(a[1]))
            return 0, ""

        async def shell(command, timeout=0):
            if command.startswith("pm "):
                raise ConnectionError("far enough")
            return 0, there

        async def nothing():
            pass
        d.pick_route, d.adb.run, d.adb.shell = nothing, run, shell
        try:
            await d.session()
        except ConnectionError:
            pass
        return pushed
    files = [fr.SERVER_JAR, fr.HELPER_JAR, fr.ENCODER]
    names, sums = [os.path.basename(f) for f in files], [fr.file_md5(f) + "  x\n" for f in files]
    for name, there, want in (("all there", "".join(sums), []), ("a new helper", sums[0] + sums[2], names[1:2]),
                              ("a new encoder", sums[0] + sums[1], names[2:]), ("none", "", names)):
        got = await copied(there)
        check(f"copying, {name}: {want or 'nothing'}", got == want, got)
    big = os.path.basename(fr.ENCODER64)
    for name, there, want in (("a 32-bit TV", sums[0] + sums[1] + "armeabi-v7a,armeabi\n", names[2:]),
                              ("a 64-bit TV", sums[0] + sums[1] + "arm64-v8a\n", [big]),
                              ("a 64-bit TV with the other encoder", "".join(sums) + "arm64-v8a,armeabi-v7a\n", [big]),
                              ("a 64-bit TV with its own", sums[0] + sums[1] + fr.file_md5(fr.ENCODER64) + "  x\narm64-v8a\n", [])):
        got = await copied(there)
        check(f"the encoder for {name}", got == want, got)


def options_tests():
    """Settings changed while connecting are noticed once connected (Device.session)."""
    d = make_device("a.b")
    was = d.stream_options()
    save, fr.save_setting = fr.save_setting, lambda *a: None
    d.set_quality("sharp")
    fr.save_setting = save
    check("a size picked while connecting differs from the session's", d.stream_options() != was)


def log_tests():
    with tempfile.TemporaryDirectory() as folder:
        path = os.path.join(folder, "log")
        with open(path, "ab") as f:
            f.write(b"".join(b"line %d\n" % i for i in range(1000)))
            f.flush()
            fr.trim_log(path, f.fileno(), 100_000)
            check("a short log is left alone", os.path.getsize(path) == 8890, os.path.getsize(path))
            fr.trim_log(path, f.fileno(), 4000)
            f.write(b"next\n")
        lines = open(path).read().splitlines()
        check("a long log keeps its newest half, whole lines, and goes on",
              lines[-2:] == ["line 999", "next"] and lines[0].startswith("line ") and 1900 < os.path.getsize(path) <= 2010, (lines[:1], lines[-2:]))
        path = os.path.join(folder, "d.json")
        open(path, "w").close()
        fr.save_json_file(path, {"a": 1})
        check("saved TV details are for this user only", os.stat(path).st_mode & 0o777 == 0o600 and fr.load_json_file(path) == {"a": 1})


def black_page_tests():
    """How often the page asks why its picture is black (each answer is ~0.5 s of work for the TV)."""
    node = shutil.which("node")
    if not node:
        return
    src = open(os.path.join(HERE, "..", "firetv_remote.py"), encoding="utf-8").read()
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
    src = open(os.path.join(HERE, "..", "firetv_remote.py"), encoding="utf-8").read()
    js = src[src.index("<script>"):src.index("</script>")]
    names = re.findall(r"^(?:async )?function (\w+)", js, re.M)
    twice = sorted({n for n in names if names.count(n) > 1})
    check("page: no two functions share a name", len(names) > 50 and not twice, twice)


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
    src = open(os.path.join(HERE, "..", "firetv_remote.py"), encoding="utf-8").read()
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


asyncio.run(wheel_tests())
asyncio.run(enter_tests())
asyncio.run(script_tests())
asyncio.run(system_tests())
asyncio.run(xray_tests())
short_delay_tests()
asyncio.run(viewer_tests())
health_tests()
blank_tests()
hdmi_tests()
asyncio.run(saver_tests())
asyncio.run(name_tests())
asyncio.run(away_tests())
lag_tests()
asyncio.run(wake_tests())
asyncio.run(pause_tests())
asyncio.run(wake_key_tests())
label_tests()
asyncio.run(order_tests())
asyncio.run(close_tests())
asyncio.run(unreadable_tests())
asyncio.run(news_tests())
asyncio.run(copy_tests())
options_tests()
log_tests()
black_page_tests()
page_name_tests()
page_tests()
print("all passed" if not failures else f"{failures} failed")
sys.exit(1 if failures else 0)
