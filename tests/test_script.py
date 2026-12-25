"""The script language: reading it, saved scripts, running it, and Record (no TV needed)."""
import asyncio
import os
import types

from common import check, fr, make_device, run

P = fr.parse_script


def error(src):
    try:
        P(src)
        return ""
    except fr.ScriptError as e:
        return str(e)


def key(name):
    return {"t": "key", "c": fr.SCRIPT_KEYS[name]}


def make(items):
    """A Script on a pretend TV that shows items: [(l, t, r, b, highlighted, text)]."""
    sent, out = [], []
    dev = types.SimpleNamespace(w=960, h=540, all_apps=[{"p": "a.yt", "l": "YouTube"}, {"p": "a.q", "l": "QuickSettings"}],
                                more_tasks={}, nav_task=None, grid_task=None, fg_pkg="", note_input=lambda: None,
                                said=[])
    dev.say = dev.said.append
    dev.fg_label = lambda: "Settings"

    async def foreground():
        return None
    dev.read_foreground = foreground
    hub = types.SimpleNamespace(device=dev, web=types.SimpleNamespace(on_message=sent.append))
    sc = fr.Script(hub, out.append)

    async def texts():
        return list(items() if callable(items) else items)

    async def quick(t=0):
        await asyncio.sleep(0)
    sc.texts, sc.settle = texts, quick
    return sc, sent, out


async def fails(sc, src):
    try:
        await sc.run(P(src))
        return ""
    except fr.ScriptError as e:
        return str(e)


EVERY_COMMAND = '''# test
home; down 3; right x2; ok
hold ok 1.5s
type "hello; world"
open youtube
click "Sign in"
click 960 540; tap 100 200
swipe 960 800 960 300 0.5
wait 2; wait 300ms
wait for "Search" 20s
wait gone "Loading"
if "Skip intro"
  click "Skip intro"
else
  say "no intro"
end
if not "Home"; home; end
if focused "About"; ok; end
if not highlighted "Sleep"; ok; end
enter; press enter 2
click "Sign in" 15s; click "Sign in" 15; click Sign in; highlight "About"; highlight "About" 2s
wait until "Search"; wait until not "Loading" 20s; wait for focused "About"; wait until keyboard 5s
wait until screen "Settings"; if keyboard; enter; end; if not screen "Home"; home; end
repeat until focused "About"
  down
end
if "keyboard"; stop "found the word"; end
stop
repeat 3
  right
end
look; screenshot test shot; sound mac; input hdmi 2; input; close; search; help
press vol+ 2
'''


def language_tests():
    """Every command parses, and each mistake gets a message."""
    check("every command and form parses", error(EVERY_COMMAND) == "" and len(P(EVERY_COMMAND)) > 40, error(EVERY_COMMAND))
    for bad in ("dance", "repeat 0; ok; end", "repeat 1001; ok; end", "repeat x; ok; end", "repeat 2 3; ok; end", "down 0", "repeat 3; right", "end", "wait for", "click", 'type "abc', "sound loud",
                "wait 2 3", "input hdmi x", "tap 5", 'if "a" "b"; end', "wait banana",
                "if focused; end", 'if focused "a" "b"; end', "hold ok 11s", "see", 'if see "a"; end',
                "repeat until; end", 'repeat until "a"', "wait until", 'wait until "a" 2 3', "wait gone keyboard",
                'click ""', "if screen; end", "center", "playpause", "highlight"):
        check(f"a mistake: {bad}", error(bad) != "")
    # conditions: (negate, kind, text, focused)
    for src, want in (('if focused "About"; end', (False, "text", "About", True)), ('if not "Home"; end', (True, "text", "Home", False)),
                      ("if keyboard; end", (False, "keyboard", "", False)), ('if not screen "Settings"; end', (True, "screen", "Settings", False)),
                      ('if "keyboard"; end', (False, "text", "keyboard", False)), ('if "not"; end', (False, "text", "not", False))):
        check(f"condition: {src}", P(src)[0][0] == "if" and P(src)[0][2] == want, P(src)[0][:3])
    # click waits: default 5s; a time needs a unit unless the text was quoted
    for src, want in (('click "Sign in"', ("Sign in", 5.0)), ('click "Sign in" 15', ("Sign in", 15.0)),
                      ("click Option 2", ("Option 2", 5.0)), ("click Sign in 2s", ("Sign in", 2.0)), ('click "12" "5"', ("12 5", 5.0))):
        check(f"{src}: its text and time", P(src)[0][3] == want, P(src)[0][3])
    check("click with two numbers is a point", P("click 12 5")[0][2] == "clickxy")
    check("wait gone is wait until not", P('wait gone "Loading"')[0][3] == ((True, "text", "Loading", False), 10.0))
    check("wait for is wait until", P('wait for "X" 3')[0][3] == P('wait until "X" 3')[0][3])
    n = P('repeat until focused "About"; down; end')[0]
    check("repeat until", n[0] == "until" and n[2] == (False, "text", "About", True) and len(n[3]) == 1, n)
    # matching: the whole text, then its start, then a later word that starts with it
    for q, text, want in (("on", "on", 0), ("on", "online", 1), ("on", "turn on", 2), ("on", "controllers", None),
                          ("sound", "display & sounds", 2), ("+", "vol+", None), ("about", "(about)", 2)):
        check(f"does {q!r} find {text!r}", fr.script_rank(q, text) == want, fr.script_rank(q, text))


