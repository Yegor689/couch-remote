"""Reaching the TV: which way, what is copied there, and what is said when it doesn't answer (no TV needed)."""
import asyncio
import os
import tempfile
import types

from common import check, fr, make_device, run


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


async def route_tests():
    """Which way to the TV is used: the first that answers and that adb accepts."""
    async def pick(up, state=(0, "device\n"), via="auto"):
        """up: the ways that answer; state: what adb says of the TV there, or a function of the way."""
        d = make_device("a.b")
        d.via, ran = via, []
        names = {a: k for k, a in d.addrs.items()}

        async def port_open(addr, timeout=2.0):
            return names[addr] in up

        async def run(*a, **k):
            ran.append((a[0], names.get(a[1])) if len(a) > 1 else a[0])
            if a[0] == "get-state":
                r = state(names[d.adb.serial]) if callable(state) else state
                if isinstance(r, Exception):
                    raise r
                return r
            return 0, ""
        d.port_open, d.adb.run = port_open, run
        try:
            await d.pick_route()
        except RuntimeError:
            return None, d.away, ran
        return d.route_key, d.away, ran
    both = ("home", "tailscale")
    check("both answer: the home network", (await pick(both))[0] == "home")
    d = make_device("a.b")
    d.installed, d.remote = {"x.y", "com.netflix.ninja"}, "pro"
    check("a page is told which apps and which remote the TV has",
          d.apps_msg() == {"t": "apps", "installed": ["com.netflix.ninja", "x.y"], "remote": "pro"}, d.apps_msg())
    check("...Tailscale if that is preferred", (await pick(both, via="tailscale"))[0] == "tailscale")
    check("away from home: Tailscale", (await pick(("tailscale",)))[0] == "tailscale")
    check("a preferred way that doesn't answer isn't insisted on", (await pick(("home",), via="tailscale"))[0] == "home")
    check("the way not used any more is disconnected", ("disconnect", "tailscale") in (await pick(both))[2])
    for what, answer in (("waits for Allow", (0, "error: device unauthorized.\n")), ("isn't known to adb", (1, "error: device 'x' not found\n")),
                         ("is offline", (0, "offline\n")), ("failed, whatever it says", (1, "device\n")), ("doesn't answer adb", asyncio.TimeoutError())):
        key, away, _ = await pick(both, lambda way: answer if way == "home" else (0, "device\n"))   # noqa: B023
        check(f"a TV that {what} on one way: the other way", key == "tailscale", key)
        key, away, _ = await pick(both, answer)
        check(f"...on both: not connected, and it says why", key is None and away == "unready", (key, away))


async def keep_trying_tests():
    """The connection is made anew when it breaks, and rests while nobody watches."""
    d = make_device("a.b")
    d.hub = hub = fr.Hub()
    told = []
    hub.broadcast_json, hub.device = told.append, d
    d.helpers_started = True   # (the loops beside it aren't tested here)
    sessions, tidied = [], []

    async def session():
        sessions.append(1)
        if len(sessions) == 1:
            raise ConnectionError("lost")
        if len(sessions) == 2:
            d.switching, d.switch_msg = True, "Switching quality..."
            raise ConnectionError("closed for it")
        if len(sessions) == 3:
            d.idling = True
            hub.clients.clear()
            hub.update_viewers()
            raise ConnectionError("closed for it")
        await real(9)

    async def cleanup():
        tidied.append(1)

    async def quick(t):
        naps.append(t)
        await real(0)
    naps, real = [], asyncio.sleep
    d.session, d.cleanup = session, cleanup
    task = asyncio.ensure_future(d.run_forever())
    await real(0.02)
    check("nobody watching: no connection", not sessions)

    class Page:
        visible = True
    page = Page()
    asyncio.sleep = quick
    try:
        hub.clients.add(page)
        hub.update_viewers()
        for _ in range(50):
            await real(0)
        check("broken off: tidied up, said, and tried again after a moment", len(sessions) == 3 and len(tidied) == 3 and naps == [2]
              and any("Lost the TV" in m.get("m", "") for m in told), (len(sessions), tidied, naps))
        check("a change of the settings: at once, with its own words", any(m.get("m") == "Switching quality..." for m in told))
        check("disconnected because nobody watched: stays so", len(sessions) == 3 and not d.idling)
        hub.clients.add(page)
        hub.update_viewers()
        for _ in range(20):
            await real(0)
        check("...until a page opens", len(sessions) == 4, len(sessions))
    finally:
        asyncio.sleep = real
        task.cancel()


