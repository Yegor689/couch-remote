"""Clicks, scrolling, typed text and Enter: how they reach the TV, and in which order (no TV needed)."""
import asyncio
import base64
import struct
import types

from common import bare_device, check, fr, make_device, run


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


async def wire_tests():
    """What clicks and keys look like to the control program (scrcpy's messages)."""
    d = bare_device("a.b")
    d.w, d.h = 960, 540
    sent = []
    d.ctrl_writer = types.SimpleNamespace(write=sent.append)
    d.key(fr.KC_DOWN)
    keys = [struct.unpack(">BBiii", b) for b in sent]
    check("a key goes down and up", keys == [(fr.MSG_KEY, fr.KEY_DOWN, 20, 0, 0), (fr.MSG_KEY, fr.KEY_UP, 20, 0, 0)], keys)
    sent.clear()
    d.click(5000, -7)
    at = [struct.unpack(">BBqiiHHHii", b)[3:5] for b in sent]
    check("a click outside the picture lands on its edge", len(at) == 2 and all(0 <= x < 1920 and y == 0 for x, y in at), at)
    sent.clear()
    await d.hold_key(fr.KC_CENTER, 0.5)
    keys = [struct.unpack(">BBiii", b) for b in sent]
    check("a held key: down, repeats counted, and up at the end", keys[0][1:4] == (fr.KEY_DOWN, 23, 0) and keys[-1][1] == fr.KEY_UP
          and [k[3] for k in keys[1:-1]] == list(range(1, len(keys) - 1)) and len(keys) > 3, keys)
    sent.clear()
    job = asyncio.ensure_future(d.hold_key(fr.KC_CENTER, 5))
    await asyncio.sleep(0.02)
    job.cancel()
    await asyncio.gather(job, return_exceptions=True)
    check("a hold that is stopped still lets go of the key", struct.unpack(">BBiii", sent[-1])[1] == fr.KEY_UP and len(sent) == 2, len(sent))


run(wheel_tests, enter_tests, order_tests, unreadable_tests, wire_tests)
