"""The picture's program on the TV: starting, pausing, falling behind, x264 or Android's encoder (no TV needed)."""
import asyncio
import struct
import types

from common import check, fr, make_device, run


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


def short_delay_tests():
    """The frame cap: always at 1080p, at 720p and 540p only with Shorten delay on."""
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


def codec_tests():
    """The picture's kind, for the page's decoder, from the first packet the TV sends."""
    sps = bytes.fromhex("0000000167640028acb4")
    check("read from the packet, wherever it is in it", fr.avc_codec_string(sps) == "avc1.640028"
          and fr.avc_codec_string(bytes.fromhex("0000000168ee3c80") + sps) == "avc1.640028", fr.avc_codec_string(sps))
    check("not there, or cut short: a plain one", fr.avc_codec_string(b"") == fr.avc_codec_string(sps[:6]) == "avc1.42e01f", fr.avc_codec_string(sps[:6]))


run(viewer_tests, short_delay_tests, lag_tests, pause_tests, codec_tests)