def condition_tests():
    """and, or, else if, try, scroll to: and what is said about a mistake in them."""
    a, b, c = ((False, "text", x, False) for x in "ABC")
    check("or", P('if "A" or "B"; end')[0][2] == ("or", [a, b]))
    check("and binds tighter than or", P('if "A" or "B" and "C"; end')[0][2] == ("or", [a, ("and", [b, c])]))
    check("a time after or", P('wait until "A" or "B" 20s')[0][3] == (("or", [a, b]), 20.0))
    check("quoted or is text", P('if "or"; end')[0][2] == (False, "text", "or", False))
    check("not keyboard or a text", P('if not keyboard or "A"; end')[0][2][0] == "or")
    for src, part in (('if focused "A" or "B"; end', "write focused again"), ('if screen "A" or "B"; end', "write screen again"),
                      ('if not "A" or "B"; end', "covers only"), ('if "A" or; end', "what comes after"),
                      ('click "A" and "B"', "one at a time"), ('if "A"; ok; else ok; end', "own line after else"),
                      ('clcik "A"', 'did you mean "click"'), ('zzzz', "try help"), ('try down', "try goes before"),
                      ('try', "say what to try"), ('scroll "A"', "say what to scroll to"), ('scroll to', "say what to scroll to"),
                      ('if "A"; else if "B"; ok', 'has no "end"'), ('wait gone "A" or "B"', "takes a text")):
        check(f"error: {src}", part in error(src), error(src))
    n = P('if "A"; ok; else if "B"; back; else; home; end; up')
    check("else if keeps its condition, and one end closes both",
          len(n) == 2 and n[0][4][0][:3] == ("if", 1, b) and n[0][4][0][4][0][3][2] == "home", n)
    check("click A or B", P('click "A" or "B" 15')[0][3] == (("A", "B"), 15.0))
    check("without quotes, or is part of the text", P("click Trick or Treat")[0][3] == ("Trick or Treat", 5.0))
    check("scroll to", P('scroll to "A"')[0][3] == ("A", "down") and P('scroll up to "A" or "B"')[0][3] == (("A", "B"), "up"))
    for t in ('say "hi"', "it's", '''both " and ' here''', "a; b # c", '"', "plain"):
        check(f"quoting {t}", P("type " + fr.script_quote(t))[0][3] == (t,), fr.script_quote(t))


def saved_tests():
    fr.write_script("Bedtime", 'stop "x"')
    check("saved under its name, private", os.stat(os.path.join(fr.SCRIPTS_DIR, "Bedtime.ftv")).st_mode & 0o777 == 0o600)
    fr.write_script("bedtime", "home")
    check("names ignore case", fr.saved_scripts() == ["Bedtime"] and fr.read_script("Bedtime") == "home")
    for bad in ("", "../x", ".x", "a:b", "x" * 61):
        try:
            fr.write_script(bad, "ok")
            check(f"name refused: {bad[:10]!r}", False)
        except ValueError:
            check(f"name refused: {bad[:10]!r}", True)
    check("run", P("run bedtime")[0][2] == "Bedtime")
    check("ftv NAME", fr.script_shorthand("bedtime\n") == 'run "Bedtime"')
    check("commands come before names", fr.script_shorthand("home") == "home" and fr.script_shorthand("nope") == "nope")
    check("a near miss", 'did you mean "Bedtime"' in error("run bedtme"), error("run bedtme"))
    check("a bare name in a script", "run bedtime" in error("bedtime"), error("bedtime"))
    fr.write_script("a", "run b")
    fr.write_script("b", "run a")
    check("a loop is found before running", "run itself" in error("run a"), error("run a"))
    fr.write_script("b", "ok\nbanana")
    check("an error names the script and its line", 'line 1: in "a", line 1: in "b", line 2: unknown' in error("run a"), error("run a"))


