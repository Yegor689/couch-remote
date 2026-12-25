"""The server's front door: who gets in, and what broken or hostile requests do (no TV needed).

Runs the real Web.handle on a free port of this Mac, for this Mac only.
"""
import asyncio
import base64
import hashlib
import json
import os
import re
import struct

from common import SERVER_SRC, bare_device, check, fr, run

TOKEN = "right-token"
KEY = "dGhlIHNhbXBsZSBub25jZQ=="


class Door:
    """The server with a pretend TV behind it."""
    async def __aenter__(self):
        self.hub = fr.Hub()
        self.dev = d = bare_device("a.b")
        d.hub, self.hub.device = self.hub, d
        self.hub.setup = fr.Setup(self.hub)
        d.pressed = []
        d.key = lambda code, repeat=0: d.pressed.append(code)
        self.server = await asyncio.start_server(lambda r, w: self.web.handle(r, w), "127.0.0.1", 0)
        self.port = self.server.sockets[0].getsockname()[1]
        self.web = fr.Web(self.hub, self.port, TOKEN)
        return self

    async def __aexit__(self, *a):
        self.server.close()

    async def send(self, raw):
        r, w = await asyncio.open_connection("127.0.0.1", self.port)
        w.write(raw)
        return r, w

    async def ask(self, path, method="GET", token=TOKEN, host=None, headers="", body=b""):
        """(status, headers and body) of one request; status 0 if it was hung up on."""
        target = path + (f"?t={token}" if token is not None else "")
        r, w = await self.send(f"{method} {target} HTTP/1.1\r\nHost: {host or f'127.0.0.1:{self.port}'}\r\n{headers}\r\n".encode("latin-1") + body)
        out = await asyncio.wait_for(r.read(), 5)
        w.close()
        return int(out.split()[1]) if out else 0, out.decode("latin-1")

    async def ws(self, origin=True, token=TOKEN, host=None):
        """Open the page's connection: (status line and headers, reader, writer)."""
        port = self.port
        origin = f"Origin: {f'http://127.0.0.1:{port}' if origin is True else origin}\r\n" if origin else ""
        r, w = await self.send((f"GET /ws?t={token} HTTP/1.1\r\nHost: {host or f'127.0.0.1:{port}'}\r\nUpgrade: websocket\r\n"
                                f"Connection: Upgrade\r\nSec-WebSocket-Key: {KEY}\r\n{origin}\r\n").encode())
        return (await asyncio.wait_for(r.readuntil(b"\r\n\r\n"), 5)).decode(), r, w


def frame(data, op=1, fin=True, mask=b"\x01\x02\x03\x04"):
    """One message as a browser sends it."""
    n = len(data)
    size = bytes([0x80 | n]) if n < 126 else b"\xfe" + struct.pack(">H", n) if n < 65536 else b"\xff" + struct.pack(">Q", n)
    return bytes([(0x80 if fin else 0) | op]) + size + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(data))


async def got(r):
    """The next message from the server: (kind, data)."""
    op, data = await asyncio.wait_for(fr.read_ws_message(r), 5)
    return op, data


def msg(**m):
    return frame(json.dumps(m).encode())


async def until(cond, secs=2):
    for _ in range(int(secs / 0.005)):
        if cond():
            return True
        await asyncio.sleep(0.005)
    return False