async def adb_tests():
    """adb itself, played by a small program: answers, errors, and one that hangs."""
    with tempfile.TemporaryDirectory() as folder:
        path = os.path.join(folder, "adb")
        with open(path, "w") as f:
            f.write('#!/bin/sh\ncase "$*" in *hang*) exec sleep 20;; *bad*) echo oops >&2; exit 3;; esac\nprintf "%s|" "$@"\n')
        os.chmod(path, 0o755)
        adb = fr.Adb(path, "tv:1")
        slow = []
        adb.on_timeout = slow.append
        check("the TV is named, and a command stays one piece", await adb.shell("ls 'a b'; id") == (0, "-s|tv:1|shell|ls 'a b'; id|"))
        check("without the TV's name where it isn't wanted", await adb.run("connect", "x", serial=False) == (0, "connect|x|"))
        check("a failed command: its number and its words", await adb.run("bad") == (3, "oops\n"))
        start = fr.time.monotonic()
        try:
            await adb.run("hang", timeout=0.1)
            ended = False
        except asyncio.TimeoutError:
            ended = True
        check("one that hangs is ended in time, and reported", ended and slow == ["hang"] and fr.time.monotonic() - start < 2, slow)


async def program_tests():
    """scrcpy's program on the TV: started, connected and stopped, against a stand-in for it."""
    with tempfile.TemporaryDirectory() as folder:
        path = os.path.join(folder, "adb")
        with open(path, "w") as f:
            f.write("#!/bin/sh\necho '[server] INFO: hello'\nexec sleep 20\n")
        os.chmod(path, 0o755)
        d = make_device("a.b")
        d.adb = fr.Adb(path, "tv:1")
        ran, servers, joined, early = [], [], [], [1]

        async def on_connect(r, w):
            joined.append(w)
            if early:           # the first try comes too soon: hung up on, as adb does then
                early.pop()
                joined.clear()
                w.close()
            elif len(joined) == 1:
                w.write(b"\0")
                while len(joined) < 2:
                    await asyncio.sleep(0.005)
                w.write(b"Test TV".ljust(64, b"\0"))

        async def run(*a, **k):
            ran.append(a)
            if a[0] == "forward" and a[1] != "--remove":
                servers.append(await asyncio.start_server(on_connect, "127.0.0.1", int(a[1][4:])))
            return 0, ""
        d.adb.run = run
        prog = await d.launch_program(["video=false"])
        await asyncio.wait_for(d.connect_program(prog, 2), 5)
        check("connected with both its sockets, also when the first try is too early", len(prog.sockets) == 2 and prog.name == "Test TV", prog.name)
        check("...through a port of its own", ran[0][:2] == ("forward", f"tcp:{prog.port}") and ran[0][2].endswith(f"{prog.scid:08x}"), ran)
        await d.stop_program(prog)
        await asyncio.wait_for(prog.proc.wait(), 2)
        stop = next((a[1] for a in ran if a[0] == "shell"), "")
        check("stopped on the TV too, only this one, and its port is given back", f"cid={prog.scid:08x}" in stop and
              ("forward", "--remove", f"tcp:{prog.port}") in ran and not d.programs, ran)

        # The TV has just dropped off: every step of tidying up fails
        prog = await d.launch_program(["video=false"])

        async def gone(*a, **k):
            raise asyncio.TimeoutError
        d.adb.run = gone
        await d.cleanup()
        check("tidying up never fails, even with the TV gone", not d.programs and d.ctrl_writer is None)
        for s in servers:
            s.close()


async def settings_tests():
    """Sound, size and route from the page: kept, told to the pages, and the stream follows."""
    d = make_device("a.b")
    again = []
    d.restart_stream = again.append
    d.set_audio("mac")
    d.set_audio("mac")
    d.set_audio("loud")
    check("sound: kept and restarted once; nonsense does nothing", d.audio_mode == "mac" and len(again) == 1
          and open(fr.AUDIO_FILE).read() == "mac" and d.hub.sent == [{"t": "audio", "mode": "mac"}], (again, d.hub.sent))
    d.set_quality("sharp")
    d.set_quality("huge")
    check("size: the same", d.quality == "sharp" and len(again) == 2 and open(fr.QUALITY_FILE).read() == "sharp"
          and d.hub.sent[1:] == [{"t": "quality", "q": "sharp"}], (again, d.hub.sent))
    d.hub.sent.clear()
    d.still_shown = True
    d.set_stills(False)
    check("sharp stills off: the live picture is back at once", d.hub.sent == [{"t": "live"}, {"t": "stills", "on": False}] and not d.still_shown, d.hub.sent)
    again.clear()
    d.route_key, d.reach = "home", {"home": True, "tailscale": True}
    d.set_via("tailscale")
    check("another route: changes over", len(again) == 1 and d.via == "tailscale", again)
    d.route_key = "tailscale"
    d.set_via("tailscale")
    d.set_via("elsewhere")
    d.reach["home"] = False
    d.set_via("home")
    check("...not when it is in use, unknown or out of reach", len(again) == 1, again)
    check("the picture size of a new connection comes from what was kept", fr.load_setting(fr.QUALITY_FILE, fr.QUALITY, "smooth") == "sharp"
          and fr.load_setting(fr.QUALITY_FILE, ("other",), "smooth") == "smooth" and fr.load_setting("/nowhere", ("a",), "b") == "b")


run(away_tests, copy_tests, options_tests, route_tests, keep_trying_tests, adb_tests, program_tests, settings_tests)