async def run_tests():
    fr.SCRIPT_SCROLL_WAIT = 0.02
    sc, sent, out = make([(0, 0, 100, 50, True, "Sign up"), (0, 60, 100, 99, False, "Not now")])
    await sc.run(P('try click "Skip" 0.1s; ok'))
    check("try carries on", sent == [key("ok")] and any("skipped" in o for o in out), (sent, out))
    sent.clear()
    await sc.run(P('click "Skip" or "Not now"'))
    check("click A or B takes the one that is there", sent == [{"t": "click", "x": 25.0, "y": 39.75}], sent)
    sent.clear()
    await sc.run(P('if "Nope"; ok; else if "Sign up" and not "Nope"; back; else; home; end'))
    check("else if and and", sent == [key("back")], sent)
    e = await fails(sc, 'click "Sign in" 0.1s')
    check("a missing text says what is close", 'closest on screen: "Sign up"' in e, e)
    e = await fails(sc, "open yuotube")
    check("a missing app says what is close", 'closest: "YouTube"' in e, e)
    sent.clear()
    await sc.run(P("open settings"))
    check("open settings is the System button, not QuickSettings", sent == [{"t": "system", "a": "settings"}], sent)
    wait, fr.SCRIPT_OPEN_WAIT = fr.SCRIPT_OPEN_WAIT, 0.5
    e = await fails(sc, "open youtube")
    check("open: an error if the app doesn't come up", "YouTube did not open after 0.5s" in e, e)
    check("try open: carries on", await fails(sc, "try open youtube") == "")

    async def picker():
        sc.dev.fg_pkg = "com.amazon.ftv.profilepicker"
    front, sc.dev.read_foreground = sc.dev.read_foreground, picker
    check("open: a picker in front of the app counts", await fails(sc, "open youtube") == "")
    sc.dev.read_foreground, sc.dev.fg_pkg, fr.SCRIPT_OPEN_WAIT = front, "", wait
    fr.write_script("inner", 'back\nstop\nhome')
    sent.clear()
    await sc.run(P("run inner; ok"))
    check("stop ends only the saved script", sent == [key("back"), key("ok")], sent)
    fr.SCRIPT_MAX_STEPS, keep = 20, fr.SCRIPT_MAX_STEPS
    fr.write_script("inner", "repeat 50; ok; end")
    sc.steps = 0
    check("try does not hide a runaway script", "stopped after 20 steps" in await fails(sc, "try run inner"))
    fr.SCRIPT_MAX_STEPS = keep

    # a list of 12 items, 4 on screen, that scrolls with the highlight
    names, at = [f"Item {i}" for i in range(11)] + ["About"], [0]

    def screen():
        top = max(0, at[0] - 3)
        return [(0, i * 60, 100, i * 60 + 50, top + i == at[0], names[top + i]) for i in range(4)]
    sc, sent, out = make(screen)

    def press(m):
        sent.append(m)
        at[0] = max(0, min(11, at[0] + {20: 1, 19: -1}.get(m.get("c"), 0)))
    sc.hub.web.on_message = press
    await sc.run(P('scroll to "About"'))
    check("scroll to stops as soon as it shows", sent == [key("down")] * 11, len(sent))
    await sc.run(P('scroll up to "Item 0"'))
    check("scroll up to", at[0] <= 3, at)
    e = await fails(sc, 'scroll to "Abuot"')
    check("scroll to stops at the end of the list and says what is close",
          "to the end" in e and '"About"' in e and at[0] == 11, e)