async def stranger_tests():
    """Without the token, or from another website, nothing is shown and nothing is done."""
    async with Door() as door:
        ran = []
        door.hub.start_script = lambda *a: ran.append(a)
        door.dev.screenshot = lambda: ran.append("shot")
        code, out = await door.ask("/")
        check("the page, with the token", code == 200 and "<title>" in out, out[:80])
        paths = [("/", "GET"), ("/shot", "GET"), ("/frames", "GET"), ("/run", "POST")]
        named = set(re.findall(r'path == "(/\w*)"', SERVER_SRC))
        check("every address of the server is tried here", named == {p for p, _ in paths} | {"/ws"}, named)
        for path, method in paths:
            for what, kw in (("no token", {"token": None}), ("a wrong token", {"token": "wrong"}), ("an empty token", {"token": ""}),
                             ("part of the token", {"token": TOKEN[:-1]}),
                             ("letters no token has", {"token": "\u00e9\u00e9"}), ("another site's name for this Mac", {"host": f"evil.example:{door.port}"})):
                code, out = await door.ask(path, method, headers="Content-Length: 4\r\n" if method == "POST" else "",
                                           body=b"home" if method == "POST" else b"", **kw)
                check(f"{path} with {what}: refused", code == 403 and TOKEN not in out and "<script>" not in out, out[:80])
        check("...and nothing was run", not ran, ran)
        here = f"http://127.0.0.1:{door.port}"
        for what, kw in (("a wrong token", {"token": "wrong"}), ("another website", {"origin": "https://evil.example"}),
                         ("a page without an address", {"origin": "null"}), ("no origin at all", {"origin": None}),
                         ("the origin with something added", {"origin": here + ".evil.example"}), ("another host name", {"host": "evil.example"})):
            head, r, w = await door.ws(**kw)
            check(f"the live connection from {what}: refused", " 403 " in head.split("\r\n")[0] and not door.hub.clients, head)
            w.close()
        check("an unknown address", (await door.ask("/etc/passwd"))[0] == 404 and (await door.ask("/../.token"))[0] == 404)
    check("the server listens on this Mac only", re.findall(r"start_server\([^,]+, \"([^\"]+)\"", SERVER_SRC) == ["127.0.0.1"])


async def broken_request_tests():
    """What isn't a proper request ends that connection, and the next one works."""
    async with Door() as door:
        for what, raw in (("not a request", b"hello\r\n\r\n"), ("bytes", bytes(range(256)) + b"\r\n\r\n"),
                          ("endless headers", b"GET / HTTP/1.1\r\n" + b"a: b\r\n" * 20000)):
            r, w = await door.send(raw)
            try:
                out = await asyncio.wait_for(r.read(), 5)
            except ConnectionError:
                out = b""
            w.close()
            check(f"{what}: hung up on, or refused", out == b"" or b" 403 " in out or b" 404 " in out, out[:80])
        ran = []
        door.hub.start_script = lambda *a: ran.append(a)
        for what, size in (("too long a script", "65537"), ("a length that isn't a number", "x"), ("a negative length", "-1")):
            code, _ = await door.ask("/run", "POST", headers=f"Content-Length: {size}\r\n")
            check(f"{what}: refused", code == 400 and not ran, code)
        check("the next request works", (await door.ask("/"))[0] == 200)


async def script_door_tests():
    """The ftv command: its lines come back as they happen, and Ctrl-C stops the script."""
    async with Door() as door:
        state = []

        def start(src, out):
            async def job():
                out("> " + src)
                try:
                    if src != "home":
                        await asyncio.sleep(30)
                except asyncio.CancelledError:
                    state.append("stopped")
                    raise
                out("done")
            return asyncio.ensure_future(job())
        door.hub.start_script = start
        code, out = await door.ask("/run", "POST", headers="Content-Length: 4\r\n", body=b"home")
        check("a script's lines come back", code == 200 and out.endswith("\r\n\r\n> home\ndone\n"), out[-80:])
        r, w = await door.send(f"POST /run?t={TOKEN} HTTP/1.1\r\nHost: 127.0.0.1:{door.port}\r\nContent-Length: 7\r\n\r\nwait 30".encode())
        await asyncio.wait_for(r.readuntil(b"> wait 30\n"), 5)
        w.close()
        check("hanging up stops the script", await until(lambda: state == ["stopped"]), state)


async def shot_tests():
    async with Door() as door:
        async def png():
            return b"\x89PNG"
        door.dev.screenshot = png
        code, out = await door.ask("/shot")
        check("a screenshot, with a name for the file", code == 200 and out.endswith("\x89PNG") and 'filename="Fire TV ' in out, out[:200])

        async def none():
            raise RuntimeError("asleep")
        door.dev.screenshot = none
        check("no picture from the TV: said, not a broken file", (await door.ask("/shot"))[0] == 503)


