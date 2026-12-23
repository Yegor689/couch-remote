"""Offline tests for saved scripts, try, scroll to, and/or, error hints and Record (no TV needed)."""
import asyncio
import os
import sys
import tempfile
import types

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import firetv_remote as fr  # noqa: E402

failures = 0
P = fr.parse_script


def check(name, cond, detail=""):
    global failures
    print(("PASS " if cond else "FAIL ") + name + (f"  ({detail})" if detail and not cond else ""))
    failures += not cond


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


def parser_tests():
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


with tempfile.TemporaryDirectory() as folder:
    fr.SCRIPTS_DIR = os.path.join(folder, "scripts")
    parser_tests()
    saved_tests()
    asyncio.run(run_tests())
    asyncio.run(record_tests())
print("all passed" if not failures else f"{failures} FAILED")
sys.exit(1 if failures else 0)