async def record_tests():
    sent, lines, pw = [], [], [0]
    screen = [[0, 0, 200, 100, 0, "Settings"], [0, 200, 200, 300, 0, "Item"], [400, 200, 600, 300, 0, "Item"]]

    class Reader:
        async def ask(self, cmd, expect):
            if pw[0] is None:
                raise RuntimeError("asleep")
            return {"pw": pw[0]} if cmd == "pw" else {"t": screen, "w": 1920}
    dev = types.SimpleNamespace(w=960, h=540, reader=Reader(), fg_pkg="x", all_apps=[{"p": "a.yt", "l": "YouTube"}],
                                inputs=[{"id": "i2", "name": "HDMI 2"}], wheel_finger=None, last_wheel_key=0, wheel_code=0,
                                clamp=lambda x, y: (x, y), app_label=lambda p: "YouTube")

    def carry_out(m):
        sent.append(m)
        if m["t"] == "wheel":
            dev.last_wheel_key, dev.wheel_code = len(sent), 20

    def emit(line, again):
        if again:
            lines.pop()
        lines.append(line)

    async def record(*msgs):
        sent.clear()
        lines.clear()
        r = fr.Recorder(types.SimpleNamespace(hub=types.SimpleNamespace(device=dev), on_message=carry_out), emit)
        now = 100.0
        for m in msgs:
            if isinstance(m, (int, float)):
                now += m
            else:
                r.queue.put_nowait((m, now))
        r.stop()
        await r.task
        check("record: everything is carried out, in order", sent == [m for m in msgs if isinstance(m, dict)], sent)
        for ln in lines:
            check(f"record: {ln!r} is a valid line", not error(ln), error(ln))
        return list(lines)
    text = lambda s: [{"t": "text", "s": c} for c in s]  # noqa: E731
    got = await record(key("down"), key("down"), key("ok"), 3, key("down"), {"t": "enter"})
    check("record: keys are counted, a pause after ok becomes a wait", got == ["down 2", "ok", "wait 3", "down", "enter"], got)
    got = await record({"t": "click", "x": 50, "y": 25}, 6, {"t": "click", "x": 250, "y": 125}, {"t": "click", "x": 50, "y": 125})
    check("record: a click is its text, a point when the text is not enough",
          got == ['click "Settings"', "wait 5", "click 500 250", 'click "Item"'], got)
    got = await record(*text('say "hi" x'), key("delete"), key("delete"))
    check("record: typing is one line, corrections included", got == ["type 'say \"hi\"'"], got)
    pw[0] = 1
    got = await record(*text("hunter2"), key("delete"), *text("3"), {"t": "enter"})
    check("record: a password is never written down", len(got) == 2 and "hunter" not in str(got) and got[1] == "enter"
          and "password" in got[0], got)
    pw[0] = None
    got = await record(*text("hunter2"))
    check("record: nor when the TV can't say", len(got) == 1 and "hunter" not in got[0], got)
    got = await record({"t": "launch", "p": "com.amazon.firetv.youtube"}, {"t": "system", "a": "settings"}, {"t": "launch", "p": "a.yt"},
                       {"t": "input", "id": "i2"}, {"t": "closeapp"}, {"t": "audio", "mode": "off"})
    check("record: apps, System, inputs, sound", got[1:] == ['open "Settings"', 'open "YouTube"', "input hdmi 2", "close", "sound tv"], got)
    got = await record({"t": "touch", "a": 0, "x": 100, "y": 400}, .1, {"t": "touch", "a": 2, "x": 100, "y": 200}, .4,
                       {"t": "touch", "a": 1, "x": 100, "y": 100}, {"t": "wheel", "x": 1, "y": 1, "dy": 99})
    check("record: drags and scrolling", got == ["swipe 200 800 200 200 0.5s", "down"], got)


async def runner_tests():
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


