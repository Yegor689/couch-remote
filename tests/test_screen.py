"""What is on the TV's screen and how the server finds out: names, news, X-Ray, black pictures, the screensaver (no TV needed)."""
import asyncio
import re
import types

from common import check, fr, make_device, run


def label_tests():
    d = make_device(fr.LAUNCHER_PKG)
    d.fg_act = "com.amazon.tv.launcher.ui.HomeActivity_vNext"
    check("launcher home is Home", d.fg_label() == "Home", d.fg_label())
    d.fg_act = "com.amazon.tv.launcher.ui.MainSettingsActivity"
    check("launcher settings is Settings", d.fg_label() == "Settings", d.fg_label())
    d.fg_act = ""
    check("no activity known: Home", d.fg_label() == "Home", d.fg_label())
    check("fg message carries the name", d.fg_msg()["label"] == "Home")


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


def hdmi_tests():
    """Which HDMI input is in use, from the TV's own lines."""
    hw = "\n".join(f"    TvInputHardwareInfo {{id={i}, type=9, audio_type=0, audio_addr=null, hdmi_port={n}, "
                   f"cable_connection_status={c}}}" for i, n, c in ((15, 1, 2), (16, 2, 1)))
    out = lambda i: ("  mHardwareInputIdMap: x\n  sessionStateMap: ITvInputSession -> SessionState\n"  # noqa: E731
                     f"      inputId: com.tcl.tvinput/.TvPassThroughService/HW{i}\n      sessionId: e6\n" + hw)
    check("HDMI 1, nothing plugged in", fr.hdmi_now(out(15)) == ("HDMI 1", False), fr.hdmi_now(out(15)))
    check("HDMI 2, plugged in", fr.hdmi_now(out(16)) == ("HDMI 2", True))
    check("the tuner, or no input: not HDMI", fr.hdmi_now(out(2)) is None and fr.hdmi_now("") is None)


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


async def ask_blank_tests():
    """The page asks why its picture is black: the app in front may tell, else the TV is asked."""
    d = make_device("com.mediatek.AirplayAPK")
    asked, jobs = [], []
    d.more = lambda kind, fn, after=False: jobs.append(kind)

    async def shell(cmd, timeout=0):
        asked.append(cmd)
        return 0, "hasProtectedContent=true"
    d.adb.shell = shell
    d.fg_pkg = "a.b"
    await d.read_blank()
    check("protected video: the TV was asked", asked == [fr.BLANK_CMD] and d.hub.sent[-1]["why"] == "protected", d.hub.sent)
    asked.clear()
    d.fg_pkg = fr.HDMI_PKG
    await d.read_blank()
    check("an HDMI input: known without asking, then which one", not asked and d.hub.sent[-1]["why"] == "hdmi" and jobs == ["hdmi"], (asked, d.hub.sent[-1]))

    async def inputs(cmd, timeout=0):
        return 0, ("sessionStateMap: x\n inputId: com.tcl.tvinput/.TvPassThroughService/HW16\n sessionId: e6\n"
                   "TvInputHardwareInfo {id=16, type=9, audio_type=0, audio_addr=null, hdmi_port=2, cable_connection_status=1}")
    d.adb.shell = inputs
    await d.read_hdmi()
    check("...told by its name", d.hub.sent[-1] == {"t": "blank", "why": "hdmi", "app": "HDMI 2", "plugged": True} and d.fg_label() == "HDMI 2", d.hub.sent[-2:])
    n = len(d.hub.sent)
    await d.read_hdmi()
    check("...once", len(d.hub.sent) == n)


async def still_tests():
    """A sharp still replaces the picture when nothing moves, and never one that is out of date."""
    d = make_device("a.b")
    sent, asked = [], []
    d.hub.video_wanted = asyncio.Event()
    d.hub.video_wanted.set()
    d.hub.broadcast_still = sent.append
    d.ctrl_writer, d.stills, moved = object(), True, [False]

    async def ask(cmd, expect, background=False):
        asked.append(cmd)
        if moved[0]:
            d.on_big_change()
        return {"img": "SlBH"}
    d.reader = types.SimpleNamespace(available=True, ask=ask)
    naps, real = [0], asyncio.sleep

    async def turns(n):
        """n rounds of the loop, without its pauses."""
        naps[0] = n
        while naps[0] > 0:
            await real(0)

    async def nap(t, *a):
        naps[0] -= 1
        while naps[0] <= 0:
            await real(0)
        await real(0)
    asyncio.sleep = nap
    try:
        long_ago = fr.time.monotonic() - 60
        d.last_big = fr.time.monotonic()
        task = asyncio.ensure_future(d.still_loop())
        await turns(3)
        check("something has just moved: no still", not asked)
        d.last_big = long_ago
        await turns(5)
        check("nothing moves: one still, and no more while it stays so", sent == [b"JPG"] and len(asked) == 1 and d.still_shown, (sent, asked))
        d.hub.sent.clear()
        d.on_big_change()
        check("it moves again: the live picture is back at once", d.hub.sent == [{"t": "live"}] and not d.still_shown, d.hub.sent)
        moved[0], d.last_big = True, long_ago + 1
        await turns(3)
        check("it moved while the still was taken: not shown", len(asked) == 2 and len(sent) == 1 and not d.still_shown, (len(asked), len(sent)))
        moved[0] = False
        for what, attr, value in (("1080p, sharp already", "w", 1920), ("stills switched off", "stills", False), ("not connected", "ctrl_writer", None)):
            was, n = getattr(d, attr), len(asked)
            setattr(d, attr, value)
            d.last_big, d.still_for = long_ago + 2, None
            await turns(3)
            check(f"{what}: none", len(asked) == n, asked)
            setattr(d, attr, was)
        d.hub.video_wanted.clear()
        n, d.still_for = len(asked), None
        await turns(3)
        check("no page in view: none", len(asked) == n)
        task.cancel()
    finally:
        asyncio.sleep = real


run(label_tests, name_tests, news_tests, xray_tests, blank_tests, hdmi_tests, saver_tests, ask_blank_tests, still_tests)