async def connection_tests():
    """The page's live connection, with everything a browser may send."""
    async with Door() as door:
        hub, dev = door.hub, door.dev
        head, r, w = await door.ws()
        want = base64.b64encode(hashlib.sha1((KEY + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode()).digest()).decode()
        check("opened the way browsers expect", " 101 " in head and f"Sec-WebSocket-Accept: {want}" in head, head)
        told = []
        while not told or told[-1]["t"] != "status":
            told.append(json.loads((await got(r))[1]))
        kinds = [m["t"] for m in told]
        check("a new page is told everything it shows", kinds[0] == "hello" and
              {"apps", "quality", "stills", "shortdelay", "audio", "routes", "fg", "sleep", "saver", "away", "script", "setup"} <= set(kinds), kinds)
        check("not connected yet: it says so", told[-1]["s"] == "connecting", told[-1])
        check("it counts as a page", len(hub.clients) == 1 and hub.watching())

        w.write(msg(t="key", c=20))
        check("a key arrives", await until(lambda: dev.pressed == [20]), dev.pressed)
        w.write(frame(b'{"t":"key",', fin=False) + frame(b'"c":', op=0, fin=False) + frame(b"21}", op=0))
        check("a message in three parts", await until(lambda: dev.pressed == [20, 21]), dev.pressed)
        for size in (125, 126, 65535, 65536, 200000):
            dev.pressed.clear()
            m = json.dumps({"t": "key", "c": 22, "pad": ""}).encode()
            w.write(frame(m[:-2] + b"x" * (size - len(m)) + m[-2:]))
            check(f"a message of {size} bytes", await until(lambda: dev.pressed == [22]), dev.pressed)
        w.write(frame(b"are you there", op=9))
        check("a ping is answered with its own words", await got(r) == (0xA, b"are you there"))

        dev.pressed.clear()
        bad = [b"{", b"", b"null", b"[]", b'"key"', b"7", b"{}", b"\xff\xfe", b'{"t":["key"]}', b'{"t":"key"}', b'{"t":"key","c":"x"}',
               b'{"t":"key","c":-1}', b'{"t":"key","c":99999}', b'{"t":"touch","a":9}', b'{"t":"system","a":["x"]}', b'{"t":"uninstall","p":"a; reboot"}',
               b'{"t":"nonsense"}']
        dev.more = lambda kind, fn, after=False: dev.pressed.append(kind)
        for b in bad:
            w.write(frame(b))
        w.write(msg(t="key", c=19))
        check("broken messages do nothing, and the next good one works", await until(lambda: 19 in dev.pressed) and dev.pressed == [19], dev.pressed)
        w.write(frame(b"\x00\x01", op=2) + msg(t="visible", on=False))
        check("a hidden page: connected, but no picture", await until(lambda: hub.watching() and not hub.video_wanted.is_set()))
        w.write(msg(t="visible", on=True))
        check("in view again", await until(hub.video_wanted.is_set))

        _, r2, w2 = await door.ws()
        check("a second page", await until(lambda: len(hub.clients) == 2))
        w2.write(b"\x81\xff" + struct.pack(">Q", 1 << 40) + b"\x01\x02\x03\x04")
        check("a message said to be huge ends that connection only", await until(lambda: len(hub.clients) == 1) and hub.watching())
        w2.close()
        _, r3, w3 = await door.ws()
        await until(lambda: len(hub.clients) == 2)
        w3.write(b"\x81\x85\x01")   # cut off in the middle
        w3.close()
        check("a connection that breaks off is forgotten", await until(lambda: len(hub.clients) == 1), hub.clients)
        w.write(frame(b"", op=8))
        check("the last page closing: nobody is watching", await until(lambda: not hub.clients and not hub.watching()))
        w.close()


async def sent_size_tests():
    """What the server sends is readable at every size, and a page that can't keep up skips ahead."""
    class Out:
        def __init__(self):
            self.data, self.waiting, self.transport = b"", 0, self

        def write(self, b):
            self.data += b

        def get_write_buffer_size(self):
            return self.waiting
    d = bare_device("a.b")
    asked = []
    d.reset_video = asked.append
    d.hub.device = d
    for n in (0, 125, 126, 65535, 65536, 300000):
        out = Out()
        fr.WsClient(out, d.hub).send(2, b"x" * n)
        r = asyncio.StreamReader()
        r.feed_data(out.data)
        r.feed_eof()
        check(f"sending {n} bytes", await fr.read_ws_message(r) == (2, b"x" * n))
    out = Out()
    c = fr.WsClient(out, d.hub)
    c.send_frame(False, b"d0")
    check("a new page's first frame is a key frame", out.data == b"")
    c.send_frame(True, b"K1")
    c.send_frame(False, b"d1")
    check("...and then every frame", out.data == b"\x82\x02K1\x82\x02d1", out.data)
    out.waiting = c.MAX_BUFFER + 1
    c.send_frame(False, b"d2")
    c.send_frame(True, b"K2")
    out.waiting = 0
    c.send_frame(False, b"d3")
    check("a page that fell behind: nothing until the next key frame", out.data.endswith(b"d1") and not asked, (out.data, asked))
    c.asked_key_at -= 2
    c.send_frame(False, b"d4")
    c.send_frame(False, b"d5")
    check("...which it asks for, once a second at most", len(asked) == 1, asked)
    c.send_frame(True, b"K3")
    check("...and goes on from there", out.data.endswith(b"d1\x82\x02K3"), out.data)


async def carry_out_tests():
    """Which job each message starts. (Only what the page can send: see test_page.py, contract_tests.)"""
    async with Door() as door:
        d, jobs = door.dev, []
        d.more = lambda kind, fn, after=False: jobs.append(kind)
        d.all_apps = [{"p": "a.b", "l": "A"}]
        for m, want in (({"t": "closeapp"}, "closeapp"), ({"t": "reboot"}, "reboot"), ({"t": "health"}, "health"), ({"t": "info"}, "info"),
                        ({"t": "raw"}, "raw"), ({"t": "inputs"}, "inputs"), ({"t": "input", "id": "x"}, "input"),
                        ({"t": "allapps"}, "allapps"), ({"t": "blank"}, "blank"), ({"t": "xray"}, "xray"),
                        ({"t": "setup", "a": "tstvopen"}, "launch"), ({"t": "launch", "p": "a.b"}, "launch"), ({"t": "system", "a": "settings"}, "system"),
                        ({"t": "uninstall", "p": "a.b"}, "uninstall")):
            jobs.clear()
            door.web.on_message(m)
            check(f"{json.dumps(m)}: {want}, and nothing else", jobs == [want], jobs)
        jobs.clear()
        for m in ({"t": "launch", "p": "a.b; reboot"}, {"t": "launch", "p": "not.installed"}, {"t": "system", "a": "nope"},
                  {"t": "uninstall", "p": "a.b; reboot"}, {"t": "uninstall", "p": "--user"}, {"t": "uninstall", "p": "$(x)"}):
            door.web.on_message(m)
        check("names the TV or the app doesn't know: nothing", not jobs, jobs)
        typed = []
        d.grid_type = typed.append
        d.pressed.clear()
        d.fg_pkg = fr.LAUNCHER_PKG
        door.web.on_message({"t": "key", "c": fr.KC_DEL})
        check("Delete on Fire TV's Search waits its turn behind the letters", typed == ["\b"] and not d.pressed, (typed, d.pressed))
        d.fg_pkg = "a.b"
        door.web.on_message({"t": "key", "c": fr.KC_DEL})
        check("Delete elsewhere is the key", typed == ["\b"] and d.pressed == [fr.KC_DEL], (typed, d.pressed))


async def saved_script_tests():
    """Scripts saved and deleted from the page stay in their folder."""
    async with Door() as door:
        told = []
        door.hub.broadcast_json = told.append
        door.web.on_message({"t": "savescript", "n": "Bedtime", "src": "home"})
        check("saved", told[-1].get("saved") == "Bedtime" and told[-1]["list"] == [{"n": "Bedtime", "s": "home"}], told)
        outside = os.path.join(os.path.dirname(fr.SCRIPTS_DIR), "outside.ftv")
        open(outside, "w").close()
        door.web.on_message({"t": "savescript", "n": "../outside", "src": "x"})
        door.web.on_message({"t": "delscript", "n": "../outside"})
        check("a name that leads out of the folder: refused, both ways", os.path.getsize(outside) == 0 and "err" in told[-2] and "gone" not in told[-1], told[-2:])
        door.web.on_message({"t": "delscript", "n": "Bedtime"})
        check("deleted", told[-1].get("gone") == "Bedtime" and told[-1]["list"] == [], told[-1])


run(stranger_tests, broken_request_tests, script_door_tests, shot_tests, connection_tests, sent_size_tests, carry_out_tests, saved_script_tests)