async def command_tests():
    """What each command makes the remote do."""
    d = make_device("a.b")
    d.ctrl_writer = object()
    d.w, d.h = 960, 540
    sent, out, held = [], [], []
    d.hub.device = d
    d.hub.web = types.SimpleNamespace(on_message=sent.append)
    d.all_apps = [{"p": "a.yt", "l": "YouTube"}]
    sc = fr.Script(d.hub, out.append)

    async def quick(t=0):
        await asyncio.sleep(0)

    async def nothing():
        pass

    async def hold_key(code, secs):
        held.append((code, secs))

    async def png():
        return b"PNG"

    async def load_inputs():
        d.inputs = [{"id": "x/HW2", "name": "HDMI 2", "plugged": True}]
    sc.settle, d.read_foreground, d.hold_key, d.screenshot, d.load_inputs = quick, nothing, hold_key, png, load_inputs

    async def do(src):
        sent.clear()
        out.clear()
        await sc.run(P(src))
        return list(sent)
    check("type: long text goes in parts of 300, whole", [m["s"] for m in await do("type " + "x" * 700)] == ["x" * 300, "x" * 300, "x" * 100], sent)
    got = await do("tap 960 540")
    check("tap: down and up at that place, in the picture's size", [(m["a"], m["x"], m["y"]) for m in got] == [(fr.TOUCH_DOWN, 480, 270), (fr.TOUCH_UP, 480, 270)], got)
    got = await do("swipe 100 1000 100 200 0.1s")
    ys = [m["y"] for m in got]
    check("swipe: one finger from here to there", [m["a"] for m in got[:1] + got[-1:]] == [fr.TOUCH_DOWN, fr.TOUCH_UP] and ys == sorted(ys, reverse=True)
          and (ys[0], ys[-1]) == (500, 100) and all(m["a"] == fr.TOUCH_MOVE for m in got[1:-1]) and len(got) > 4, got)
    await do("down 3; ok")
    check("each step is said, with how often", out == ["down x3", "ok"], out)
    d.fg_pkg = "a.yt"
    await do("close")
    check("close says what it closes", out == ["close YouTube"], out)
    await do("hold ok 1.5s")
    check("hold", held == [(fr.KC_CENTER, 1.5)], held)
    check("sound, close, search", await do("sound mac; close; search") == [{"t": "audio", "mode": "mac"}, {"t": "closeapp"}, {"t": "search"}], sent)
    check("input hdmi 2", await do("input hdmi 2") == [{"t": "input", "id": "x/HW2"}], sent)
    check("...one the TV doesn't have is an error", "no HDMI 4" in await fails(sc, "input hdmi 4"))
    d.hub.sent.clear()
    await do('say "hi"')
    check("say is shown over the picture", d.hub.sent[-1].get("m") == "hi", d.hub.sent)
    d.fg_pkg = "a.yt"
    check("open: says which app it took", await do("open youtu") == [{"t": "launch", "p": "a.yt"}] and "open YouTube" in out, (sent, out))
    items = [(400, 200, 500, 240, False, "Second"), (0, 200, 100, 240, True, "First"), (0, 201, 100, 241, True, "First")]

    async def texts():
        return items

    async def no_keyboard():
        return False
    sc.texts, d.keyboard_up = texts, no_keyboard
    await do("look")
    check("look: each text once, in reading order, the highlighted one marked", [ln.split('"')[:2] for ln in out[1:]] == [["  > ", "First"], ["    ", "Second"]], out)
    home, folder = os.environ["HOME"], os.path.dirname(fr.SCRIPTS_DIR)
    os.makedirs(os.path.join(folder, "Downloads"))
    os.environ["HOME"] = folder   # (not into the real Downloads)
    try:
        await do('screenshot "a/b"; screenshot "a/b"')
    finally:
        os.environ["HOME"] = home
    check("screenshots: a safe name, and never over an older one", sorted(os.listdir(os.path.join(folder, "Downloads"))) == ["a-b 2.png", "a-b.png"], out)

    # run_script: connects first, tells how it ended, and lets the TV go again
    d.hub.scripts, d.hub.update_viewers = 0, lambda: None
    d.ctrl_writer = None

    async def connect():
        await asyncio.sleep(0.05)
        d.ctrl_writer = object()
    asyncio.ensure_future(connect())
    said = []
    r = await fr.run_script(d.hub, "sound tv", said.append)
    check("a script waits for the connection", r == "done" and said[0] == "connecting to the TV..." and said[-1] == "done" and d.hub.scripts == 0, said)
    check("a mistake is told before anything is done", (await fr.run_script(d.hub, "sound tv\ndance", said.append)).startswith("error: line 2") and d.hub.scripts == 0, said[-1])
    job = asyncio.ensure_future(fr.run_script(d.hub, "wait 30", said.append))
    await asyncio.sleep(0.02)
    job.cancel()
    await asyncio.gather(job, return_exceptions=True)
    check("a stopped script says so, and lets the TV go", said[-1] == "stopped" and d.hub.scripts == 0, said[-1])


run(language_tests, condition_tests, saved_tests, run_tests, record_tests, runner_tests, command_tests)
