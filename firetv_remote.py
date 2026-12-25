#!/usr/bin/env python3
"""
Couch Remote: the server behind the Couch Remote app on this Mac: mirrors and controls
an Android / Fire TV. The app (macapp/) shows its page; the ftv command runs scripts through it.

  - Live video at the TV's full UI resolution (H.264 from our x264
    encoder on the TV, or from the scrcpy 5.1 server if that can't run, decoded in the app's web view with WebCodecs).
  - Clicks: in normal Android apps a click is a touch tap. Fire OS screens ignore
    touch, so there a click moves focus to the clicked item with D-pad presses and
    then presses OK.
  - Scrolling: trackpad scroll becomes native scroll events (touch apps) or D-pad
    steps (Fire OS screens). Click-and-drag is a touch swipe in touch apps.
  - An on-screen remote, keyboard shortcuts, and typing from the Mac keyboard.

Usage:  python3 firetv_remote.py [--via auto|home|tailscale] [--port 8766]
                                 [--quality sharp|balanced|smooth] [--fps 60]

  --via auto (default) and --via home use the home network when the TV is reachable
  there and Tailscale otherwise; --via tailscale prefers Tailscale and falls back to
  the home network. The choice is checked again on every reconnect, and the route
  buttons in the page change the preference. --serial IP:PORT forces one address.

The TV's addresses and adb come from the guided setup (class Setup, .tv.json). Needs
Python 3.9+. Standard library only. It listens on
127.0.0.1 only and every request must carry a random per-run token.
"""

import argparse
import asyncio
import base64
import collections
import difflib
import hashlib
import ipaddress
import json
import os
import re
import secrets
import shutil
import signal
import socket
import struct
import subprocess
import sys
import tempfile
import time
import traceback
import unicodedata
import xml.etree.ElementTree as ET

HERE = os.path.dirname(os.path.abspath(__file__))
SERVER_JAR = os.path.join(HERE, "scrcpy-server-v5.1")
SERVER_VERSION = "5.1"
DEVICE_JAR = "/data/local/tmp/firetv-remote-server.jar"
UI_DUMP = "/sdcard/firetv-remote-ui.xml"
# (removed first: when the dump fails, an old file would be read as the screen of now)
UI_DUMP_CMD = f"rm -f {UI_DUMP}; uiautomator dump --compressed {UI_DUMP} >/dev/null 2>&1; cat {UI_DUMP}"
# Fast screen reader (source in helper/FtvrHelper.java). Optional: without it the
# slower `uiautomator dump` is used.
HELPER_JAR = os.path.join(HERE, "ftvr-helper.jar")
DEVICE_HELPER = "/data/local/tmp/ftvr-helper.jar"
# The picture's own encoder, x264 (source in helper/encoder, started by helper/FtvrVideo.java):
# several times faster on this TV than Android's. Optional: without it, or when it can't start,
# scrcpy sends the picture with Android's encoder.
ENCODER = os.path.join(HERE, "ftvr-x264")        # for 32-bit TVs
ENCODER64 = os.path.join(HERE, "ftvr-x264-64")   # for TVs with 64-bit programs
DEVICE_ENCODER = "/data/local/tmp/ftvr-x264"
FAST_SOON, FAST_ENDS = 10.0, 3   # this many pictures in a row ending this soon: no more x264
WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"

# scrcpy control protocol (see scrcpy doc/develop.md and ControlMessageReader.java)
MSG_KEY, MSG_TEXT, MSG_TOUCH, MSG_SCROLL = 0, 1, 2, 3
MSG_START_APP, MSG_RESET_VIDEO = 16, 17
MSG_STATS = 18   # ours, only for FtvrVideo: say how the frames and the TV are doing
KEY_DOWN, KEY_UP = 0, 1
TOUCH_DOWN, TOUCH_UP, TOUCH_MOVE = 0, 1, 2
POINTER_FINGER = -2  # "generic finger": injected as a touchscreen event
WHEEL_FINGER = 2     # the finger a two-finger scroll moves: its own id, so a mouse drag can't mix with it

KC_UP, KC_DOWN, KC_LEFT, KC_RIGHT, KC_CENTER = 19, 20, 21, 22, 23
KC_DEL = 67
KC_WAKEUP = 224
KC_LIVE_TV = 170
KC_HDMI_1 = 243       # ...246 for HDMI 4
WAKE_WAIT = 4.0     # how long opening something waits for a sleeping TV to wake
WAKE_SETTLE = 1.0   # then a pause: Fire OS brings up Home as it wakes, which would cover the app
# Fire TV's home screen has no text box: its Search page has an on-screen letter grid
# instead, so typing there presses the grid's keys (see Device.grid_typer).
LAUNCHER_PKG = "com.amazon.tv.launcher"
TAILSCALE_PKG = "com.tailscale.ipn"
# Never uninstalled from the remote, with the reason the Apps tab shows.
KEEP_APPS = {
    TAILSCALE_PKG: "it lets this remote reach the TV away from home",
    "com.aurora.store": "it installs and updates your Google Play apps",
    "com.amazon.venezia": "it is the TV's official app store",
}
UNREADABLE = "Couldn't read the TV's screen just now, please try again"
GRID_NAMES = {" ": "space", "\b": "backspace"}
GRID_ROWS = ("abcdef", "ghijkl", "mnopqr", "stuvwx", "yz1234", "567890")
GRID_BOTTOM = ("space", "backspace", "clear")   # three wide keys under the six columns
GRID_POS = {ch: (r, c) for r, row in enumerate(GRID_ROWS) for c, ch in enumerate(row)}
GRID_POS.update({name: (len(GRID_ROWS), i) for i, name in enumerate(GRID_BOTTOM)})
# The wide keys sit over two or three columns each, and which one Up/Down picks between
# them depends on timing (measured on the TV). So routes only cross between the last
# row and the wide keys where the answer can't vary:
GRID_ENTER_FROM = (0, 2, 5)   # wide key -> the column it is entered from (fully under it)
GRID_UP_LEFTS = (1, 4, 5)     # after Up from a wide key, this many Lefts surely end in column 1
GRID_LIT, GRID_DARK = 180, 100   # brightness of the highlighted key / ceiling for the others
GRID_BG = 40        # the Search page's background, sampled at every letter key, is darker than this...
GRID_BG_SPREAD = 8  # ...and the same everywhere (within this): the letters are up, none highlighted
GRID_TRUST_S = 10   # after this long without typing, find the highlight again (the real remote may have moved it)
DIR_KEYS = {"up": KC_UP, "down": KC_DOWN, "left": KC_LEFT, "right": KC_RIGHT}

# The frame caps below are only for Android's encoder (Device.fast is False). x264 needs none: it
# skips pictures it has no time for, so none wait in a queue.
# The TV has no hardware video encoder that apps may use, so the stream is
# compressed in software on its CPU and the frame rate depends on picture size.
# Measured on this TV while moving the highlight: 1080p ~10 fps, 720p ~21, 540p ~33.
# The frame cap keeps the picture current (at 720p and 540p only with "Shorten delay" on,
# because there it costs some smoothness; at 1080p always, as it costs none). The TV captures frames faster than its encoder
# can compress them, and the extra frames wait in a queue on the TV: uncapped, the picture
# ran up to 1.8 s (1080p), 0.75 s (720p) and 0.5 s (540p) behind the TV on a busy Home
# screen. The caps leave less to queue. They are lower than the rates that arrive (scrcpy's
# max-fps is only a hint to the encoder's input): measured on Home while pressing keys:
#   1080p cap 5:  8-9 fps, as uncapped (9.7), delay ~0.1 s, worst 0.3 s
#   720p cap 15:  12.7 fps (uncapped 15.3), 90% of frames within 0.2 s (uncapped 0.6 s)
#   540p cap 25:  13.4 fps (uncapped 16.4), 90% of frames within 0.11 s (uncapped 0.45 s)
QUALITY = {  # name: (longest side in px, Mbit/s, frame cap)
    "sharp": (1920, 8, 5),
    "balanced": (1280, 4, 15),
    "smooth": (960, 3, 25),
}
QUALITY_FILE = os.path.join(HERE, ".quality")
# Sound on the Mac. Sent as raw 16-bit PCM (48 kHz stereo, ~1.5 Mbit/s): no audio encoder
# on the TV's busy CPU, and the page plays it directly.
#   both: Android 13+ playback capture with duplication, so the TV keeps playing too
#   mac:  playback capture without duplication, so the TV goes silent while the app streams.
#         Not the whole output (remote submix): the TV applies its own volume for that route
#         (stuck at 20/100 here, so ~26 dB too quiet) and the shell cannot change it.
#         Apps that refuse capture keep playing on the TV in both modes.
AUDIO_MODES = ("off", "both", "mac")
# Only stay connected to the TV while a remote page is open: the TV's CPU encodes the
# video in software, so streaming to nobody would load it all day.
IDLE_DISCONNECT = 30  # seconds after the last page closes
AUDIO_FILE = os.path.join(HERE, ".audio")
# "Sharp when still": stream small for smooth motion, and once the picture has been
# still for STILL_DELAY seconds send a full-resolution JPEG of the screen instead.
# The frame caps (QUALITY) keep frames from queueing on the TV in ordinary use, but a busy TV
# (a live TV preview playing on Home, little free memory) compresses slower still, and frames
# queue again. LagGuard watches each frame's capture time (pts) against its arrival: once the
# picture is LAG_LIMIT behind its best, the TV's encoder is restarted (reset_video), which drops
# the queue. At most once every LAG_RESET_GAP: a restart leaves a gap of ~0.6 s in the picture.
# Without a cap (Shorten delay off) smoothness was chosen over delay, so it may fall further behind.
# A busy encoder restarts only once no new frames are waiting, which can take until the movement
# stops. So the old encoder's frames are always shown meanwhile: skipping them froze the picture.
LAG_LIMIT = 0.4
LAG_LIMIT_UNCAPPED = 1.0
LAG_RESET_GAP = 3.0
LAG_GAP_MAX = 24.0   # ...the most it grows to while the encoder doesn't act on the restarts
SLOW = 2.0           # seconds: a command to the TV that takes longer is noted in the journal
PIC_EVERY = 30.0     # seconds: how often the journal sums up the picture while it moves
NO_PICTURE = 3.0     # seconds without a first frame before the journal says so
STALL_GAP = 120.0    # at most this often: see what keeps a stalled TV busy (Device.look_why)
FG_EVERY = 1.0       # seconds: how often to ask which app is in front...
FG_EVERY_TOLD = 3.0  # ...while the helper tells of changes by itself (only in case it misses one)
FG_SETTLE = 0.12     # a screen that is just opening: ask again after this, at most FG_TRIES times
FG_TRIES = 5
KEY_WAIT = 3.0       # a key frame that was asked for is waited for this long before asking again
SAVER_HOLD = 10.0    # seconds after an input before the screensaver's picture is paused
PAUSE_AFTER = 3.0    # seconds out of view before the picture's program on the TV is stopped
SCREEN_W, SCREEN_H = 1920, 1080   # what the TV's apps are laid out in, and touches are sent in
STILL_DELAY = 0.45     # seconds without big changes before a still is sent
STILL_REFRESH = 1.5    # while only small things change, refresh the still this often
# Frame sizes at 540p (scaled by picture area): unchanged repeats are ~50-150 B,
# small animations ~1-2.5 KB, scrolling / page changes are well above 6 KB.
SMALL_BYTES_540, BIG_BYTES_540 = 600, 6000
STILL_MAX_W, STILL_QUALITY = 1920, 85
STILLS_FILE = os.path.join(HERE, ".stills")
SHORT_DELAY_FILE = os.path.join(HERE, ".shortdelay")
TEXT_CHUNK = 100       # characters in one scrcpy text message (its limit is 300 bytes)
TEXT_LIMIT = 5000      # characters in one paste
GRID_LIMIT = 300       # ...on Fire TV's Search page, where each is several key presses
# Changes on every server start: an open page that sees a new value reloads itself,
# so it always runs the page code of the server it talks to.
SERVER_RUN = secrets.token_hex(4)

# Which of the page's remotes (REMOTES there) a TV came with. Which device has which remote, and the
# keys of MODEL_KEYS, come from HA-Firemote (GPL-3.0, https://github.com/PRProd/HA-Firemote).
REMOTE_CMD = ("echo @@remote; getprop ro.product.model; getprop ro.build.fingerprint; "
              "dumpsys tv_input | grep -c 'type=9'")   # (type 9: an HDMI input, so it is a TV)
MODEL_REMOTES = {
    "AFTB": "basic", "AFTS": "basic", "AFTN": "basic", "AFTM": "basic", "AFTA": "basic",   # Fire TV 1-3, first Stick and Cube
    "AFTT": "simple", "AFTMM": "simple", "AFTSS": "simple", "AFTSSS": "simple",   # Stick 2, 4K, Lite / HD, 3
    "AFTKA": "apps", "AFTKM": "apps", "AFTR": "apps",       # Stick 4K Max, 4K (2023), Cube 2
    "AFTKRT": "pro", "AFTGAZL": "pro",                      # Stick 4K Max (2023), Cube 3
}
KC_RECENTS = 187
# These devices give their Live TV and Recent apps buttons key codes of their own.
MODEL_KEYS = {"AFTKM": {KC_LIVE_TV: 300, KC_RECENTS: 307}, "AFTKRT": {KC_LIVE_TV: 300, KC_RECENTS: 307},
              "AFTGAZL": {KC_LIVE_TV: 297, KC_RECENTS: 304}}


def remote_of(out):
    """REMOTE_CMD's answer -> (the remote the TV came with, its model)."""
    lines = [x.strip() for x in out.splitlines()] + [""] * 3
    model, brand, hdmi = lines[0], lines[1].partition("/")[0].upper(), lines[2]
    if hdmi.isdigit() and int(hdmi) and model not in MODEL_REMOTES:
        return ("full" if brand == "TCL" else "pro"), model
    return MODEL_REMOTES.get(model, "simple"), model


# The "More" panel's app list leaves out these (Fire OS internals, or the Home button's job).
HIDDEN_APPS = {
    "com.amazon.tv.launcher", "com.amazon.ftv.profilepicker", "com.amazon.screensaver",
    "com.amazon.ssm", "com.amazon.tv.quicksettings.ui",
}
APP_ICON_PX = 96   # icons are shown at 44 px: sharp on Retina screens
# The app list with icons takes the TV ~3.6 s to draw, so it is kept in .apps.json and drawn again
# only when the installed packages, their versions, or which are turned off change (this check,
# ~0.4 s, runs each time the Apps tab opens). Its first part lists the user's own apps.
APPS_CHECK_CMD = "pm list packages -3; echo @@all; pm list packages --show-versioncode; echo @@off; pm list packages -d"
APPS_CACHE_FILE = os.path.join(HERE, ".apps.json")
# The "More" panel's System buttons (Search is the "search" message): name -> how to open it.
# Fire TV's Settings is a screen of the Home app, so it is started by its activity; the TV's
# Settings key opens Quick settings. (Profiles can't be here: Fire OS lets only itself open the picker.)
SYSTEM_SCREENS = {
    "settings": ("Settings", "activity", "com.amazon.tv.launcher/.ui.MainSettingsActivity"),
    "quick": ("Quick settings", "key", 176),
    "ambient": ("Ambient", "app", "com.amazon.screensaver"),
    # Amazon's Developer Tools Menu ("System Status Monitor" in the app list): System X-Ray, Safezone,
    # Network Proxy, Network Advisor. Started by its activity like Settings.
    "devtools": ("Developer tools", "activity", "com.amazon.ssm/.ControlPanel"),
}
# Names for the screens the bar shows that are not in the app list (or have an odd name there).
SAVER_PKG, SAVER_ACT = "com.amazon.screensaver", ".MainActivity"   # (its settings are another activity)
HDMI_PKG = "com.amazon.tv.inputpreference.service"   # in front while the TV shows an HDMI input
SYSTEM_LABELS = {
    LAUNCHER_PKG: "Home", "com.amazon.tv.settings.v2": "Settings", "com.android.tv.settings": "Settings",
    "com.amazon.tv.livetv": "Live TV", "com.amazon.vizzini": "Alexa",
    "com.amazon.ftv.profilepicker": "Profiles", "com.amazon.screensaver": "Screensaver",
    "com.amazon.tv.quicksettings.ui": "Quick settings", HDMI_PKG: "HDMI input",
    "com.amazon.ssm": "Developer tools", "com.amazon.ssmsys": "Network Advisor",
}
PKG_RE = re.compile(r"^[A-Za-z]\w*(\.\w+)+$")

# Foreground packages whose screens are D-pad only (they ignore touch).
DPAD_PREFIXES = (
    "com.amazon.", "com.tcl.", "com.android.tv.", "com.netflix.",
    "com.disney.", "com.google.android.youtube.tv", "com.android.systemui",
)


class Journal:
    """What happened, one JSON line each, for finding out afterwards why something went wrong
    (read it with dev/log). Private: only this user can read it, and typed text, script text and
    the Wi-Fi's name never go in. Off until main() opens it, so tests write nothing."""

    def __init__(self):
        self.path, self.file, self.size = None, None, 0
        self.wheel_at = -1e9   # the last wheel turn noted (they come many a second)

    def open(self, path):
        self.path = path
        try:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
            self.file = os.fdopen(fd, "a", buffering=1, encoding="utf-8")
            self.size = os.fstat(fd).st_size
        except OSError as e:
            self.file = None
            print("no journal:", repr(e), flush=True)

    def note(self, kind, **what):
        if self.file is None:
            return
        line = json.dumps({"at": round(time.time(), 3), "e": kind,
                           **{k: v for k, v in what.items() if v is not None}}, default=str) + "\n"
        try:
            self.file.write(line)
            self.size += len(line)
            if self.size > JOURNAL_MAX:   # keep one old file
                self.file.close()
                os.replace(self.path, self.path + ".1")
                self.open(self.path)
        except (OSError, ValueError):
            self.file = None   # (a full disk must not stop the remote)


JOURNAL_FILE = os.path.expanduser("~/Library/Logs/couch-remote-events.jsonl")
JOURNAL_MAX = 4_000_000
journal = Journal()
note = journal.note


TEXT_LOG = os.path.expanduser("~/Library/Logs/couch-remote.log")
TEXT_LOG_MAX = 1_000_000


def trim_log(path=TEXT_LOG, out=1, most=TEXT_LOG_MAX):
    """Keep the newest half once the log people read (this program's output) is too long."""
    try:
        if os.fstat(out).st_size <= most or not os.path.samestat(os.fstat(out), os.stat(path)):
            return
        with open(path, "rb") as f:
            f.seek(-most // 2, os.SEEK_END)
            tail = f.read().partition(b"\n")[2]
        os.ftruncate(out, 0)
        os.lseek(out, 0, os.SEEK_SET)
        os.write(out, tail)
    except (OSError, ValueError):
        pass


def log(*a, exc=None, quiet=False):
    """A line in the log people read, and in the journal. exc: also where it was raised (journal).
    quiet: routine, only in the journal."""
    text = " ".join(str(x) for x in a)
    if not quiet:
        print(time.strftime("%m-%d %H:%M:%S"), text, flush=True)
        trim_log()
    where = None
    if exc is not None:
        where = [f"{f.name}:{f.lineno}" for f in traceback.extract_tb(exc.__traceback__)[-4:]]
    note("log", m=text[:400], where=where)


# asyncio keeps only weak references to tasks, so every background task is held here
# until it ends, and an exception in one is logged instead of vanishing.
_tasks = set()


def spawn(coro, name=""):
    task = asyncio.ensure_future(coro)
    _tasks.add(task)

    def done(t):
        _tasks.discard(t)
        if not t.cancelled() and t.exception() is not None:
            log(f"background task {name or t} failed:", repr(t.exception()), exc=t.exception())
    task.add_done_callback(done)
    return task


def being_cancelled():
    """Was the running task itself told to stop (not one it waits for)? Python 3.9, which macOS
    comes with, can't tell: there the task goes on, and a stopping server ends it 2 s later."""
    return bool(getattr(asyncio.current_task(), "cancelling", int)())


def supervise(loop_fn, name):
    """Run a never-ending loop as a task and restart it if it ever crashes."""
    async def runner():
        while True:
            try:
                await loop_fn()
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001
                log(f"{name} crashed, restarting:", repr(e), exc=e)
                await asyncio.sleep(2)
    return spawn(runner(), name)


def file_md5(path):
    """As the TV's md5sum prints it (only to see whether a file is the same)."""
    with open(path, "rb") as f:
        return hashlib.md5(f.read(), usedforsecurity=False).hexdigest()


def load_setting(path, allowed, default):
    try:
        with open(path) as f:
            v = f.read().strip()
    except OSError:
        v = ""
    return v if v in allowed else default


def save_setting(path, value):
    try:
        with open(path, "w") as f:
            f.write(value)
    except OSError:
        pass


# --------------------------------------------------------------------------- adb

class Adb:
    def __init__(self, adb, serial):
        self.adb, self.serial = adb, serial
        self.on_timeout = lambda what: None   # (Device: looks at what keeps the TV busy)

    async def run(self, *args, timeout=30, serial=True):
        cmd = [self.adb] + (["-s", self.serial] if serial else []) + list(args)
        p = await asyncio.create_subprocess_exec(
            *cmd, stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
        start, what = time.monotonic(), " ".join(args)[:70]
        try:
            out, _ = await asyncio.wait_for(p.communicate(), timeout)
            took = time.monotonic() - start
            if took > SLOW:
                note("slow", cmd=what, s=round(took, 1), rc=p.returncode)
        except asyncio.TimeoutError:
            note("timeout", cmd=what, s=timeout)
            self.on_timeout(what)
            try:
                p.kill()
            except ProcessLookupError:
                pass   # it ended just now
            try:  # reap it so no zombie or open pipe is left behind
                await asyncio.wait_for(p.wait(), 2)
            except asyncio.TimeoutError:
                pass
            raise
        return p.returncode, out.decode("utf-8", "replace")

    async def shell(self, command, timeout=30):
        return await self.run("shell", command, timeout=timeout)


# ------------------------------------------------------- D-pad focus navigation

def parse_bounds(b):
    m = re.match(r"\[(-?\d+),(-?\d+)\]\[(-?\d+),(-?\d+)\]", b or "")
    return tuple(int(v) for v in m.groups()) if m else None


class Node:
    __slots__ = ("r", "label", "cls", "focused")

    def __init__(self, r, label, cls, focused):
        self.r, self.label, self.cls, self.focused = r, label, cls, focused

    @property
    def cx(self):
        return (self.r[0] + self.r[2]) / 2

    @property
    def cy(self):
        return (self.r[1] + self.r[3]) / 2

    def contains(self, x, y):
        return self.r[0] <= x < self.r[2] and self.r[1] <= y < self.r[3]

    def same_item(self, other):
        return (self.label, self.cls) == (other.label, other.cls) and (
            self.r[2] - self.r[0], self.r[3] - self.r[1]) == (
            other.r[2] - other.r[0], other.r[3] - other.r[1])


def parse_ui(xml_text):
    """Return (package, focusable nodes, display width) from a uiautomator dump."""
    start = xml_text.find("<?xml")
    if start < 0:
        return None, [], 0
    root = ET.fromstring(xml_text[start:xml_text.rfind(">") + 1])
    nodes, pkg, width = [], None, 0
    for n in root.iter("node"):
        r = parse_bounds(n.get("bounds"))
        if not r:
            continue
        pkg = pkg or n.get("package")
        width = max(width, r[2])
        if n.get("focusable") != "true" or r[2] <= r[0] or r[3] <= r[1]:
            continue
        label = n.get("text") or n.get("content-desc") or n.get("resource-id") or ""
        nodes.append(Node(r, label, n.get("class", ""), n.get("focused") == "true"))
    return pkg, nodes, width


def next_focus(src, direction, nodes):
    """Approximation of Android's FocusFinder: nearest candidate in a direction."""
    sl, st, sr, sb = src.r
    best, best_key = None, None
    for c in nodes:
        if c is src:
            continue
        cl, ct, cr, cb = c.r
        if direction == "left":
            ok = (sr > cr or sl >= cr) and sl > cl
            major, minor, beam = max(0, sl - cr), abs(src.cy - c.cy), not (cb <= st or ct >= sb)
        elif direction == "right":
            ok = (sl < cl or sr <= cl) and sr < cr
            major, minor, beam = max(0, cl - sr), abs(src.cy - c.cy), not (cb <= st or ct >= sb)
        elif direction == "up":
            ok = (sb > cb or st >= cb) and st > ct
            major, minor, beam = max(0, st - cb), abs(src.cx - c.cx), not (cr <= sl or cl >= sr)
        else:
            ok = (st < ct or sb <= ct) and sb < cb
            major, minor, beam = max(0, ct - sb), abs(src.cx - c.cx), not (cr <= sl or cl >= sr)
        if not ok:
            continue
        key = (0 if beam else 1, 13 * major * major + minor * minor)
        if best_key is None or key < best_key:
            best, best_key = c, key
    return best


def plan_keys(nodes, start, target, max_depth=40):
    """Breadth-first search over simulated focus moves from start to target."""
    if start is target:
        return []
    prev = {id(start): None}
    queue = [start]
    while queue:
        nxt = []
        for n in queue:
            for d in ("up", "down", "left", "right"):
                m = next_focus(n, d, nodes)
                if m is None or id(m) in prev:
                    continue
                prev[id(m)] = (n, d)
                if m is target:
                    path, cur = [], m
                    while prev[id(cur)] is not None:
                        cur, step = prev[id(cur)]
                        path.append(step)
                    return list(reversed(path))
                nxt.append(m)
        queue = nxt
        if len(prev) > 4000 or max_depth <= 0:
            break
        max_depth -= 1
    return None


def focused_of(nodes):
    return next((n for n in nodes if n.focused), None)


def grid_lit(names, vals):
    """The one highlighted grid key, from grid_sample: exactly one key white and all the
    others dark (which also shows the Search page is really on screen); else None."""
    if not vals or len(vals) != len(names):
        return None
    bright = [k for k, v in zip(names, vals) if v > GRID_LIT]
    if len(bright) != 1 or any(GRID_DARK <= v <= GRID_LIT for v in vals):
        return None
    return bright[0]


def grid_dark(names, vals):
    """The letters are on screen and none is highlighted: every letter and digit key shows the
    same dark background (Home's pictures in that spot aren't that even)."""
    if not vals or len(vals) != len(names):
        return False
    letters = [v for k, v in zip(names, vals) if len(k) == 1]
    return len(letters) == 36 and max(letters) < GRID_BG and max(letters) - min(letters) <= GRID_BG_SPREAD


def grid_route(src, dst):
    """Arrow keys that move the search grid's highlight from key src to key dst.

    Left on the first column does nothing, so extra Lefts are a safe way to land on it."""
    (r, c), (tr, tc) = GRID_POS[src], GRID_POS[dst]
    last, bottom = len(GRID_ROWS) - 1, len(GRID_ROWS)
    keys = []
    if r == bottom and tr != bottom:
        keys += [KC_UP] + [KC_LEFT] * GRID_UP_LEFTS[c]
        r, c = last, 0
    elif tr == bottom and r != bottom:
        col = GRID_ENTER_FROM[tc]
        if tc == 1 and c >= 3:
            col = 3   # backspace is also entered safely from the fourth column
        keys += [KC_RIGHT if col > c else KC_LEFT] * abs(col - c)
        keys += [KC_DOWN] * (bottom - r)
        r, c = bottom, tc
    keys += [KC_RIGHT if tc > c else KC_LEFT] * abs(tc - c)
    keys += [KC_DOWN if tr > r else KC_UP] * abs(tr - r)
    return keys


def same_spot(a, b, tol=40):
    return (a is not None and b is not None and a.same_item(b)
            and abs(a.cx - b.cx) < tol and abs(a.cy - b.cy) < tol)


class ScreenUnreadable(RuntimeError):
    """Android shows no window that can be read just now (an app is starting, the TV sleeps)."""


def unreadable(e):
    """Did the helper say so? Then `uiautomator dump`, which reads the same way, can't help."""
    return isinstance(e, ScreenUnreadable) or "no active window" in str(e)


class ScreenReader:
    """Keeps FtvrHelper running on the TV and asks it for the on-screen items."""

    def __init__(self, adb):
        self.adb = adb
        self.proc = None
        self.lock = asyncio.Lock()
        self.urgent = 0   # urgent requests (clicks, reads) waiting for the helper
        self.reply = None                  # (process, expected key, future): the request under way
        self.on_change = lambda: None      # the helper says another screen came up (Device)
        self.available = os.path.exists(HELPER_JAR)

    async def start(self):
        await self.stop()
        # Only one UiAutomation connection is allowed; end a leftover helper of ours.
        await self.adb.shell("pkill -f 'app_process / [F]tvrHelper'", timeout=5)
        cmd = (f"CLASSPATH={DEVICE_HELPER}:/system/framework/uiautomator.jar "
               "app_process / FtvrHelper")
        self.proc = await asyncio.create_subprocess_exec(
            self.adb.adb, "-s", self.adb.serial, "shell", cmd,
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT, limit=8 * 1024 * 1024)
        line = (await asyncio.wait_for(self.proc.stdout.readline(), 15)).decode().strip()
        if line != "READY":
            await self.stop()
            raise RuntimeError(f"screen reader did not start: {line[:200]}")
        spawn(self.listen(self.proc), "screen reader")
        log("fast screen reader ready")

    @property
    def running(self):
        return self.proc is not None and self.proc.returncode is None

    async def listen(self, proc):
        """Everything the helper says: answers go to the request that waits, {"ev"} is its own news."""
        err = RuntimeError("screen reader exited")
        try:
            while line := await proc.stdout.readline():
                waiting = self.reply if self.reply and self.reply[0] is proc and not self.reply[2].done() else None
                if not line.startswith(b"{"):   # not an answer: some TVs' graphics drivers print here too
                    note("helper", m=line.decode("utf-8", "replace").strip()[:200])
                    continue
                try:
                    d = json.loads(line)
                except ValueError as e:
                    if waiting:
                        waiting[2].set_exception(e)
                    continue
                if "ev" in d:
                    self.on_change()
                elif waiting and (waiting[1] in d or "err" in d):   # else a leftover reply
                    waiting[2].set_result(d)
        except (ValueError, OSError) as e:   # (a line too long)
            err = e
        if self.reply and self.reply[0] is proc and not self.reply[2].done():
            self.reply[2].set_exception(err)

    async def stop(self):
        p, self.proc = self.proc, None
        if p and p.returncode is None:
            try:
                p.stdin.write(b"quit\n")
                await asyncio.wait_for(p.wait(), 2)
            except Exception:  # noqa: BLE001
                p.kill()

    async def ask(self, command, expect, background=False):
        """One request to the helper. There is only one helper (Android allows a single
        UiAutomation connection), so background requests (stills, foreground polling)
        wait while a click or screen read is queued and never get in front of one."""
        if background:
            while self.urgent:
                await asyncio.sleep(0.02)
            return await self._ask(command, expect)
        self.urgent += 1
        try:
            return await self._ask(command, expect)
        finally:
            self.urgent -= 1

    async def _ask(self, command, expect):
        async with self.lock:
            if not self.running:
                await self.start()
            answer = asyncio.get_running_loop().create_future()
            self.reply = (self.proc, expect, answer)
            try:
                self.proc.stdin.write(command.encode() + b"\n")
                await self.proc.stdin.drain()
                start = time.monotonic()
                d = await asyncio.wait_for(answer, 6)
                took = time.monotonic() - start
                if took > SLOW:
                    note("slow", cmd="helper " + command.split()[0], s=round(took, 1))
            except BaseException as e:
                if isinstance(e, asyncio.TimeoutError):
                    note("timeout", cmd="helper " + command.split()[0], s=6)
                    self.adb.on_timeout("helper")
                # Cancelled or broken mid-request: its reply would be read as the
                # answer to the next request, so drop this helper and start fresh.
                p, self.proc = self.proc, None
                if p and p.returncode is None:
                    p.kill()
                raise
            if "err" in d:
                raise RuntimeError(d["err"])
            return d

    async def read(self):
        d = await self.ask("dump", "n")
        nodes = [Node((l, t, r, b), label, cls, bool(f)) for l, t, r, b, f, label, cls in d["n"]]
        return d.get("pkg"), nodes, d.get("w", 0)

    async def click(self, x, y, video_w, press=True):
        """Focus and click the item under (x, y) through accessibility actions.
        Without press, only move the highlight there ("focus")."""
        return await self.ask(f"{'click' if press else 'focus'} {int(x)} {int(y)} {int(video_w)}", "found")


# ------------------------------------------------------------------- the device

class Program:
    """One scrcpy server running on the TV: its forwarded port, process and open sockets."""

    def __init__(self, scid):
        self.scid, self.port, self.proc = scid, None, None
        self.sockets = []    # [(reader, writer)], in scrcpy's order: video, audio, control
        self.name = ""
        self.audio = None    # the task that passes its sound on
        self.last = ""       # the last line it printed...
        self.logs = None     # ...and the task that reads them


class Device:
    """One scrcpy server session (video + control), restarted on failure."""

    fast = False   # the picture comes from x264 (ENCODER), not Android's encoder
    stats = None   # the answer awaited from FtvrVideo (tv_stats)
    pic = None     # the picture since the journal last summed it up (PicSum)
    fast_ends = 0  # times in a row that x264's picture ended by itself within FAST_SOON seconds

    def __init__(self, adb, args, hub):
        self.adb, self.args, self.hub = adb, args, hub
        self.via = "fixed" if args.serial else args.via
        self.addrs = {"home": args.home, "tailscale": args.tailscale}   # ("" = not set up)
        self.addr_set = asyncio.Event()   # an address was set (run_forever waits while there is none)
        self.reach = {"home": None, "tailscale": None}   # last probe result per route
        self.route = ""        # label of the route in use
        self.route_key = ""    # "home" / "tailscale" / "fixed"
        self.w, self.h = 1920, 1080
        self.codec_string = None
        self.config = b""
        self.ctrl_writer = None
        self.programs = []       # our programs running on the TV (see Program)
        self.fg_pkg = ""
        self.user_pkgs = set()   # apps the user installed: the ones the Apps tab may uninstall
        self.fg_act = ""   # activity class in front: tells Fire TV's Settings from its Home (same package)
        self.looked_at = -1e9    # when look_why last looked
        adb.on_timeout = self.look_why
        self.key_asked = -1e9    # when a key frame was asked for that hasn't come yet
        self.away = ""           # why the TV can't be reached ("setup", "gone", "unready"), shown over the picture
        self.saver_on = False    # the screensaver is in front...
        self.saver_shown = False  # ...and its picture is wanted all the same
        self.rest_after = 0.0
        self.hdmi = None         # (name, plugged) of the HDMI input the TV shows
        self.names = {}          # names of apps that are not in the app list
        self.tv_asleep = False  # shown on the page as "The TV is sleeping"
        self.all_apps = None    # "More" panel: [{"p": package, "l": name, "i": base64 png}]
        self.inputs = []        # "More" panel: HDMI inputs, from dumpsys tv_input
        self.info = None        # "More" panel: the Info tab's last answer
        self.info_fixed = load_info_cache()   # {serial, at, out}: the details that don't change
        self.turn = None        # an Enter or a paste being carried out: later inputs wait for it...
        self.waiting = []       # ...here, in order: [(message, function that carries it out)]
        self.blank_said = None  # the last "why is the picture black" in the journal
        self.more_tasks = {}    # one running job per kind ("apps", "health", ...)
        self.more_after = {}    # a job to run when the running one of its kind ends
        self.quality = args.quality or load_setting(QUALITY_FILE, QUALITY, "smooth")
        self.video_ctrl = None   # the picture's own control socket, while it runs (reset_video)
        self.switching = False
        self.switch_msg = ""
        self.idling = False
        self.stills = load_setting(STILLS_FILE, ("on", "off"), "on") == "on"
        self.short_delay = load_setting(SHORT_DELAY_FILE, ("on", "off"), "on") == "on"
        self.audio_mode = load_setting(AUDIO_FILE, AUDIO_MODES, "off")
        self.still_shown = False
        self.last_big = 0.0      # last big change on screen, or input from this page
        self.last_small = 0.0    # last small change (little animations, highlight moves)
        self.last_still_at = 0.0
        self.still_for = None    # the quiet period (by its last_big) we already sent a still for
        self.installed = set()
        self.remote, self.model_keys = "", {}   # the page's remote that fits this TV; its odd keys
        self.nav_task = None
        self.grid_pending = []   # characters waiting to be pressed on the search grid
        self.grid_task = None
        self.grid_at = None      # search grid key our last press left highlighted
        self.grid_at_time = 0.0
        self.grid_keys = None    # the grid's keys (label -> item) from the last full read
        self.grid_keys_w = 0     # ...and the video width their positions are in
        self.reader = ScreenReader(adb)
        self.changed = asyncio.Event()      # the helper told of another screen: look now
        self.reader.on_change = self.changed.set
        self.wheel_acc = [0.0, 0.0]
        self.wheel_finger = None    # [x, y] of the finger a two-finger scroll is dragging (touch apps)
        self.wheel_lift = None      # timer that lifts it when the scroll stops
        self.last_wheel_key = 0.0
        self.wheel_code = 0              # the arrow it pressed
        self.last_wheel_event = 0.0
        self.helpers_started = False
        self.xray_cpu = None     # (all, idle) processor ticks from the last X-Ray reading: load = the difference
        self.behind = (0.0, None)   # (when, seconds): how far behind the last frame was (LagGuard)
        self.xray_rx = None      # (time, bytes received) from the last X-Ray reading: speed = the difference

    # ---- lifecycle

    def say(self, m):
        """Short message shown over the picture."""
        self.hub.broadcast_json({"t": "nav", "m": m})

    def restart_stream(self, msg):
        """End the running stream; run_forever reconnects at once with the new settings."""
        if self.ctrl_writer:
            self.switching, self.switch_msg = True, msg
            self.ctrl_writer.close()

    def stream_options(self):
        """The settings a session starts with; another choice needs a new one."""
        return self.quality, self.quality == "sharp" or self.short_delay, self.audio_mode

    def set_audio(self, mode):
        if mode not in AUDIO_MODES or mode == self.audio_mode:
            return
        self.audio_mode = mode
        save_setting(AUDIO_FILE, mode)
        self.hub.broadcast_json({"t": "audio", "mode": mode})
        self.restart_stream("Switching sound...")  # audio is a server option

    def set_quality(self, q):
        if q not in QUALITY or q == self.quality:
            return
        self.quality = q
        save_setting(QUALITY_FILE, q)
        self.hub.broadcast_json({"t": "quality", "q": q})
        self.restart_stream("Switching quality...")

    def frame_cap(self):
        """max_fps for the stream: the quality's cap (see QUALITY), which at 720p and 540p
        applies only with "Shorten delay" on; at 1080p it costs no smoothness, so always.
        x264 has none (see QUALITY)."""
        cap = QUALITY[self.quality][2]
        if self.fast or self.quality != "sharp" and not self.short_delay:
            cap = self.args.fps
        return min(cap, self.args.fps)

    def set_short_delay(self, on):
        on = bool(on)
        if on == self.short_delay:
            return
        self.short_delay = on
        save_setting(SHORT_DELAY_FILE, "on" if on else "off")
        self.hub.broadcast_json(self.delay_msg())
        if self.quality != "sharp" and not self.fast:   # (1080p is capped either way, x264 never)
            self.restart_stream("Switching...")

    def delay_msg(self):
        """Shorten delay, and whether x264 sends the picture: then the setting has no use."""
        return {"t": "shortdelay", "on": self.short_delay, "fast": self.fast}

    def set_fast(self, on):
        if on != self.fast:
            self.fast = on
            self.hub.broadcast_json(self.delay_msg())

    def fg_label(self):
        """The app in front, by name ("Home", "Settings", "YouTube")."""
        pkg = self.fg_pkg
        if pkg == LAUNCHER_PKG and "Settings" in self.fg_act.rsplit(".", 1)[-1]:
            return "Settings"   # Fire TV's Settings screens live in the launcher's package
        if pkg == HDMI_PKG and self.hdmi:
            return self.hdmi[0]
        return SYSTEM_LABELS.get(pkg) or (self.app_label(pkg) if pkg else "")

    def fg_msg(self):
        """The app in front for the bar; the package id stays for the click-to-show."""
        return {"t": "fg", "pkg": self.fg_pkg, "label": self.fg_label(), "mode": self.mode(),
                "part": self.tv_part(self.fg_pkg)}

    async def run_forever(self):
        if not self.helpers_started:  # once, also if this loop itself is restarted
            self.helpers_started = True
            supervise(self.poll_foreground, "foreground poll")
            supervise(self.still_loop, "sharp stills")
            supervise(self.probe_routes, "route probe")
            supervise(self.idle_watch, "idle watch")
        last = ""
        while True:
            if not self.hub.watching():
                await self.hub.viewer_event.wait()   # nobody watching: stay disconnected
            self.addr_set.clear()
            if not self.routes() or not self.adb.adb:   # a new Mac: the page shows the setup
                self.set_away("setup")
                self.hub.broadcast_json({"t": "status", "s": "", "m": "No TV yet"})
                await self.addr_set.wait()
                continue
            try:
                await self.session()
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001
                if not (self.switching or self.idling):
                    if not (self.away and repr(e) == last):   # (once while the TV is off, not every 7 s)
                        log("session ended:", repr(e))
                    last = repr(e)
            await self.cleanup()
            self.hub.broadcast_json(self.routes_msg())
            if self.idling:
                self.idling = False
                log("no remote page open: disconnected from the TV until one opens")
                continue
            if self.switching:
                self.switching = False
                self.hub.broadcast_json({"t": "status", "s": "reconnecting",
                                         "m": self.switch_msg or "Reconnecting..."})
                continue
            self.hub.broadcast_json({"t": "status", "s": "reconnecting",
                                     "m": "Lost the TV. Reconnecting..."})
            await asyncio.sleep(2)

    async def cleanup(self):
        """Tidy up after a session. Never raises: when the TV has just dropped off the
        network the adb steps time out, and that must not stop the reconnect loop."""
        self.ctrl_writer = None
        self.video_ctrl = None   # the picture's own control socket, while it runs (reset_video)
        await self.tidy("screen reader", self.reader.stop)
        for prog in list(self.programs):
            await self.stop_program(prog)

    async def tidy(self, what, step):
        try:
            await step()
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001
            log(f"cleanup ({what}) skipped:", repr(e))

    async def launch_program(self, opts, fast=False):
        """Start scrcpy's server on the TV with these options (fast: FtvrVideo with x264, which
        stands in for it). It loads, then waits (no processor time, ~40 MB) until
        connect_program. Returns a Program, listed in self.programs."""
        prog = Program(secrets.randbelow(0x7FFFFFFF))
        self.programs.append(prog)
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            prog.port = s.getsockname()[1]
        rc, out = await self.adb.run("forward", f"tcp:{prog.port}", f"localabstract:scrcpy_{prog.scid:08x}")
        if rc != 0:
            raise RuntimeError(f"forward failed: {out.strip()}")
        # cleanup=false: no extra ~33 MB watcher process on the TV. It only restores
        # settings this app never changes (show touches, stay awake, screen timeout,
        # display power); the server file it deletes is pushed again every session.
        if fast:
            cmd = " ".join([f"CLASSPATH={DEVICE_HELPER}:{DEVICE_JAR} app_process / FtvrVideo scid={prog.scid:08x}", *opts])
        else:
            opts = [f"scid={prog.scid:08x}", "log_level=info", "tunnel_forward=true", "control=true",
                    "cleanup=false", "clipboard_autosync=false", "power_on=false", *opts]
            cmd = (f"CLASSPATH={DEVICE_JAR} app_process / com.genymobile.scrcpy.Server "
                   f"{SERVER_VERSION} " + " ".join(opts))
        prog.proc = await asyncio.create_subprocess_exec(
            self.adb.adb, "-s", self.adb.serial, "shell", cmd,
            stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT)
        prog.logs = spawn(self.pipe_server_log(prog), "server log")
        return prog

    async def connect_program(self, prog, sockets):
        """Open a launched program's sockets: it starts its work."""
        for _ in range(100):   # the first socket carries a dummy byte and the device name
            w = None
            try:
                r, w = await asyncio.open_connection("127.0.0.1", prog.port)
                await asyncio.wait_for(r.readexactly(1), 2)
                prog.sockets.append((r, w))
                break
            except (OSError, asyncio.IncompleteReadError, asyncio.TimeoutError):
                if w:
                    w.close()
                if prog.proc.returncode is not None:
                    raise RuntimeError("scrcpy server exited during start") from None
                await asyncio.sleep(0.1)
        else:
            raise RuntimeError("could not connect to the scrcpy server")
        # The server accepts every socket before it sends the device name, so open the
        # others first, then read the name.
        while len(prog.sockets) < sockets:
            prog.sockets.append(await asyncio.open_connection("127.0.0.1", prog.port))
        name = await asyncio.wait_for(prog.sockets[0][0].readexactly(64), 10)
        prog.name = name.split(b"\0", 1)[0].decode("utf-8", "replace")

    async def stop_program(self, prog):
        """Stop a program on the TV and its port forward. Like cleanup(), never raises."""
        for _, w in prog.sockets:
            w.close()
        if prog.proc and prog.proc.returncode is None:
            prog.proc.kill()
        await self.tidy("server stop", lambda: self.adb.shell(f"pkill -f '[s]cid={prog.scid:08x}'", timeout=5))
        if prog.port:
            await self.tidy("port forward", lambda: self.adb.run("forward", "--remove", f"tcp:{prog.port}", timeout=5))
        if prog in self.programs:
            self.programs.remove(prog)

    async def session(self):
        self.hub.broadcast_json({"t": "status", "s": "connecting", "m": "Connecting to the TV..."})
        begin = time.monotonic()
        chosen, via = self.stream_options(), self.via
        await self.pick_route()
        # Copy our files to the TV, unless it has them already.
        _, there = await self.adb.shell(f"md5sum {DEVICE_JAR} {DEVICE_HELPER} {DEVICE_ENCODER} 2>/dev/null; "
                                        "getprop ro.product.cpu.abilist", timeout=20)
        encoder = ENCODER64 if "arm64" in there else ENCODER
        if file_md5(SERVER_JAR) not in there:
            rc, out = await self.adb.run("push", SERVER_JAR, DEVICE_JAR, timeout=60)
            if rc != 0:
                raise RuntimeError(f"push failed: {out.strip()}")
        if self.reader.available and file_md5(HELPER_JAR) not in there:
            rc, out = await self.adb.run("push", HELPER_JAR, DEVICE_HELPER, timeout=60)
            self.reader.available = rc == 0
        # (tried anew in every session, unless it keeps breaking off)
        fast = self.reader.available and os.path.exists(encoder) and self.fast_ends < FAST_ENDS
        if fast and file_md5(encoder) not in there:
            rc, out = await self.adb.run("push", encoder, DEVICE_ENCODER, timeout=60)
            if rc == 0:
                rc, out = await self.adb.shell(f"chmod 755 {DEVICE_ENCODER}", timeout=20)
            fast = rc == 0
        self.set_fast(fast)
        rc, out = await self.adb.shell("pm list packages; " + REMOTE_CMD, timeout=20)
        out, _, about = out.partition("@@remote")
        self.remote, model = remote_of(about.strip())
        self.model_keys = MODEL_KEYS.get(model, {})
        self.installed = {l.split(":", 1)[1].strip() for l in out.splitlines() if l.startswith("package:")}
        self.hub.broadcast_json(self.apps_msg())

        # Two programs on the TV: this one for control and sound, which stays for the whole
        # session, and one for the picture (video_loop), which runs only while a page is in view.
        # The size is known before any picture, as scripts click without one.
        self.w = QUALITY[self.quality][0]
        self.h = self.w * SCREEN_H // SCREEN_W
        tasks = [spawn(self.video_loop(), "video")]   # (alongside: the picture appears sooner)
        try:
            audio = self.audio_mode != "off"
            opts = ["video=false", f"audio={'true' if audio else 'false'}"]
            if audio:
                opts += ["audio_codec=raw", "audio_source=playback"]
                if self.audio_mode == "both":
                    opts.append("audio_dup=true")
            prog = await self.launch_program(opts)
            await self.connect_program(prog, 2 if audio else 1)
            cr, self.ctrl_writer = prog.sockets[-1]   # from here a settings change can end the session
            if self.stream_options() != chosen:   # changed while connecting: start again with them
                self.restart_stream("Switching...")
            elif self.via != via:
                self.check_route()
            self.set_away("")
            note("connected", route=self.route_key, ms=round(1000 * (time.monotonic() - begin)))
            log(f"connected to {prog.name} via {self.route} ({self.adb.serial})")
            self.hub.broadcast_json(self.routes_msg())
            self.hub.broadcast_json({"t": "status", "s": "live", "m": "Connected"})  # the route is shown next to it
            if self.reader.available:
                spawn(self.warm_reader(), "reader warm-up")
            if audio:
                prog.audio = spawn(self.audio_loop(prog.sockets[0][0]), "audio")
            # The session ends when the control socket closes (the TV dropped off, a settings
            # change, the idle disconnect), the program exits, or the picture fails.
            tasks += [spawn(self.drain_control(cr), "control drain"), spawn(prog.proc.wait(), "server exit")]
            await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            if tasks[0].done():
                tasks[0].result()
            raise ConnectionError("the connection ended")
        finally:
            # Runs however the session ends, also when it fails half-way through starting.
            self.ctrl_writer = self.video_ctrl = None
            self.set_asleep(False)
            for prog in self.programs:
                if prog.audio:
                    tasks.append(prog.audio)
                for _, w in prog.sockets:
                    w.close()
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)   # nothing starts after cleanup()

    async def video_loop(self):
        """The picture, only while a page is in view. Compressing it takes the TV 1 to 1.5 of its
        4 cores, and its encoder goes on at full speed when nothing reads the video, so out of
        view the picture's program is stopped. Control and sound go on in theirs. The next one
        is loaded at once and waits, so that the picture is back about a second sooner."""
        while True:
            prog = await self.launch_video()
            await self.hub.video_wanted.wait()
            if prog.proc.returncode is not None:   # it ended while waiting
                await self.stop_program(prog)
                prog = await self.launch_video()
            fast = self.fast
            try:
                await self.show_video(prog)
            except (OSError, EOFError, RuntimeError, asyncio.TimeoutError) as e:
                if fast and self.video_began:
                    soon = time.monotonic() - self.video_from < FAST_SOON
                    self.fast_ends = self.fast_ends + 1 if soon else 0
                    if self.fast_ends == FAST_ENDS:
                        log("x264 keeps breaking off: Android's encoder until the server restarts")
                if self.video_began and isinstance(e, EOFError):   # say what happened, not how it showed
                    if prog.logs:
                        await asyncio.wait([prog.logs], timeout=0.5)
                    raise ConnectionError("the picture stopped: " + (prog.last if fast and prog.last else "its connection closed")) from e
                if not fast or self.video_began:
                    raise
                # x264 can't run here: Android's encoder for the rest of this session
                log("x264 didn't start, using Android's encoder:", repr(e))
                await self.stop_program(prog)
                self.set_fast(False)
                continue
            log(("screensaver" if self.hub.resting else "no page in view") + ": video stopped")

    async def launch_video(self):
        size, bitrate, _ = QUALITY[self.quality]
        if self.fast:
            return await self.launch_program([str(size), str(size * SCREEN_H // SCREEN_W),
                                              str(int((self.args.bitrate or bitrate) * 1_000_000)), DEVICE_ENCODER], fast=True)
        return await self.launch_program([
            "audio=false", "video_codec=h264", f"max_size={size}", f"max_fps={self.frame_cap()}",
            f"video_bit_rate={int((self.args.bitrate or bitrate) * 1_000_000)}",
            # Realtime hint for the encoder: measured ~4% more frames; operating-rate did not help.
            "video_codec_options=priority:int=0"])

    async def show_video(self, prog):
        """Run the picture's program until no page has been in view for PAUSE_AFTER seconds."""
        log(f"video starts: {self.quality}, up to {QUALITY[self.quality][0]}px")
        self.video_from, self.video_size, self.video_began = time.monotonic(), None, False
        await self.connect_program(prog, 2)
        (vr, _), (cr, self.video_ctrl) = prog.sockets
        self.key_asked = time.monotonic()   # the first frame is one
        self.pic, self.pic_kind = PicSum(time.monotonic()), {"q": self.quality, "x264": self.fast}
        tasks = [asyncio.ensure_future(c) for c in (self.read_video(vr), self.out_of_view(), self.drain_control(cr),
                                                    self.note_pictures())]
        try:
            await asyncio.wait(tasks[:2], return_when=asyncio.FIRST_COMPLETED)
            if tasks[0].done():
                tasks[0].result()   # raises: the picture ended by itself
            await self.note_picture()
            self.pic = PicSum(0)   # (the last few frames, which came meanwhile, are not worth a line)
        finally:
            if self.pic.frames > 1:   # it broke off, or a setting changed: too late to ask the TV
                note("picture", **self.pic.sums(time.monotonic()), **self.pic_kind)
            self.video_ctrl = None
            for task in tasks:
                task.cancel()
        await self.stop_program(prog)

    async def note_pictures(self):
        """For the journal: that no picture comes, and every PIC_EVERY s how it is doing."""
        await asyncio.sleep(NO_PICTURE)
        if not self.video_began:
            note("nopicture", s=NO_PICTURE, x264=self.fast, asleep=self.tv_asleep, app=self.fg_pkg, tv=await self.tv_stats())
        while True:
            await asyncio.sleep(PIC_EVERY)
            await self.note_picture()

    async def note_picture(self):
        """Sum the picture up since the last time, unless nothing moved."""
        if self.pic.frames > 1:
            pic, self.pic = self.pic, PicSum(time.monotonic())
            note("picture", **pic.sums(time.monotonic()), **self.pic_kind, tv=await self.tv_stats())

    async def tv_stats(self):
        """What FtvrVideo says of the frames and the TV since the last time: a dict, or None."""
        if not (self.fast and self.video_ctrl):
            return None
        self.stats = asyncio.get_running_loop().create_future()
        try:
            self.video_ctrl.write(bytes([MSG_STATS]))
            d = json.loads(await asyncio.wait_for(self.stats, 1))
            return {k: d[k] for k in TV_STATS if k in d}
        except (asyncio.TimeoutError, OSError, ValueError):
            return None

    async def out_of_view(self):
        """Returns once no page has been in view for PAUSE_AFTER seconds (a quick look at
        another window shouldn't restart the picture)."""
        seen = time.monotonic()
        while time.monotonic() - seen < PAUSE_AFTER:
            await asyncio.sleep(min(0.25, PAUSE_AFTER / 4))
            if self.hub.video_wanted.is_set():
                seen = time.monotonic()

    async def read_video(self, vr):
        """Pass the picture's frames on to the pages. Ends only with an error."""
        codec_id = struct.unpack(">I", await asyncio.wait_for(vr.readexactly(4), 10))[0]
        if codec_id != 0x68323634:
            raise RuntimeError(f"unexpected video codec id {codec_id:#x}")
        guard = LagGuard(LAG_LIMIT if self.frame_cap() < self.args.fps else LAG_LIMIT_UNCAPPED)
        first = True
        while True:
            head = await vr.readexactly(12)
            if head[0] & 0x80:  # session packet: new capture size
                self.w, self.h = struct.unpack(">II", head[4:12])
                log(f"video size {self.w}x{self.h}", quiet=self.video_size == (self.w, self.h))
                self.video_size = (self.w, self.h)
                self.hub.broadcast_json({"t": "size", "w": self.w, "h": self.h})
                continue
            pts_flags, size = struct.unpack(">QI", head)
            data = await vr.readexactly(size)
            if pts_flags & (1 << 62):  # codec config (SPS/PPS)
                guard.restart()
                self.config = data
                self.codec_string = avc_codec_string(data)
                self.hub.broadcast_json(self.cfg_msg())
                continue
            self.video_began = True
            key = bool(pts_flags & (1 << 61))
            pts = pts_flags & ((1 << 61) - 1)
            if key:
                self.key_asked = -1e9
            behind = guard.frame(pts, time.monotonic())
            now = time.monotonic()
            self.behind = (now, guard.behind)
            if first:
                first = False
                note("picture", first_ms=round(1000 * (now - self.video_from)), q=self.quality, x264=self.fast)
            self.pic.frame(now, size, guard.behind)
            if guard.behind > SLOW:
                self.look_why(f"picture {guard.behind:.1f} s behind")
            if behind and not self.fast:   # (x264 has no queue to drop: a key frame would only add to a slow network)
                log(f"the picture fell {behind:.1f} s behind: restarting the TV's encoder")
                self.reset_video("behind")   # (this frame is shown all the same)
                self.hub.restarts += 1
            area = (self.w * self.h) / (960 * 540) if self.w and self.h else 1.0
            if key or size > BIG_BYTES_540 * area:
                self.on_big_change()
            elif size > SMALL_BYTES_540 * area:
                self.last_small = time.monotonic()
            self.hub.broadcast_frame(key, pts, (self.config + data) if key else data)

    # ---- search (stands in for the voice button)

    async def open_search(self, nodes=None):
        """Fire OS starts Alexa only from the real remote's Bluetooth audio session (or the
        TV's own wake word), so a shell cannot start listening. Open the launcher's Search
        instead: Home (unless already there), then focus and click the item labelled "Search",
        then move the highlight down onto the letters so typing can start at once.
        nodes: a screen read the caller has just made (grid_typer), so it isn't read again.
        Returns the grid key left highlighted, or None."""
        say = self.say
        if self.tv_asleep:
            await self.wake_first()
            nodes = None
        started = time.monotonic()
        keys = self.cached_grid_keys()
        if keys and nodes is None:   # (grid_typer has already looked)
            lit = await self.lit_key(keys)
            if lit:   # already open, highlight on the letters
                self.grid_at, self.grid_at_time = lit, time.monotonic()
                say("Search is open: type to search")
                return lit
        # Home's top bar holds Search, so from Home itself there's no need to press Home
        # (and wait for it). If Search isn't in view after all, press Home then.
        home_pressed = False
        if self.fg_label() != "Home":
            self.key(3)
            home_pressed, nodes = True, None
            await asyncio.sleep(0.4)
        deadline = time.monotonic() + 4
        opened = False
        while time.monotonic() < deadline and not opened:
            if nodes is None:
                try:
                    _, nodes = await self.dump_ui()
                except Exception:  # noqa: BLE001
                    nodes = []
            target = next((n for n in nodes if (n.label or "").strip().lower() == "search"), None)
            nodes = None
            if target is None and not home_pressed:
                self.key(3)
                home_pressed = True
                await asyncio.sleep(0.4)
                continue
            if target and self.reader.available:
                try:
                    res = await self.reader.click(target.cx, target.cy, self.w)
                except Exception:  # noqa: BLE001
                    res = {}
                if res.get("found"):
                    if not res.get("click"):
                        await asyncio.sleep(0.12)
                        self.key(KC_CENTER)
                    opened = True
                    break
            await asyncio.sleep(0.15)
        if not opened:
            say("Couldn't find Search on this screen")
            return None
        lit = await self.enter_grid()
        if lit:
            self.grid_at, self.grid_at_time = lit, time.monotonic()
        log(f"opened Search in {time.monotonic() - started:.1f}s" + ("" if lit else " (letters not highlighted)"))
        say("Opened Search: type to search")
        return lit

    async def enter_grid(self):
        """Just after OK on the Search tab: wait for the letters, then step down onto them.
        Returns the highlighted key, or None."""
        keys = self.cached_grid_keys()
        if keys:
            lit = await self.enter_known_grid(keys)
            if lit:
                return lit
        # First time (no key positions yet) or the quick way failed: read the screen until
        # the page has stopped sliding. Slow: reads take up to a second while it loads.
        _, keys = await self.read_grid(expect=True)
        lit = None
        if "space" in keys and "backspace" in keys:
            lit = await self.lit_key(keys)
            if lit is None:
                self.key(KC_DOWN)
                deadline = time.monotonic() + 1.5
                while lit is None and time.monotonic() < deadline:
                    await asyncio.sleep(0.05)
                    lit = await self.lit_key(keys)
        return lit

    async def enter_known_grid(self, keys):
        """enter_grid with the key positions known: watch the picture (one screenshot, ~0.1 s)
        instead of reading the screen. Down goes once the letters are up and none is lit
        (the highlight is still on the Search tab). Returns the lit key, or None."""
        await asyncio.sleep(0.15)
        deadline = time.monotonic() + 3
        calm = 0
        while True:
            names, vals = await self.grid_sample(keys)
            lit = grid_lit(names, vals)
            if lit:
                return lit
            calm = calm + 1 if grid_dark(names, vals) else 0
            if calm >= 2:      # twice in a row: not a frame of the page sliding in
                break
            if time.monotonic() > deadline:
                return None
            await asyncio.sleep(0.05)
        for _ in range(2):     # a Down sent while the page was still changing may be lost
            self.key(KC_DOWN)
            end = time.monotonic() + 1.0
            while time.monotonic() < end:
                await asyncio.sleep(0.05)
                lit = await self.lit_key(keys)
                if lit:
                    return lit
        return None

    # ---- typing on the home screen's search grid
    #
    # Fast path, only on Fire TV's Search page: the grid never changes, so once the
    # highlighted key is known each letter is a few arrow presses and OK sent over the
    # control socket (milliseconds). The screen is read only to find the highlight at
    # the start of a burst of typing, and only fully when the grid isn't in view yet.

    def grid_type(self, chars):
        """Queue characters ("\\b" = backspace); one task presses them in order."""
        self.grid_pending.extend(chars)
        if not (self.grid_task and not self.grid_task.done()):
            self.grid_task = spawn(self.grid_typer(), "typing")

    async def read_grid(self, expect=False):
        """Read the whole screen; returns (nodes, keys by lower-case label). With
        expect (just after opening Search), read until the grid has appeared and
        stopped moving: the page slides in, and a read taken mid-slide puts every
        key one column off."""
        prev = None
        for _ in range(15):
            try:
                _, nodes = await self.dump_ui()
            except ScreenUnreadable:
                if not expect:
                    raise
                nodes = []   # still opening
            keys = {n.label.strip().lower(): n for n in nodes if n.label}
            sp = keys.get("space")
            pos = (sp.cx, sp.cy) if sp else None
            if not expect or (pos is not None and pos == prev):
                break
            prev = pos
            await asyncio.sleep(0.1)
        if "space" in keys and "backspace" in keys:
            # The grid never moves once shown: keep it for quick checks later.
            self.grid_keys, self.grid_keys_w = keys, self.w
        return nodes, keys

    def cached_grid_keys(self):
        """The grid's keys from an earlier read, if still usable (same app in front,
        same video size)."""
        if self.grid_keys and self.grid_keys_w == self.w and self.fg_pkg == LAUNCHER_PKG:
            return self.grid_keys
        return None

    async def lit_key(self, keys):
        """The grid key with the highlight, judged from the picture: this home screen
        doesn't report its highlight reliably to accessibility, but the highlighted key
        is the only one drawn white. Samples each key just inside its top edge (above
        the letter). Returns None unless exactly one key is lit and all the others are
        dark, which also shows the Search page is really on screen."""
        return grid_lit(*await self.grid_sample(keys))

    async def grid_sample(self, keys):
        """Brightness of each grid key just inside its top edge: (names, values)."""
        names = [k for k in GRID_POS if k in keys]
        pts = []
        for k in names:
            n = keys[k]
            pts += [int(n.cx), int(n.r[1] + max(2, (n.r[3] - n.r[1]) * 0.08))]
        res = await self.reader.ask(f"lit {int(self.w)} " + " ".join(map(str, pts)), "lit")
        return names, res.get("lit", [])

    async def focus_grid(self, keys, name):
        """Move the highlight onto one key (from anywhere, through accessibility) and
        wait until the picture shows it there. Returns "typed" if the TV took it as a
        press, "ok" when the highlight is on it, "" if it didn't get there."""
        n = keys[name]
        res = await self.reader.click(n.cx, n.cy, self.w)
        if not res.get("found") or (res.get("label") or "").strip().lower() != name:
            return ""
        if res.get("click"):
            return "typed"
        # The highlight moves a moment after the request: wait until it shows.
        deadline = time.monotonic() + 1.5
        while time.monotonic() < deadline:
            if await self.lit_key(keys) == name:
                return "ok"
            await asyncio.sleep(0.05)
        return ""

    async def grid_typer(self):
        # Let a click or the Search button finish first (it may be opening Search).
        if self.nav_task and not self.nav_task.done():
            try:
                await asyncio.shield(self.nav_task)
            except BaseException:  # noqa: BLE001
                if being_cancelled():
                    raise
        # The highlighted key, if we know it: only what our own presses put there.
        # (This home screen's accessibility info can't be trusted for the highlight.)
        at = self.grid_at if time.monotonic() - self.grid_at_time < GRID_TRUST_S else None
        opened = False    # already tried opening Search for this burst
        misses = 0
        try:
            if at is None and self.grid_pending:
                # Quick check with the grid we already know: one look at the picture.
                keys = self.cached_grid_keys()
                if keys:
                    at = await self.lit_key(keys)
            while self.grid_pending:
                ch = self.grid_pending[0]
                name = GRID_NAMES.get(ch, ch.lower())
                if at is not None:
                    # Fast path: arrows from the known key, then OK.
                    if name not in GRID_POS:
                        self.grid_pending.pop(0)
                        self.say(f"\u201c{ch}\u201d isn't on the TV's search keyboard")
                        continue
                    for k in grid_route(at, name) + [KC_CENTER]:
                        self.key(k)
                    at = name
                    self.grid_pending.pop(0)
                    continue
                # Slow path, once per burst: find the grid and its highlight.
                nodes, keys = await self.read_grid(expect=opened)
                if any(n.focused and "EditText" in n.cls for n in nodes):
                    # A real text box has the focus: type into it the normal way.
                    rest, self.grid_pending = "".join(self.grid_pending), []
                    for part in re.findall("\b|[^\b]+", rest):
                        self.key(KC_DEL) if part == "\b" else self.inject_text(part)
                    return
                if not ("space" in keys and "backspace" in keys):
                    # Not on the Search page.
                    if ch == "\b":
                        self.grid_pending.pop(0)
                        self.key(KC_DEL)
                        continue
                    if opened:
                        self.say("Couldn't find the search keyboard")
                        self.grid_pending.clear()
                        return
                    opened = True
                    at = await self.open_search(nodes)
                    continue
                if name not in keys or name not in GRID_POS:
                    self.grid_pending.pop(0)
                    self.say(f"\u201c{ch}\u201d isn't on the TV's search keyboard")
                    continue
                at = await self.lit_key(keys)
                if at is not None:
                    continue   # fast path from here
                # The highlight is off the grid (e.g. on the Search tab): bring it here.
                got = await self.focus_grid(keys, name)
                if got == "typed":
                    at = name
                    self.grid_pending.pop(0)
                elif got == "ok":
                    at = name   # the fast path presses OK on it
                else:
                    misses += 1
                    if misses > 2:
                        self.say("Couldn't reach the search keyboard, please try again")
                        self.grid_pending.clear()
                        return
                    opened = True  # wait for a still grid on the next read
        except ScreenUnreadable:
            self.grid_pending.clear()
            at = None
            self.say(UNREADABLE)
        except BaseException:
            # Stopped or failed half-way: drop the rest rather than type it out later.
            self.grid_pending.clear()
            at = None
            raise
        finally:
            self.grid_at, self.grid_at_time = at, time.monotonic()

    # ---- sharp when still

    def on_big_change(self):
        self.last_big = time.monotonic()
        self.go_live()

    def go_live(self):
        if self.still_shown:
            self.still_shown = False
            self.hub.broadcast_json({"t": "live"})  # sent before the frame that moved

    def note_input(self):
        self.rest_after = time.monotonic() + SAVER_HOLD
        if self.hub.resting:
            self.check_rest()
        # Show the live video at once so the response is visible without delay.
        self.on_big_change()

    def set_stills(self, on):
        self.stills = bool(on)
        save_setting(STILLS_FILE, "on" if self.stills else "off")
        if not self.stills and self.still_shown:
            self.still_shown = False
            self.hub.broadcast_json({"t": "live"})
        self.hub.broadcast_json({"t": "stills", "on": self.stills})

    def want_still_again(self):
        """For a new viewer: forget the still already sent so one goes out again."""
        self.still_shown = False
        self.still_for = None

    async def still_loop(self):
        failures = 0
        while True:
            await asyncio.sleep(0.1)
            if not (self.stills and self.hub.video_wanted.is_set() and self.ctrl_writer and self.reader.available):
                continue
            if self.w >= STILL_MAX_W:
                continue  # 1080p video is already full resolution: a still adds nothing
            now = time.monotonic()
            quiet_since = self.last_big
            if not quiet_since or now - quiet_since < STILL_DELAY:
                continue
            if self.still_shown:
                # Already sharp: refresh only if something small changed since.
                if not (self.last_small > self.last_still_at and now - self.last_still_at >= STILL_REFRESH):
                    continue
            elif self.still_for == quiet_since:
                continue
            self.still_for = quiet_since
            self.last_still_at = now
            try:
                d = await self.reader.ask(f"shot {STILL_MAX_W} {STILL_QUALITY}", "img", background=True)
                jpg = base64.b64decode(d["img"])
                failures = 0
            except Exception as e:  # noqa: BLE001
                failures += 1
                if failures == 3:
                    log("sharp stills unavailable:", repr(e))
                if failures >= 3:
                    await asyncio.sleep(10)
                continue
            if self.last_big != quiet_since or not self.stills:
                continue  # it moved while we were capturing; the next quiet spell retries
            self.still_shown = True
            self.hub.broadcast_still(jpg)

    async def audio_loop(self, reader):
        try:
            codec = struct.unpack(">I", await reader.readexactly(4))[0]
            if codec in (0, 1):
                log("the TV did not allow audio capture")
                self.say("The TV did not allow sound capture")
                return
            while True:
                head = await reader.readexactly(12)
                pts_flags, size = struct.unpack(">QI", head)
                data = await reader.readexactly(size)
                if pts_flags & (1 << 62):  # codec config (none for raw)
                    continue
                self.hub.broadcast_audio(data)
        except (asyncio.IncompleteReadError, ConnectionError, asyncio.CancelledError):
            pass

    ROUTE_LABELS = {"home": "home network", "tailscale": "Tailscale", "fixed": "the given address"}

    def routes(self):
        if self.via == "fixed":
            return [("fixed", self.args.serial)]
        # A route button is a preference, not a lock: the other route stays as the
        # fallback, so leaving home after clicking "Home network" still works.
        order = ["tailscale", "home"] if self.via == "tailscale" else ["home", "tailscale"]
        return [(k, self.addrs[k]) for k in order if self.addrs[k]]

    def routes_msg(self):
        return {"t": "routes", "home": self.reach["home"], "tailscale": self.reach["tailscale"],
                "active": self.route_key if self.ctrl_writer else "", "via": self.via,
                "unset": [k for k, a in self.addrs.items() if not a]}

    def set_addr(self, key, addr):
        """The setup found a way to the TV (or, with "", one is not wanted any more)."""
        old, self.addrs[key] = self.addrs[key], addr
        save_json_file(TV_FILE, self.addrs)
        self.addr_set.set()
        if self.away == "setup" and self.routes():   # (a page that opens now must not start the setup)
            self.set_away("")
        if addr != old:
            self.reach[key] = None
            if self.route_key == key and self.ctrl_writer:
                self.restart_stream("Connecting to the TV...")
        self.hub.broadcast_json(self.routes_msg())

    def set_via(self, v):
        if self.via == "fixed" or v not in ("auto", "home", "tailscale") or v == self.via:
            return
        self.via = v
        self.hub.broadcast_json(self.routes_msg())
        self.check_route()

    def check_route(self):
        # Reconnect only if the new preference picks a different route than the one in use.
        best = next((k for k, _ in self.routes() if self.reach.get(k) is not False), None)
        if best and best != self.route_key:
            self.restart_stream(f"Switching to {self.ROUTE_LABELS[best]}...")

    @staticmethod
    async def port_open(addr, timeout=2.0):
        host, _, port = addr.rpartition(":")
        try:
            _, w = await asyncio.wait_for(asyncio.open_connection(host, int(port or 5555)), timeout)
            w.close()
            return True
        except Exception:  # noqa: BLE001
            return False

    async def probe_routes(self):
        """Every few seconds, see which ways to the TV answer (greys out the others)."""
        while True:
            if self.hub.clients and self.via != "fixed":
                asked = {k: a for k, a in self.addrs.items() if a}
                res = await asyncio.gather(*(self.port_open(a, 1.5) for a in asked.values()))
                new = dict.fromkeys(self.addrs, None)
                new.update(zip(asked, res))
                if new != self.reach and all(self.addrs[k] == a for k, a in asked.items()):
                    self.reach = new
                    self.hub.broadcast_json(self.routes_msg())
            await asyncio.sleep(5)

    async def idle_watch(self):
        """Disconnect from the TV once no page has been open for IDLE_DISCONNECT seconds."""
        while True:
            await asyncio.sleep(5)
            if (not self.hub.watching() and self.ctrl_writer
                    and time.monotonic() - self.hub.last_viewer > IDLE_DISCONNECT):
                self.idling = True
                self.ctrl_writer.close()

    async def pick_route(self):
        """Use the first way to the TV that answers: quick TCP check, then adb connect."""
        problems = []
        for key, addr in self.routes():
            label = self.ROUTE_LABELS[key]
            self.hub.broadcast_json({"t": "status", "s": "connecting", "m": f"Trying {'the ' if key == 'home' else ''}{label}..."})
            ok = await self.port_open(addr, 2.5)
            if key in self.reach and ok != self.reach[key]:
                self.reach[key] = ok
                self.hub.broadcast_json(self.routes_msg())
            if not ok:
                problems.append(f"{label} ({addr}) not reachable")
                if len(self.routes()) > 1:
                    log(f"{label} ({addr}) not reachable, trying the next way")
                continue
            prev, self.adb.serial = self.adb.serial, addr
            try:
                await self.adb.run("connect", addr, timeout=15, serial=False)
                rc, out = await self.adb.run("get-state", timeout=10)
            except asyncio.TimeoutError:
                rc, out = 1, "adb timed out"
            # Exactly "device". Errors such as "error: device '...' not found" or
            # "unauthorized" also contain the word and must fall through to the next route.
            if rc == 0 and out.strip().splitlines()[-1:] == ["device"]:
                # Drop connections to the TV over the other routes (stale after moving networks).
                for other in {prev, *self.addrs.values()} - {addr, None, ""}:
                    try:
                        await self.adb.run("disconnect", other, timeout=5, serial=False)
                    except asyncio.TimeoutError:
                        pass
                self.route, self.route_key = label, key
                return
            problems.append(f"{label}: {out.strip()[:80]}")
            log(f"{label} ({addr}) answered but adb is not ready: {out.strip()[:80]}")
        self.set_away("gone" if all(p.endswith("not reachable") for p in problems) else "unready")
        raise RuntimeError("TV not reachable: " + "; ".join(problems))

    def set_away(self, why):
        if why != self.away:
            self.away = why
            note("away", why=why)
            self.hub.broadcast_json({"t": "away", "why": why})

    async def warm_reader(self):
        try:
            await self.reader.read()
        except Exception as e:  # noqa: BLE001
            if unreadable(e):   # asleep, or an app is starting: the reader itself works
                log("screen reader: nothing to read yet", quiet=True)
            else:
                log("fast screen reader unavailable, clicks will use uiautomator dump:", repr(e))

    async def pipe_server_log(self, prog):
        async for line in prog.proc.stdout:
            text = line.decode("utf-8", "replace").rstrip()
            if text.startswith("STATS "):
                if self.stats and not self.stats.done():
                    self.stats.set_result(text[6:])
            elif text:
                prog.last = text
                log("[tv]", text, quiet=bool(TV_ROUTINE_RE.search(text)))

    async def drain_control(self, reader):
        try:
            while await reader.read(4096):
                pass
        except Exception:  # noqa: BLE001
            pass

    def cfg_msg(self):
        return {"t": "cfg", "codec": self.codec_string, "w": self.w, "h": self.h}

    def set_installed(self, pkgs):
        """An app came or went while connected: the remote's app buttons follow."""
        if pkgs and pkgs != self.installed:
            self.installed = pkgs
            self.hub.broadcast_json(self.apps_msg())

    def apps_msg(self):
        return {"t": "apps", "installed": sorted(self.installed), "remote": self.remote}

    # ---- foreground tracking (decides touch vs D-pad clicks)

    def mode(self):
        """How a click is sent: Fire OS's own screens ignore touch, apps take it."""
        return "dpad" if self.fg_pkg.startswith(DPAD_PREFIXES) else "touch"

    async def poll_foreground(self):
        told = False
        while True:
            # (once more a second after news: its last step may have been missed)
            wait = FG_EVERY_TOLD if self.reader.running and not told else FG_EVERY
            try:
                await asyncio.wait_for(self.changed.wait(), wait)
                told = True
            except asyncio.TimeoutError:
                told = False
            self.changed.clear()
            if not ((self.hub.clients or self.hub.scripts) and self.ctrl_writer):
                continue  # not streaming (or waiting for the TV to boot): leave the TV alone
            await self.read_foreground(settle=told)

    async def read_foreground(self, settle=False):
        """Find the app and screen in front (and whether the TV is awake); tell the pages if it changed.
        poll_foreground runs it; a script's `look` runs it too, so its name is never stale.
        settle: a screen is just opening, so wait until its window belongs to the activity in front."""
        pkg, act, awake = "", "", None
        if self.reader.available and self.ctrl_writer:
            try:
                for i in range(FG_TRIES if settle else 1):
                    if i:
                        await asyncio.sleep(FG_SETTLE)
                    r = await self.reader.ask("pkg", "pkg", background=True)
                    if r.get("awake") is False or r.get("pkg") and r["pkg"] == r.get("ap", r["pkg"]):
                        break   # (else a window without an activity of its own: taken after a few looks)
                pkg, act, awake = r.get("pkg") or "", r.get("act") or "", r.get("awake")
            except Exception:  # noqa: BLE001
                pkg = ""
        if awake is None or (awake and not pkg):
            # No helper answer: ask the shell (a sleeping TV has no app in front).
            try:
                _, out = await self.adb.shell(
                    "dumpsys power | grep -m1 mWakefulness=; "
                    "dumpsys activity activities | grep -m1 topResumedActivity", timeout=5)
            except Exception:  # noqa: BLE001
                return
            w = re.search(r"mWakefulness=(\w+)", out)
            awake = (w.group(1) not in ("Asleep", "Dozing")) if w else True
            m = re.search(r" u\d+ ([\w.]+)/([\w.$]+)", out)
            pkg = m.group(1) if m else ""
            act = (pkg + m.group(2) if m.group(2).startswith(".") else m.group(2)) if m else ""
        self.set_asleep(not awake)
        if pkg != HDMI_PKG:
            self.hdmi = None
        if pkg and (pkg, act) != (self.fg_pkg, self.fg_act):
            self.fg_pkg, self.fg_act = pkg, act
            note("front", app=pkg, screen=act.rsplit(".", 1)[-1])
            self.grid_at = None
            # (grid_keys stay: the Search page never moves, and every use checks the picture)
            self.hub.broadcast_json(self.fg_msg())
            if self.all_apps is None and "allapps" not in self.more_tasks:
                self.more("allapps", self.load_apps)  # once: gives the bar real app names
            self.name_app()
            if pkg == HDMI_PKG:
                self.more("hdmi", self.read_hdmi)
        self.check_rest()

    def check_rest(self):
        """Mirroring the screensaver, which always moves, keeps the TV ~90% busy (43% without). So
        its picture is paused as soon as it comes up, however it was opened, until Show asks for it.
        An input during it brings the picture back for SAVER_HOLD (it may be ending it)."""
        now = time.monotonic()
        on = self.fg_pkg == SAVER_PKG and self.fg_act.endswith(SAVER_ACT)
        if on != self.saver_on:
            self.saver_on, self.saver_shown, self.rest_after = on, False, now   # (not the input that opened it)
        rest = on and not self.saver_shown and now >= self.rest_after
        if rest != self.hub.resting:
            self.hub.resting = rest
            log("screensaver: picture paused" if rest else "screensaver over, or its picture is wanted")
            self.hub.update_viewers()
            self.hub.broadcast_json({"t": "saver", "on": rest})

    def show_saver(self):
        self.saver_shown = True
        self.check_rest()

    def name_app(self):
        """Ask the TV for the name of the app in front if it is not in the app list."""
        pkg = self.fg_pkg
        if self.all_apps is not None and PKG_RE.match(pkg) and self.fg_label() == pkg and pkg not in self.names:
            self.names[pkg] = pkg   # (asked once)
            spawn(self.read_name(pkg), "app name")

    async def read_name(self, pkg):
        _, out = await self.adb.shell(f"CLASSPATH={DEVICE_HELPER} app_process / FtvrApps name {pkg}", timeout=20)
        m = re.search(r"^name=(.+)$", out, re.M)
        if m and m.group(1).strip():
            self.names[pkg] = m.group(1).strip()
            if pkg == self.fg_pkg:
                self.hub.broadcast_json(self.fg_msg())

    def look_why(self, why):
        """The TV stalls: note what keeps it busy, once in a while (a quick look, nothing changed)."""
        now = time.monotonic()
        if self.ctrl_writer and now - self.looked_at >= STALL_GAP:
            self.looked_at = now
            spawn(self.note_load(why), "load snapshot")

    async def note_load(self, why):
        try:
            _, out = await self.adb.shell(LOAD_CMD, timeout=30)
        except asyncio.TimeoutError:
            return
        note("load", why=why, app=self.fg_pkg, **parse_load(out))

    def set_asleep(self, asleep):
        if asleep != self.tv_asleep:
            self.tv_asleep = asleep
            log("the TV is sleeping" if asleep else "the TV woke up")
            self.hub.broadcast_json({"t": "sleep", "on": asleep})

    # ---- "More" panel: every app, inputs, TV status, close app, restart, screenshot

    def more(self, kind, coro_fn, after=False):
        """Run one job per kind at a time; a click while one runs is ignored, unless after=True:
        then it runs once the current job ends (the TV tab's Update, clicked while it opens)."""
        task = self.more_tasks.get(kind)
        if task and not task.done():
            if after:
                self.more_after[kind] = coro_fn
            return
        self.more_tasks[kind] = spawn(self.more_job(kind, coro_fn), kind)

    async def more_job(self, kind, coro_fn):
        while coro_fn:
            try:
                await coro_fn()
            except Exception as e:  # noqa: BLE001
                log(f"{kind} failed:", repr(e), exc=e)
                self.hub.broadcast_json({"t": kind, "err": "The TV did not answer"})
            coro_fn = self.more_after.pop(kind, None)

    async def load_apps(self):
        """Every app that can be opened, with name and icon (FtvrApps, in the helper jar)."""
        _, check = await self.adb.shell(APPS_CHECK_CMD, timeout=30)
        # "pm list packages -3": installed by the user, so removable (as in Android's own Settings)
        mine = check.split("@@all", 1)[0]
        self.user_pkgs = {line[8:].strip() for line in mine.splitlines() if line.startswith("package:")}
        self.set_installed(set(re.findall(r"^package:(\S+)", check.partition("@@all")[2].partition("@@off")[0], re.M)))
        sig = hashlib.sha1(check.encode()).hexdigest()
        cache = load_json_file(APPS_CACHE_FILE)
        if cache and cache.get("sig") == sig and cache.get("lines"):
            lines = cache["lines"]
        else:
            _, out = await self.adb.shell(f"CLASSPATH={DEVICE_HELPER} app_process / FtvrApps {APP_ICON_PX}", timeout=30)
            lines = [line for line in out.splitlines() if line.startswith("{")]
            if lines:
                save_json_file(APPS_CACHE_FILE, {"sig": sig, "lines": lines})
                log(f"app list drawn and saved ({len(lines)} apps)")
            else:
                lines, check = [], out
        apps = []
        for line in lines:
            if line.startswith("{"):
                try:
                    a = json.loads(line)
                except ValueError:
                    continue
                if a.get("p") not in HIDDEN_APPS and PKG_RE.match(a.get("p", "")):
                    if a["p"] in KEEP_APPS:
                        a["k"] = KEEP_APPS[a["p"]]   # protected: the page says why
                    elif a["p"] in self.user_pkgs:
                        a["u"] = 1
                    apps.append(a)
        if not apps:
            raise RuntimeError("no apps: " + check.strip()[-160:])
        # Two apps with one name ("Translate" by Google and by Yandex): add the maker.
        names = [a["l"] for a in apps]
        for a in apps:
            if names.count(a["l"]) > 1:
                a["l"] += f" ({a['p'].split('.')[1].capitalize()})"
        apps.sort(key=lambda a: a["l"].lower())
        if apps != self.all_apps:
            self.all_apps = apps
            self.hub.broadcast_json({"t": "allapps", "apps": apps})
            self.hub.broadcast_json(self.fg_msg())  # the bar can now name the app in front
            self.name_app()

    async def read_blank(self):
        """Tell the pages why the picture is black (they ask only while theirs is)."""
        out = ""
        if not blank_reason(self.fg_pkg, ""):   # the app in front doesn't tell: ask the TV
            _, out = await self.adb.shell(BLANK_CMD, timeout=10)
        why = blank_reason(self.fg_pkg, out)
        if (why, self.fg_pkg) != self.blank_said:
            self.blank_said = why, self.fg_pkg
            note("blank", why=why, app=self.fg_pkg)
        self.hub.broadcast_json({"t": "blank", "why": why, "app": self.fg_label(),
                                 "plugged": self.hdmi[1] if self.hdmi else None})
        if self.fg_pkg == HDMI_PKG:
            self.more("hdmi", self.read_hdmi)   # (another input may have been chosen)

    async def read_hdmi(self):
        """Which HDMI input the TV shows, and whether it says something is plugged in there."""
        try:
            _, out = await self.adb.shell("dumpsys tv_input", timeout=10)
        except asyncio.TimeoutError:
            return   # busy switching: the page asks again
        now = hdmi_now(out)
        if now and self.fg_pkg == HDMI_PKG and now != self.hdmi:
            self.hdmi = now
            self.hub.broadcast_json(self.fg_msg())
            self.hub.broadcast_json({"t": "blank", "why": "hdmi", "app": now[0], "plugged": now[1]})

    async def read_xray(self):
        """One reading for the page's X-Ray overlay (the helper's "xray": the figures Amazon's
        System X-Ray shows, read the same way, with X-Ray off on the TV)."""
        d = await self.reader.ask("xray", "ms", background=True)
        now, rx = time.monotonic(), d.get("rx", -1)
        bps = None
        if rx >= 0 and self.xray_rx and now > self.xray_rx[0] and rx >= self.xray_rx[1]:
            bps = round((rx - self.xray_rx[1]) * 8 / (now - self.xray_rx[0]))
        self.xray_rx = (now, rx) if rx >= 0 else None
        load, cpu = None, (d["cpu"], d["idle"]) if "cpu" in d else None
        if cpu and self.xray_cpu and cpu[0] > self.xray_cpu[0]:
            load = round(100 * (1 - (cpu[1] - self.xray_cpu[1]) / (cpu[0] - self.xray_cpu[0])))
        self.xray_cpu = cpu
        # The picture in the remote: frames sent to the pages in the last 2 s. None sent = nothing moves.
        sent = [f for f in getattr(self.hub, "frame_log", ()) if f[0] > now - 2]
        behind = self.behind[1] if sent and now - self.behind[0] < 2 else None
        pkg = d.get("pkg", "")
        name = (self.fg_label() if pkg == self.fg_pkg else "") or SYSTEM_LABELS.get(pkg) or self.app_label(pkg)
        self.hub.broadcast_json({
            "t": "xray", "w": d.get("w"), "h": d.get("h"), "hz": d.get("hz"),
            "app": name, "appk": d.get("app"), "totalk": d.get("total"), "availk": d.get("avail"),
            "rssi": d.get("rssi"), "ch": wifi_channel(d.get("freq")), "bps": bps,
            "cpu": load, "temp": d.get("temp"), "hot": d.get("hot"), "vh": self.h,
            "fps": round(len(sent) / 2), "behind": behind if behind is None else round(behind, 1)})

    async def wake_first(self):
        """Opening something on a sleeping TV wakes it first: an app start alone leaves the
        screen off. Waits until the TV says it is awake, then lets Home come up before going on."""
        if not self.tv_asleep:
            return
        log("waking the TV to open something")
        self.key(KC_WAKEUP)
        end = time.monotonic() + WAKE_WAIT
        while time.monotonic() < end:
            await asyncio.sleep(0.3)
            await self.read_foreground()
            if not self.tv_asleep:
                break
        await asyncio.sleep(WAKE_SETTLE)

    async def open_app(self, pkg):
        await self.wake_first()
        self.start_app(pkg)

    async def open_key(self, code):
        await self.wake_first()
        self.key(code)

    async def open_system(self, name):
        """One of the More panel's System buttons (SYSTEM_SCREENS)."""
        label, kind, target = SYSTEM_SCREENS[name]
        await self.wake_first()
        if kind == "key":
            self.key(target)
        elif kind == "app":
            self.start_app(target)
        else:
            _, out = await self.adb.shell(f"am start -n {target}", timeout=10)
            if "Error" in out or "Exception" in out:
                log(f"could not open {label}:", out.strip()[-200:])
                self.say(f"Couldn't open {label}")

    def launch(self, pkg):
        if pkg in self.installed or self.all_apps and pkg in {a["p"] for a in self.all_apps}:
            self.more("launch", lambda: self.open_app(pkg), after=True)   # the last click wins

    def app_label(self, pkg):
        return next((a["l"] for a in self.all_apps or [] if a["p"] == pkg), self.names.get(pkg, pkg))

    async def load_inputs(self):
        _, out = await self.adb.shell("dumpsys tv_input", timeout=10)
        ids = set(re.findall(r"TvInputInfo\{id=([\w./]+)", out))
        found = {}
        for hw, port, cable in HDMI_HW_RE.findall(out):
            iid = next((i for i in ids if i.endswith("/HW" + hw)), None)
            if iid:   # cable status: 1 = something plugged in, 2 = nothing, 0 = unknown
                found[int(port)] = {"id": iid, "name": f"HDMI {port}", "plugged": cable != "2"}
        self.inputs = [found[k] for k in sorted(found)]
        self.hub.broadcast_json({"t": "inputs", "list": self.inputs})

    async def switch_input(self, iid):
        name = next((i["name"] for i in self.inputs if i["id"] == iid), "")
        port = name.rpartition(" ")[2]
        if not port.isdigit() or not 1 <= int(port) <= 4:
            return
        # The key a universal remote sends. (Opening the input's address, Android's way, ends in Live
        # TV's settings, and Fire OS's input player can only be opened by its own apps.)
        await self.wake_first()
        self.key(KC_HDMI_1 + int(port) - 1)
        self.say("Switched to " + name)

    async def load_health(self):
        """The TV tab's Status, every 5 s while it is open: through the helper (~50 ms on the TV),
        else a shell command (~0.8 s, a new adb shell each time)."""
        if self.reader.available and self.ctrl_writer:
            try:
                d = await self.reader.ask("health", "ms", background=True)
                self.hub.broadcast_json(dict(health_from_helper(d), t="health", route=self.route))
                return
            except Exception as e:  # noqa: BLE001
                log("status through the helper failed, using the shell:", repr(e)[:120])
        _, out = await self.adb.shell(
            "dumpsys wifi | grep -m1 mWifiInfo; df -k /data | tail -1; "
            "grep -E 'MemTotal|MemAvailable' /proc/meminfo; cat /proc/uptime", timeout=10)
        self.hub.broadcast_json(dict(parse_health(out), t="health", route=self.route))

    async def load_raw(self):
        """All settings, live (the TV tab, and every 2 s while its Changed list is open)."""
        _, out = await self.adb.shell(RAW_CMD, timeout=15)
        raw = parse_raw(out)
        if not raw:
            raise RuntimeError("incomplete answer")
        self.hub.broadcast_json({"t": "raw", "raw": raw})

    async def load_info(self, update=False):
        """The TV tab's details: the last answer at once, then the parts that change (~1.3 s)
        with the saved parts that don't (see INFO_FIXED). Those are read again (~4 s more) with
        update=True (the Update button), when none are saved, or when another TV answers."""
        if self.info and not update:
            self.hub.broadcast_json(self.info)
        fixed = self.info_fixed
        if update or not fixed:
            _, out = await self.adb.shell(INFO_FIXED_CMD + "; " + INFO_LIVE_CMD, timeout=40)
            fixed_out, live_out = split_info(out)
        else:
            _, live_out = await self.adb.shell(INFO_LIVE_CMD, timeout=30)
            fixed_out = fixed["out"]
            serial = info_part(live_out, "serial")
            if serial and serial != fixed.get("serial"):
                log("another TV answered: reading its details")
                _, fixed_out = await self.adb.shell(INFO_FIXED_CMD, timeout=30)
                fixed = None
        # A TV that dropped off answers with adb's error text: never save that over good details.
        if not info_part(live_out, "serial") or not info_part(fixed_out, "props"):
            raise RuntimeError("incomplete answer")
        if fixed is None or update or fixed_out is not fixed["out"]:
            fixed = {"serial": info_part(live_out, "serial"), "at": int(time.time()), "out": fixed_out}
            self.info_fixed = fixed
            save_info_cache(fixed)
            log("TV details read and saved")
        self.info = dict(parse_info(fixed_out + "\n" + live_out), t="info", saved=fixed["at"])
        self.hub.broadcast_json(self.info)

    def tv_part(self, pkg):
        """Is this a piece of the TV itself (an HDMI input, a menu, a system pop-up), not an app?"""
        if pkg in SYSTEM_LABELS:
            return True
        own = pkg == "android" or pkg.startswith(("com.android.", "com.amazon.", "com.tcl."))
        return own and pkg not in self.user_pkgs and pkg not in {a["p"] for a in self.all_apps or []}

    async def close_app(self):
        pkg = self.fg_pkg
        if not pkg or pkg == LAUNCHER_PKG or not PKG_RE.match(pkg):
            self.say("No app to close")
            return
        if self.tv_part(pkg):
            log("close: a part of the TV is in front, going Home instead:", pkg)
            self.key(3)
            self.say(f"{self.fg_label()} is part of the TV: went Home")
            return
        await self.adb.shell(f"am force-stop {pkg}", timeout=10)
        log("closed", pkg)
        self.say("Closed " + self.app_label(pkg))

    def in_turn(self, m, act):
        """Carry out an input after those before it. Most are sent at once, but Enter first asks
        the TV about its keyboard, and arrows or letters typed meanwhile must not overtake it."""
        self.waiting.append((m, act))
        self.next_turn()

    def next_turn(self):
        while self.waiting and not (self.turn and not self.turn.done()):
            m, act = self.waiting.pop(0)
            while m.get("t") == "text" and self.waiting and self.waiting[0][0].get("t") == "text":
                m = {"t": "text", "s": (str(m.get("s", "")) + str(self.waiting.pop(0)[0].get("s", "")))[:TEXT_LIMIT]}
            try:
                act(m)
            except Exception as e:  # noqa: BLE001
                log("bad message:", repr(e), exc=e)

    def take_turn(self, coro, name):
        """Later inputs wait until this is done."""
        self.turn = spawn(coro, name)
        self.turn.add_done_callback(lambda _: self.next_turn())

    async def turns_done(self):
        while self.turn and not self.turn.done():
            await asyncio.shield(self.turn)

    async def ime_state(self):
        """The TV's on-screen keyboard, from the helper: {"up": 0 or 1}, with "x", "y", "w" for its
        action key when found; {} when the helper can't say."""
        if not (self.reader.available and self.ctrl_writer):
            return {}
        try:
            r = await self.reader.ask("ime", "up")
        except Exception as e:  # noqa: BLE001
            log("could not look for the TV keyboard:", repr(e))
            return {}
        return r if "err" not in r else {}

    async def keyboard_up(self):
        return bool((await self.ime_state()).get("up"))

    async def enter(self):
        """Enter on the Mac keyboard: OK, except while the TV's on-screen keyboard is up. There
        OK would type the highlighted letter, and the keyboard takes every Enter key the same
        way, so Enter taps its action key (Next, Go, Search) instead, like Enter on a phone.
        Fire TV's own search grid is no keyboard: OK."""
        r = await self.ime_state()
        if r.get("up") and r.get("w") and "x" in r:
            k = self.w / r["w"]   # screen pixels -> video pixels
            x, y = r["x"] * k, r["y"] * k
            self.touch(TOUCH_DOWN, x, y)
            await asyncio.sleep(0.05)
            self.touch(TOUCH_UP, x, y)
            log("Enter: tapped the TV keyboard's action key")
            return
        if r.get("up"):
            log("Enter: the TV keyboard is up but has no action key I know; pressing OK")
        self.key(KC_CENTER)

    async def uninstall(self, pkg):
        """Remove an app the user installed, with its data. Built-in apps are refused (removing
        those is how a TV breaks), and so is anything in KEEP_APPS (Tailscale, Aurora, the Appstore)."""
        name = self.app_label(pkg)
        if pkg in KEEP_APPS:
            self.say(f"{name} is protected: {KEEP_APPS[pkg]}")
            return
        if pkg not in self.user_pkgs:
            self.say(f"{name} is built into the TV and can't be uninstalled here")
            return
        self.say(f"Uninstalling {name}...")
        _, out = await self.adb.run("uninstall", pkg, timeout=60)
        if "Success" not in out:
            why = re.search(r"Failure \[([^\]]+)\]", out)
            log("uninstall failed:", pkg, out.strip()[-160:])
            self.say(f"Couldn't uninstall {name}" + (f" ({why.group(1)})" if why else ""))
            return
        log("uninstalled", pkg)
        self.user_pkgs.discard(pkg)
        self.set_installed(self.installed - {pkg})
        self.all_apps = [a for a in self.all_apps or [] if a["p"] != pkg]
        self.hub.broadcast_json({"t": "allapps", "apps": self.all_apps})
        self.say(f"Uninstalled {name}")

    async def reboot(self):
        log("restarting the TV (asked from the page)")
        self.say("Restarting the TV: it will be back in about a minute")
        try:
            await self.adb.run("reboot", timeout=15)
        except asyncio.TimeoutError:
            pass  # it went down before adb answered

    async def screenshot(self):
        """Full-resolution PNG of the TV screen (protected video shows black)."""
        p = await asyncio.create_subprocess_exec(
            self.adb.adb, "-s", self.adb.serial, "exec-out", "screencap -p",
            stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE)
        try:
            # A detailed picture is a 5 MB PNG: about 30 s over a slow Tailscale link.
            out, err = await asyncio.wait_for(p.communicate(), 60)
        except asyncio.TimeoutError:
            p.kill()
            await p.wait()
            raise RuntimeError("the TV took over a minute to send the picture") from None
        if not out.startswith(b"\x89PNG"):
            raise RuntimeError((err or out)[:160].decode("utf-8", "replace").strip() or "no picture")
        return out

    # ---- control messages

    def send_ctrl(self, data):
        if self.ctrl_writer is not None:
            self.ctrl_writer.write(data)

    def key(self, code, repeat=0):
        self.send_ctrl(struct.pack(">BBiii", MSG_KEY, KEY_DOWN, code, repeat, 0))
        self.send_ctrl(struct.pack(">BBiii", MSG_KEY, KEY_UP, code, 0, 0))

    async def hold_key(self, code, secs):
        """Long press: key down, repeats (that is how Android sees a held key), key up."""
        self.send_ctrl(struct.pack(">BBiii", MSG_KEY, KEY_DOWN, code, 0, 0))
        end, n = time.monotonic() + secs, 0
        try:
            await asyncio.sleep(min(secs, 0.4))
            while time.monotonic() < end:
                n += 1
                self.send_ctrl(struct.pack(">BBiii", MSG_KEY, KEY_DOWN, code, n, 0))
                await asyncio.sleep(0.05)
        finally:
            self.send_ctrl(struct.pack(">BBiii", MSG_KEY, KEY_UP, code, 0, 0))

    def text(self, s):
        if self.fg_pkg == LAUNCHER_PKG and self.reader.available:
            self.grid_type(s[:GRID_LIMIT])
            return
        self.inject_text(s)

    def inject_text(self, s):
        """Type into the box that has the focus. scrcpy types with the TV's keyboard map, which has
        only Latin letters; anything else (Cyrillic, emoji) the helper puts into the box (put_text)."""
        if all(has_key(c) for c in s):
            for i in range(0, len(s), TEXT_CHUNK):
                b = s[i:i + TEXT_CHUNK].encode("utf-8")
                self.send_ctrl(struct.pack(">BI", MSG_TEXT, len(b)) + b)
            return
        self.take_turn(self.put_text(s), "put text")

    async def put_text(self, s):
        """Add text to the box through accessibility. (Pasting it from the TV's clipboard doesn't
        work: the TV's on-screen keyboard ignores the Paste key.)"""
        done = 0
        if self.reader.available:
            try:
                b64 = base64.b64encode(s.encode("utf-8", "ignore")).decode()
                done = (await self.reader.ask("put " + b64, "put")).get("put")
            except Exception as e:  # noqa: BLE001
                log("could not put text into the box:", repr(e))
        if not done:
            self.say("This box takes only Latin letters from here")

    def touch(self, action, x, y, pointer=POINTER_FINGER):
        # The control program has no picture, so it takes positions on the screen itself.
        x, y = self.clamp(x, y)
        pressure = 0 if action == TOUCH_UP else 0xFFFF
        self.send_ctrl(struct.pack(">BBqiiHHHii", MSG_TOUCH, action, pointer, x * SCREEN_W // self.w,
                                   y * SCREEN_H // self.h, SCREEN_W, SCREEN_H, pressure, 0, 0))

    def start_app(self, pkg):
        b = pkg.encode("utf-8")[:255]
        self.send_ctrl(struct.pack(">BB", MSG_START_APP, len(b)) + b)

    def reset_video(self, why=""):
        """Restart the TV's encoder, for a key frame. Several pages, or one that is still opening,
        may ask at once: not again while the last one asked for (or a new picture's first) is due."""
        now = time.monotonic()
        go = self.video_ctrl is not None and now - self.key_asked >= KEY_WAIT
        note("reset", why=why, done=go)
        if go:
            self.key_asked = now
            self.video_ctrl.write(bytes([MSG_RESET_VIDEO]))

    def clamp(self, x, y):
        return (max(0, min(self.w - 1, int(x))), max(0, min(self.h - 1, int(y))))

    # ---- wheel

    def wheel(self, x, y, dx, dy, k=1.0):
        if self.mode() == "touch":
            self.wheel_drag(x, y, -dx * k, -dy * k)
            return
        now = time.monotonic()
        step = 90.0
        if now - self.last_wheel_event > 0.5:
            self.wheel_acc = [0.0, 0.0]  # a new gesture: forget what was left from the last one
        self.last_wheel_event = now
        # Cap the backlog at two steps so a hard flick doesn't keep pressing arrows afterwards.
        cap = 2 * step
        self.wheel_acc = [max(-cap, min(cap, self.wheel_acc[0] + dx)),
                          max(-cap, min(cap, self.wheel_acc[1] + dy))]
        if now - self.last_wheel_key < 0.12:
            return
        ax, ay = self.wheel_acc
        if abs(ay) >= step and abs(ay) >= abs(ax):
            self.wheel_code = KC_DOWN if ay > 0 else KC_UP
            self.key(self.wheel_code)
            self.wheel_acc = [0.0, ay - step * (1 if ay > 0 else -1)]
            self.last_wheel_key = now
        elif abs(ax) >= step:
            self.wheel_code = KC_RIGHT if ax > 0 else KC_LEFT
            self.key(self.wheel_code)
            self.wheel_acc = [ax - step * (1 if ax > 0 else -1), 0.0]
            self.last_wheel_key = now

    def wheel_drag(self, x, y, dx, dy):
        """A two-finger scroll in a touch app moves a finger, like on a phone: it starts where
        the pointer is, follows the fingers and lifts 0.12 s after they stop. Plain scroll
        events reach lists but not gestures such as a launcher's swipe up for its app drawer."""
        if self.wheel_lift:
            self.wheel_lift.cancel()
        f = self.wheel_finger
        if f is None:
            f = self.wheel_finger = list(self.clamp(x, y))
            self.touch(TOUCH_DOWN, *f, WHEEL_FINGER)
        nx, ny = f[0] + dx, f[1] + dy
        if not (0 <= nx < self.w and 0 <= ny < self.h):
            # At the edge of the screen: lift and carry on from the pointer, as a thumb would.
            self.touch(TOUCH_UP, *self.clamp(nx, ny), WHEEL_FINGER)
            f = self.wheel_finger = list(self.clamp(x, y))
            self.touch(TOUCH_DOWN, *f, WHEEL_FINGER)
            nx, ny = f[0] + dx, f[1] + dy
        f[0], f[1] = self.clamp(nx, ny)
        self.touch(TOUCH_MOVE, *f, WHEEL_FINGER)

        def lift():
            if self.wheel_finger:
                self.touch(TOUCH_UP, *self.wheel_finger, WHEEL_FINGER)
            self.wheel_finger = self.wheel_lift = None
        self.wheel_lift = asyncio.get_running_loop().call_later(0.12, lift)

    # ---- clicks

    def click(self, x, y):
        if self.mode() == "touch":
            self.touch(TOUCH_DOWN, x, y)
            self.touch(TOUCH_UP, x, y)
            return
        if self.nav_task and not self.nav_task.done():
            self.nav_task.cancel()
        self.nav_task = spawn(self.dpad_click(x, y), "click")

    async def dump_ui(self):
        """The screen as it is now: (package, items). ScreenUnreadable if it can't be read."""
        pkg = nodes = None
        width = 0
        if self.reader.available:
            try:
                pkg, nodes, width = await self.reader.read()
            except Exception as e:  # noqa: BLE001
                if unreadable(e):
                    raise ScreenUnreadable(str(e)) from None
                log("fast reader failed, using uiautomator dump:", repr(e))
        if nodes is None:
            _, out = await self.adb.shell(UI_DUMP_CMD, timeout=15)
            pkg, nodes, width = parse_ui(out)
            if pkg is None:
                raise ScreenUnreadable("no screen dump")
        scale = (self.w / width) if width else 1.0
        if abs(scale - 1.0) > 0.01:
            for n in nodes:
                n.r = tuple(int(v * scale) for v in n.r)
        return pkg, nodes

    @staticmethod
    def pick_target(nodes, x, y):
        inside = [n for n in nodes if n.contains(x, y)]
        if inside:
            return min(inside, key=lambda n: (n.r[2] - n.r[0]) * (n.r[3] - n.r[1]))
        near = [(abs(n.cx - x) + abs(n.cy - y), n) for n in nodes]
        near = [t for t in near if t[0] < 120]
        return min(near, key=lambda t: t[0])[1] if near else None

    async def settle_focus(self, moved_from=None, timeout=1.5):
        """Poll the screen until the highlight shows up and stops moving.

        Fire OS briefly reports no highlight while it animates a move, and rows
        slide after a move, so wait for two matching reads in a row. If
        `moved_from` is given, also wait until the highlight has left it (or time out).
        """
        deadline = time.monotonic() + timeout
        last = None
        while True:
            _, nodes = await self.dump_ui()
            f = focused_of(nodes)
            stable = f is not None and same_spot(f, last, tol=6)
            left_start = moved_from is None or not same_spot(f, moved_from)
            if (stable and left_start) or time.monotonic() > deadline:
                return nodes, f
            last = f
            await asyncio.sleep(0.06)

    async def dpad_click(self, x, y, press=True):
        """Move the highlight onto the item at (x, y) and press OK (only the move without press).
        Returns False if the screen couldn't be read: then nothing (more) is pressed."""
        try:
            await self.steer_click(x, y, press)
        except ScreenUnreadable:
            self.say(UNREADABLE)
            return False
        return True

    async def steer_click(self, x, y, press):
        say = self.say
        # Preferred: the accessibility way (what Switch Access / Voice Access do).
        # Move the highlight straight onto the item, then click it; ~0.1 s, any button.
        if self.reader.available:
            try:
                res = await self.reader.click(x, y, self.w, press)
            except Exception as e:  # noqa: BLE001
                if unreadable(e):
                    raise ScreenUnreadable(str(e)) from None
                log("accessibility click failed, using arrow keys:", repr(e))
                res = None
            if res and res.get("found"):
                name = res.get("label") or "that item"
                if res.get("click"):
                    say(f"Opening {name}")
                    return
                if res.get("focus"):
                    if not press:
                        say(f"Highlighted {name}")
                        return
                    await asyncio.sleep(0.12)  # let the highlight land before OK
                    say(f"Opening {name}")
                    self.key(KC_CENTER)
                    return
                # Found but it refused both actions: steer there with arrows below.
        # Fallback: plan an arrow-key route like Android's FocusFinder would.
        _, nodes = await self.dump_ui()
        target = self.pick_target(nodes, x, y)
        if target is None:
            say("Nothing selectable there")
            return
        name = target.label or "that item"
        focused = focused_of(nodes)
        if focused is None:
            nodes, focused = await self.settle_focus(timeout=0.4)
        for _round in range(6):
            if same_spot(focused, target):
                if not press:
                    say(f"Highlighted {name}")
                    return
                say(f"Opening {name}")
                self.key(KC_CENTER)
                return
            if focused is None:
                # No highlight known yet: one press toward the target wakes it up.
                dx, dy = target.cx - self.w / 2, target.cy - self.h / 2
                keys = [("right" if dx > 0 else "left") if abs(dx) > abs(dy) else ("down" if dy > 0 else "up")]
            else:
                keys = plan_keys(nodes, focused, target)
                if keys is None:
                    say(f"Can't find a D-pad route to {name}")
                    return
            say(f"Moving to {name}")
            for k in keys:
                self.key(DIR_KEYS[k])
                await asyncio.sleep(0.09)
            nodes, new_focus = await self.settle_focus(moved_from=focused)
            same = [n for n in nodes if n.same_item(target)]
            if same:  # the item may have scrolled; follow it
                target = min(same, key=lambda n: abs(n.cx - target.cx) + abs(n.cy - target.cy))
            else:
                again = self.pick_target(nodes, x, y)
                if again is None:
                    say(f"Lost track of {name}")
                    return
                target = again
            focused = new_focus
        say(f"Couldn't reach {name}; use the arrows")


def has_key(c):
    """Can scrcpy type this character? ASCII, and Latin letters with one of its accents."""
    d = unicodedata.normalize("NFD", c)
    return c.isascii() or len(d) == 2 and d[0].isascii() and d[1] in "\u0300\u0301\u0302\u0303\u0308"


def wifi_channel(mhz):
    """Wi-Fi channel number from a frequency in MHz (2.4, 5 and 6 GHz bands); None if unknown."""
    if not mhz:
        return None
    if mhz == 2484:
        return 14
    if 2412 <= mhz < 2484:
        return (mhz - 2407) // 5
    if 5000 <= mhz < 5925:
        return (mhz - 5000) // 5
    if 5955 <= mhz <= 7115:
        return (mhz - 5950) // 5
    return None


def avc_codec_string(config):
    """avc1.PPCCLL from the SPS inside an Annex B config packet."""
    for m in re.finditer(rb"\x00\x00\x01", config):
        i = m.end()
        if i + 3 < len(config) and (config[i] & 0x1F) == 7:
            return "avc1." + config[i + 1:i + 4].hex()
    return "avc1.42e01f"


# ------------------------------------------------------------ web + websockets

def parse_health(out):
    """Wi-Fi, storage, memory and uptime from the shell command in load_health."""
    h = {}
    if (m := re.search(r'SSID: "([^"]*)"', out)) and (r := re.search(r"RSSI: (-?\d+)", out)):
        f = re.search(r"Frequency: (\d+)MHz", out)
        sp = re.search(r"Link speed: (\d+)Mbps", out)
        h["wifi"] = {"ssid": m.group(1), "rssi": int(r.group(1)),
                     "ghz": round(int(f.group(1)) / 1000, 1) if f else None,
                     "mbps": int(sp.group(1)) if sp else None}
    for line in out.splitlines():
        f = line.split()
        if len(f) >= 6 and f[1].isdigit() and f[3].isdigit() and f[4].endswith("%"):
            h["storage"] = {"total": int(f[1]) * 1024, "free": int(f[3]) * 1024}
    mem = dict(re.findall(r"^(MemTotal|MemAvailable):\s+(\d+) kB", out, re.M))
    if len(mem) == 2:
        h["memory"] = {"total": int(mem["MemTotal"]) * 1024, "free": int(mem["MemAvailable"]) * 1024}
    if m := re.search(r"^(\d+(?:\.\d+)?) \d+(?:\.\d+)?$", out, re.M):
        h["uptime"] = int(float(m.group(1)))
    return h


# What the journal keeps of FtvrVideo's figures: the TV's load and ours (%), memory, heat; frames the
# screen offered and we took; ms a frame waited, was copied, encoded and sent.
TV_STATS = ("busy", "ours", "avail", "temp", "hot", "offered", "taken", "wait", "copy", "encode", "send")


class PicSum:
    """The picture's frames, summed up for the journal. moving: seconds in which frames came less
    than PAUSE s apart, as a still screen sends none and would make the rate look low."""
    PAUSE = 0.4

    def __init__(self, now):
        self.since, self.last = now, None
        self.frames, self.moves, self.bytes, self.moving, self.late, self.worst = 0, 0, 0, 0.0, 0.0, 0.0

    def frame(self, now, size, behind):
        if self.last is not None and now - self.last < self.PAUSE:
            self.moving += now - self.last
            self.moves += 1
        self.last = now
        self.frames, self.bytes = self.frames + 1, self.bytes + size
        self.late, self.worst = self.late + behind, max(self.worst, behind)

    def sums(self, now):
        return {"frames": self.frames, "s": round(now - self.since, 1), "kb": self.bytes // 1024, "behind": round(self.worst, 2),
                "late": round(self.late / max(1, self.frames), 3), "moves": self.moves, "moving": round(self.moving, 1)}


class LagGuard:
    """How far behind the picture is: each frame's arrival time minus its capture time (pts, µs
    from the encoder's start), compared with the smallest such gap since the encoder (re)started
    (which holds the clocks' offset and the network's own delay). frame() returns the delay in
    seconds when the encoder should be restarted, else 0."""

    def __init__(self, limit=None, gap=None):
        self.limit = LAG_LIMIT if limit is None else limit
        self.gap = LAG_RESET_GAP if gap is None else gap
        self.base = None
        self.wait = self.gap   # until the next restart: doubles while the encoder doesn't act on them
        self.last_reset = -1e9
        self.behind = 0.0     # the last frame's

    def restart(self):
        self.base = None   # a new encoder: a new pts origin
        self.wait = self.gap

    def frame(self, pts, now):
        d = now - pts / 1e6
        if self.base is None or d < self.base:
            self.base, self.behind = d, 0.0
            return 0
        behind = self.behind = d - self.base
        if behind > self.limit and now - self.last_reset >= self.wait:
            self.last_reset, self.wait = now, min(self.wait * 2, LAG_GAP_MAX)
            return behind
        return 0


# What the TV's display service (SurfaceFlinger) says of layers a mirror shows as black.
BLANK_CMD = ("dumpsys SurfaceFlinger | grep -oE 'hasProtectedContent=true|isSecure=true geom"
             "|sideband stream=0x0*[1-9a-f]' | sort -u")


def blank_reason(pkg, out):
    """Why the picture is black: "hdmi", "airplay", "protected" (the app forbids copies), "direct"
    (other video sent past Android to the screen), or "" when nothing says so."""
    if pkg == HDMI_PKG:
        return "hdmi"
    past = "sideband" in out
    locked = "hasProtectedContent" in out or "isSecure" in out
    if "airplay" in pkg.lower() and (past or locked):
        return "airplay"
    return "protected" if locked else "direct" if past else ""


TV_ROUTINE_RE = re.compile(r"INFO: (Device: |Video capture reset|Starting app )")
HDMI_HW_RE = re.compile(r"TvInputHardwareInfo \{id=(\d+), type=9,[^}]*?hdmi_port=(\d+)"
                        r"[^}]*?cable_connection_status=(\d+)")


def hdmi_now(out):
    """From `dumpsys tv_input`: the HDMI input in use, as (name, plugged in), or None."""
    ports = {hw: (f"HDMI {port}", cable != "2") for hw, port, cable in HDMI_HW_RE.findall(out)}
    used = re.findall(r"^\s*inputId: \S+/HW(\d+)\s*$", out.partition("sessionStateMap:")[2], re.M)
    return next((ports[hw] for hw in used if hw in ports), None)


# Every process's processor time, twice a second apart: what keeps the TV busy.
LOAD_CMD = ("for i in 1 2; do head -1 /proc/stat; cat /proc/[0-9]*/stat 2>/dev/null | sed 's/^/P /'; "
            "[ $i = 1 ] && sleep 1; done; echo L $(cat /proc/loadavg); grep MemAvailable /proc/meminfo")


def parse_load(out):
    """Output of LOAD_CMD -> {"busy": % of all cores, "top": [[name, % of one core]], "load", "free" MB}."""
    looks, d = [], {}
    for line in out.splitlines():
        f = line.split()
        if line.startswith("cpu "):
            looks.append(([int(x) for x in f[1:9]], {}))
        elif m := re.match(r"P (\d+) \((.*)\) (.*)", line):
            rest = m.group(3).split()
            if looks and len(rest) > 12:
                looks[-1][1][m.group(1), m.group(2)] = int(rest[11]) + int(rest[12])
        elif line.startswith("L ") and len(f) > 1:
            d["load"] = float(f[1])
        elif line.startswith("MemAvailable") and len(f) > 1:
            d["free"] = int(f[1]) // 1024
    if len(looks) == 2:
        (a, pa), (b, pb) = looks
        ticks = [y - x for x, y in zip(a, b)]
        total = sum(ticks) or 1
        d["busy"] = round(100 * (1 - (ticks[3] + ticks[4]) / total))
        used = sorted(((n - pa.get(k, n), k[1]) for k, n in pb.items()), reverse=True)[:6]
        d["top"] = [[name, round(400 * n / total)] for n, name in used if n]
    return d


def health_from_helper(d):
    """The helper's "health" answer, in parse_health's form."""
    h = {}
    if d.get("ssid") is not None and d.get("rssi") is not None:
        h["wifi"] = {"ssid": d["ssid"], "rssi": d["rssi"],
                     "ghz": round(d["freq"] / 1000, 1) if d.get("freq") else None, "mbps": d.get("mbps")}
    if d.get("disktotal"):
        h["storage"] = {"total": d["disktotal"], "free": d.get("diskfree", 0)}
    if d.get("memtotal"):
        h["memory"] = {"total": d["memtotal"] * 1024, "free": d.get("memavail", 0) * 1024}
    if d.get("up") is not None:
        h["uptime"] = d["up"]
    return h


# The Info tab: what the TV says about itself. Read-only commands, one adb call.
INFO_PARTS = [
    ("props", "getprop"), ("kernel", "uname -r"), ("cores", "nproc"),
    ("mem", "grep MemTotal /proc/meminfo"), ("wm", "wm size; wm density"),
    ("name", "settings get global device_name"),
    ("dns", "settings get global private_dns_mode; settings get global private_dns_specifier"),
    ("gles", "dumpsys SurfaceFlinger | grep -m1 'GLES:'"),
    ("hdr", "dumpsys display | grep -m1 -oE 'HdrCapabilities[{][^}]*[}]'"),
    ("mode", "dumpsys display | grep -m1 -oE 'width=[0-9]+, height=[0-9]+, fps=[0-9.]+'"),
    ("ip", "ip -o addr"), ("mac", "cat /sys/class/net/wlan0/address"),
    ("bt", "dumpsys bluetooth_manager | sed -n '/Bonded devices:/,/^ *$/p'"),
    ("temp", "dumpsys thermalservice | sed -n '/Current temperatures from HAL/,/^ *$/p'"),
    ("wifi", "dumpsys wifi | grep -m1 mWifiInfo"),
    ("pkgs", "pm list packages | wc -l; pm list packages -3 | wc -l; pm list packages -d | wc -l"),
    ("global", "settings list global"), ("secure", "settings list secure"), ("system", "settings list system"),
    ("date", "date"),
]
# What doesn't change (model, build, hardware, properties: 4.2 s to read, mostly the two dumpsys)
# is kept in .tvinfo.json and read again only by the TV tab's Update button, or when another TV
# answers. The rest (network, Bluetooth, temperature, app counts, settings, clock: 1.3 s) is read
# each time the tab opens.
INFO_FIXED = {"props", "kernel", "cores", "mem", "wm", "name", "gles", "hdr", "mode", "mac"}
INFO_FIXED_CMD = "; ".join(f"echo @@{k}; ({c}) 2>/dev/null" for k, c in INFO_PARTS if k in INFO_FIXED)
INFO_LIVE_CMD = "; ".join(f"echo @@{k}; ({c}) 2>/dev/null" for k, c in INFO_PARTS if k not in INFO_FIXED)
INFO_LIVE_CMD += "; echo @@serial; getprop ro.serialno"   # which TV answered
# Every property and setting as they are now (0.35 s): what All settings shows, and compares
# with the time before for Changed.
RAW_CMD = ("echo @@props; getprop; for t in global secure system; do echo @@$t; settings list $t; done; echo @@end")
INFO_CACHE_FILE = os.path.join(HERE, ".tvinfo.json")
HDR_TYPES = {"1": "Dolby Vision", "2": "HDR10", "3": "HLG", "4": "HDR10+"}


def info_part(out, key):
    """One part (@@key) of an info command's output, stripped."""
    m = re.search(rf"^@@{key}\n(.*?)(?=^@@|\Z)", out, re.M | re.S)
    return m.group(1).strip() if m else ""


def split_info(out):
    """Output of INFO_FIXED_CMD + INFO_LIVE_CMD, split into (fixed part, live part)."""
    fixed, live, cur = [], [], None
    for line in out.splitlines():
        if line.startswith("@@"):
            cur = fixed if line[2:].strip() in INFO_FIXED else live
        (cur if cur is not None else live).append(line)
    return "\n".join(fixed), "\n".join(live)


def load_json_file(path):
    try:
        with open(path) as f:
            d = json.load(f)
        return d if isinstance(d, dict) else None
    except (OSError, ValueError):
        return None


def save_json_file(path, d):
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)   # (the TV's serial number is in one)
        with os.fdopen(fd, "w") as f:
            os.fchmod(fd, 0o600)
            json.dump(d, f)
    except OSError:
        pass


def load_info_cache():
    d = load_json_file(INFO_CACHE_FILE)
    return d if d and isinstance(d.get("out"), str) and isinstance(d.get("at"), int) else None


def save_info_cache(d):
    save_json_file(INFO_CACHE_FILE, d)


def short_date(s):
    """'Sun Sep 6 19:27:13 CST 2026' (as `date` prints it) -> 'Sep 6, 2026'; else s as it is."""
    m = re.match(r"\w{3} (\w{3}) +(\d{1,2}) [\d:]+ (?:\S+ )?(\d{4})$", s.strip())
    return f"{m.group(1)} {m.group(2)}, {m.group(3)}" if m else s


def date_words(s):
    """'2025-12-05' -> 'Dec 5, 2025'; else s as it is."""
    try:
        t = time.strptime(s, "%Y-%m-%d")
    except ValueError:
        return s
    return f"{time.strftime('%b', t)} {t.tm_mday}, {t.tm_year}"


def clock_words(s):
    """'Tue Dec 22 09:57:50 PST 2026' -> 'Tue Dec 22, 9:57 AM'; else s as it is."""
    m = re.match(r"(\w{3} \w{3}) +(\d{1,2}) (\d\d):(\d\d):\d\d ", s)
    if not m:
        return s
    h = int(m.group(3))
    return f"{m.group(1)} {m.group(2)}, {h % 12 or 12}:{m.group(4)} {'AM' if h < 12 else 'PM'}"


def parse_info(out):
    """Output of INFO_CMD -> {"sections": [{"title", "rows": [[name, value]]}], "raw": [[source, key, value]]}."""
    parts, cur = {}, None
    for line in out.splitlines():
        if line.startswith("@@"):
            cur = line[2:].strip()
            parts[cur] = []
        elif cur:
            parts[cur].append(line)
    g = lambda k: "\n".join(parts.get(k, [])).strip()  # noqa: E731
    props = {}
    for line in parts.get("props", []):
        if m := re.match(r"\[(.*?)\]: \[(.*)\]$", line):
            props[m.group(1)] = m.group(2)
    p = lambda k: props.get(k, "").strip()  # noqa: E731
    sections = []

    def sect(title, rows, summary=""):
        # A row is (name, value) or (name, value, longer value the page shows on a click).
        # The summary stands next to the title while the page has the section folded.
        rows = [[r[0], str(r[1]), *r[2:]] for r in rows if r[1]]
        if rows:
            sections.append({"title": title, "rows": rows, "sum": summary})

    brand = p("ro.build.fingerprint").split("/")[0]
    maker = p("ro.product.manufacturer")
    sect("TV", [
        ("Name", g("name")),
        ("Model", p("ro.product.model")),
        ("Made by", f"{brand}, for {maker}" if brand and maker and brand != maker else maker),
        ("TCL model code", p("ro.oem.key1")),
        ("Serial number", p("ro.serialno")),
    ], p("ro.product.model"))
    trom = " ".join(x for x in (p("ro.build.version.trom.codename").title(), p("ro.build.version.trom.release")) if x)
    android = p("ro.build.version.release")
    patch = date_words(p("ro.build.version.security_patch"))
    software = [
        ("Android", f"{p('ro.build.version.release')} (API {p('ro.build.version.sdk')})" if p("ro.build.version.release") else ""),
        ("Firmware", p("ro.software.version_id")),
        ("Build", p("ro.build.version.incremental")),
        ("TCL platform", trom),
        ("Security patch", patch),
        ("Built", short_date(p("ro.build.date")), p("ro.build.date")),
        ("Kernel", g("kernel")),
    ]
    soc = " ".join(x for x in (p("ro.soc.manufacturer").title(), p("ro.soc.model").upper()) if x)
    hw = p("ro.hardware")
    gl = re.search(r"GLES: ([^,]+), ([^,]+), (OpenGL ES [\d.]+)", g("gles"))
    mode = re.search(r"width=(\d+), height=(\d+), fps=([\d.]+)", g("mode"))
    ui = re.search(r"Override size: (\d+)x(\d+)", g("wm")) or re.search(r"Physical size: (\d+)x(\d+)", g("wm"))
    dens = re.search(r"(?:Override|Physical) density: (\d+)", g("wm"))
    hdr = re.search(r"mSupportedHdrTypes=\[([^\]]*)\]", g("hdr"))
    temp = re.search(r"mValue=([\d.]+), mType=0", g("temp"))
    hdr = [HDR_TYPES.get(t.strip(), t.strip()) for t in hdr.group(1).split(",") if t.strip()] if hdr else []
    size = {"3840": "4K", "1920": "1080p", "7680": "8K"}.get(mode.group(1), f"{mode.group(1)} × {mode.group(2)}") if mode else ""
    heat = f"{float(temp.group(1)):.0f} °C" if temp else ""
    sect("Screen", [
        ("Resolution", f"{mode.group(1)} × {mode.group(2)} at {round(float(mode.group(3)))} Hz" if mode else ""),
        ("HDR", ", ".join(hdr)),
        ("Menus drawn at", f"{ui.group(1)} × {ui.group(2)}" + (f", density {dens.group(1)}" if dens else "") if ui else ""),
    ], ", ".join(x for x in (size, hdr[0] if hdr else "") if x))
    sect("Software", software, ", ".join(x for x in (android and f"Android {android}", patch and f"patched {patch}") if x))
    sect("Hardware", [   # (memory and storage are in Status)
        ("Chip", f"{soc} ({hw})" if soc and hw else soc or hw),
        ("Processor", f"{g('cores')} cores, {p('ro.product.cpu.abi')}" if g("cores") else ""),
        ("Graphics", f"{gl.group(1)} {gl.group(2)}, {gl.group(3)}" if gl else ""),
        ("Temperature", heat),
    ], ", ".join(x for x in (soc or hw, heat) if x))
    v4 = re.findall(r"^\d+: (\S+)\s+inet (\d+\.\d+\.\d+\.\d+)/", g("ip"), re.M)
    v6 = [a for a in re.findall(r"^\d+: wlan0\s+inet6 ([0-9a-f:]+)/\d+ scope global(?! .*deprecated)", g("ip"), re.M)]
    dns_mode, _, dns_host = g("dns").partition("\n")
    dns = {"off": "Off", "opportunistic": "Automatic", "hostname": dns_host.strip()}.get(dns_mode.strip(), dns_mode.strip())
    if dns_mode.strip() != "hostname" and dns_host.strip() not in ("", "null"):
        dns += f" ({dns_host.strip()} saved, not in use)"
    home = next((a for i, a in v4 if i.startswith(("wlan", "eth"))), "")
    tail = next((a for i, a in v4 if i.startswith("tun") and a.startswith("100.")), "")
    sect("Network", [   # (the Wi-Fi's name, signal and speed are in Status)
        ("Address", home),
        ("Tailscale address", tail),
        ("IPv6", v6[0] if v6 else ""),
        ("Hardware address", g("mac")),
        ("Private DNS", dns),
    ], ", ".join(x for x in ("Connected" if home else "", "Tailscale on" if tail else "") if x))
    paired = re.findall(r"^\s*([0-9A-F:]{17}) \[\s*(\w+)\s*\] (.*)$", g("bt"), re.M)
    sect("Bluetooth", [("Paired", f"{name.strip() or 'Unnamed'} ({kind}, {mac})") for mac, kind, name in paired]
         or [("Paired", "Nothing paired")], f"{len(paired)} paired" if paired else "Nothing paired")
    counts = [int(x) for x in re.findall(r"^\s*(\d+)\s*$", g("pkgs"), re.M)]
    zone = p("persist.sys.timezone")
    city = zone.rsplit("/", 1)[-1].replace("_", " ")
    if len(counts) == 3:
        total, mine, off = counts
        sect("Apps", [("You installed", mine), ("Built in", total - mine), ("Turned off", off)], f"{mine} you installed")
    sect("Region", [("Time zone", city, zone), ("Language", p("persist.sys.locale")),
                    ("TV clock", clock_words(g("date")), g("date"))], city)
    return {"sections": sections, "raw": raw_settings(props, parts)}


def raw_settings(props, parts):
    """Every property and setting: [[source, key, value]]."""
    raw = [["property", k, v] for k, v in sorted(props.items())]
    for src in ("global", "secure", "system"):
        for line in parts.get(src, []):
            k, sep, v = line.partition("=")
            if sep and k.strip():
                raw.append([f"settings {src}", k.strip(), v])
    return raw


def parse_raw(out):
    """Output of RAW_CMD -> raw_settings; [] if it is incomplete (the TV dropped off)."""
    parts = {k: info_part(out, k).splitlines() for k in ("props", "global", "secure", "system")}
    props = dict(m.groups() for m in (re.match(r"\[(.*?)\]: \[(.*)\]$", x) for x in parts["props"]) if m)
    return raw_settings(props, parts) if props and all(parts.values()) and "@@end" in out else []


# ----------------------------------------------------------------------- scripts
# A small language for driving the TV: one command per line (or separated by ";").
# Each command goes through the same messages the page's buttons send (Web.on_message),
# so a script does exactly what clicking the remote would. The screen reader lets
# scripts find things by their text and wait for them. Coordinates are 1920 x 1080.

SCRIPT_HELP = """\
Keys        up down left right ok back home menu    (add a count: down 3)
            play rewind forward mute vol+ vol- ch+ ch- settings livetv
            input power sleep wake delete space enter
            other names: select (ok), pause (play), backspace (delete),
            rew, ff, volup, voldown, chup, chdown;  press KEY works too
enter                 Next on the TV's keyboard while it is up, else OK
hold KEY [TIME]       long press, up to 10s (default 1s): hold ok
type "TEXT"           type text (also on the Home screen's search)
open NAME             open an app by name: open youtube (also open settings)
click "TEXT" [TIME]   select what shows that text; waits for it (5s)
                      several: click "Skip" or "Not now"
highlight "TEXT" [TIME]   move the highlight there, without OK
scroll to "TEXT"      press down until it is on screen (also: scroll up to ...,
                      left, right); an error at the end of the list
try COMMAND           carry on if it fails: try click "Skip intro" 5s
run NAME              run a script saved in the app (ftv NAME works too)
click X Y             select the item at that point (1920 x 1080)
tap X Y               touch tap;  swipe X1 Y1 X2 Y2 [TIME]
search                open Fire TV search
wait TIME             wait 2, wait 1.5s, wait 300ms
wait until COND [TIME]    until it is true (default 10s)
                      also: wait for "TEXT", wait gone "TEXT"
if COND ... [else if COND ...] [else ...] end
repeat N ... end      repeat until COND ... end   (at most 100 rounds)
stop ["TEXT"]         end the script here
COND  "TEXT" on screen, focused "TEXT" highlighted, keyboard (the TV's
      keyboard is up), screen "NAME" (start of: Home, Settings, an app); not flips it;
      join them with and / or:  if "Sign in" or "Log in"
look                  list the text on screen (> marks the highlight)
screenshot [NAME]     save a picture to Downloads
sound tv | mac | both      input hdmi N      close      say "TEXT"
# starts a comment.  Example:  home; open youtube; click "Search" 15s
"""

SCRIPT_KEYS = {
    "up": 19, "down": 20, "left": 21, "right": 22, "ok": 23, "select": 23,
    "back": 4, "home": 3, "menu": 82, "play": 85, "pause": 85,
    "rewind": 89, "rew": 89, "forward": 90, "ff": 90, "mute": 164,
    "vol+": 24, "volup": 24, "vol-": 25, "voldown": 25, "ch+": 166, "chup": 166, "ch-": 167, "chdown": 167,
    "settings": 176, "livetv": 170, "power": 26, "sleep": 223, "wake": 224,
    "delete": 67, "backspace": 67, "enter": 66, "space": 62,
}
SCRIPT_SOUND = {"tv": "off", "mac": "mac", "both": "both"}
SCRIPT_MAX_STEPS = 5000          # a script stops after this many commands (runaway repeats)
SCRIPT_UNTIL_MAX = 100           # "repeat until" gives up (an error) after this many rounds
SCRIPT_FIND_WAIT = 5.0           # click / highlight wait this long for their text by default
SCRIPT_OPEN_WAIT = 10.0          # open: the app must be in front by then
SCRIPT_COND_WAIT = 10.0          # wait until: default limit
SCRIPT_KEY_GAP = 0.15            # between presses of one key command (the highlight has to move)
SCRIPT_SCROLL_MAX = 100          # scroll to: arrow presses before giving up
SCRIPT_SCROLL_WAIT = 0.6         # scroll to: how long one press may take to change the screen
SCRIPT_MAX_BYTES = 65536
SCRIPT_COMMANDS = ("hold", "press", "type", "open", "click", "tap", "highlight", "scroll", "swipe", "wait",
                   "repeat", "if", "else", "end", "try", "run", "stop", "look", "search", "close", "help",
                   "screenshot", "say", "sound", "input")
SCRIPT_TRY = ("clicktext", "highlight", "scroll", "waituntil", "open", "input")   # what `try` may go before
SCRIPTS_DIR = os.path.join(HERE, "scripts")   # scripts saved in the app: NAME.ftv (git-ignored)
SCRIPT_HIGHLIGHT_WAIT = 1.5      # highlight: how long the highlight may take to show where it went


class ScriptError(Exception):
    def __init__(self, line, msg, hint=""):
        super().__init__(f"line {line}: {msg}{hint}")
        self.line, self.msg, self.hint = line, msg, hint


class ScriptLimit(ScriptError):
    """Too many steps: ends the script even inside `try`."""


class ScriptStop(Exception):
    """`stop`: the script ends here, as if it had reached its last line."""


class ScriptText(str):
    """A word that was in quotes: always text, never a keyword (if "keyboard" looks for that word)."""


def script_name(name):
    """A saved script's name, tidied; ValueError says what is wrong with it."""
    name = unicodedata.normalize("NFC", " ".join(str(name).split()))
    if not name:
        raise ValueError("Give the script a name")
    if len(name) > 60:
        raise ValueError("That name is too long (60 characters at most)")
    if name.startswith(".") or re.search(r'[/\\:"\x00-\x1f]', name):
        raise ValueError('A name can\'t start with a dot or contain / \\ : "')
    return name


def saved_scripts():
    """Names of the saved scripts, A to Z."""
    try:
        names = [f[:-4] for f in os.listdir(SCRIPTS_DIR) if f.endswith(".ftv") and not f.startswith(".")]
    except OSError:
        return []
    return sorted((unicodedata.normalize("NFC", n) for n in names), key=str.casefold)


def saved_script(name):
    """The saved script with this name (upper or lower case): its exact name, or None."""
    want = unicodedata.normalize("NFC", script_norm(name))
    return next((n for n in saved_scripts() if script_norm(n) == want), None)


def read_script(name):
    with open(os.path.join(SCRIPTS_DIR, name + ".ftv"), encoding="utf-8", errors="replace") as f:
        return f.read()


def write_script(name, src):
    """Save a script; returns its name. An existing one with that name is replaced."""
    name = script_name(name)
    name = saved_script(name) or name
    if len(src.encode("utf-8")) > SCRIPT_MAX_BYTES:
        raise ValueError("Scripts are limited to 64 KB")
    os.makedirs(SCRIPTS_DIR, mode=0o700, exist_ok=True)
    tmp = os.path.join(SCRIPTS_DIR, ".saving")
    with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8") as f:
        f.write(src)
    os.replace(tmp, os.path.join(SCRIPTS_DIR, name + ".ftv"))   # never a half-written script
    return name


def script_shorthand(src):
    """`ftv bedtime`: a saved script's name on its own runs it. Real commands come first."""
    try:
        parse_script(src)
    except ScriptError:
        name = saved_script(src)
        if name:
            return f'run "{name}"'
    return src


def script_quote(text):
    """Text as a script writes it. Text holding both kinds of quotes is written in pieces."""
    if '"' not in text:
        return f'"{text}"'
    if "'" not in text:
        return f"'{text}'"
    return "".join(f"'{p}'" if p == '"' else f'"{p}"' for p in re.split(r'(")', text) if p)


def script_mean(word, names):
    """The name that word was probably meant to be, or None."""
    return next(iter(difflib.get_close_matches(word.lower(), names, 1, 0.7)), None)


def script_closest(wanted, texts, n=3):
    """What is on screen (or in a list) that looks most like the wanted text, for errors."""
    q, scored = script_norm(wanted), {}
    for t in texts:
        k = script_norm(t)
        if not k or k in scored:
            continue
        ratio = lambda a: difflib.SequenceMatcher(None, q, a).ratio()  # noqa: E731
        score = max([ratio(k[:200])] + [0.95 * ratio(w) for w in k.split()[:20]])
        if q in k:
            score = max(score, 0.9)
        if {w for w in q.split() if len(w) > 3} & set(k.split()):
            score = max(score, 0.7)
        scored[k] = (score, " ".join(t.split()))
    best = sorted((v for v in scored.values() if v[0] >= 0.6), key=lambda v: -v[0])[:n]
    return [t if len(t) <= 40 else t[:39] + "\u2026" for _, t in best]


def script_names(text):
    """A wanted text, or several (a tuple: click "Skip" or "Not now"), for messages."""
    return " or ".join(f'"{t}"' for t in ((text,) if isinstance(text, str) else text))


def script_time(s, line):
    """'2', '1.5s', '300ms' -> seconds."""
    m = re.fullmatch(r"(\d+(?:\.\d+)?)(ms|s)?", s.strip().lower())
    if not m:
        raise ScriptError(line, f'"{s}" is not a time (try 2, 1.5s or 300ms)')
    v = float(m.group(1)) / (1000 if m.group(2) == "ms" else 1)
    if v > 600:
        raise ScriptError(line, "waits are limited to 10 minutes")
    return v


def script_words(part):
    """One statement -> words. Quoted words come back as ScriptText."""
    words, cur, quoted, quote = [], None, False, None
    for ch in part:
        if quote:
            if ch == quote:
                quote = None
            else:
                cur += ch
        elif ch in "\"'":
            quote, quoted = ch, True
            cur = cur or ""
        elif ch.isspace():
            if cur is not None:
                words.append(ScriptText(cur) if quoted else cur)
            cur, quoted = None, False
        else:
            cur = (cur or "") + ch
    if cur is not None:
        words.append(ScriptText(cur) if quoted else cur)
    return words


def script_statements(src):
    """Split into (line number, words). Quotes keep spaces and ";" inside text."""
    out = []
    for no, raw in enumerate(src.splitlines(), 1):
        part, quote = "", None
        parts = []
        for ch in raw:
            if quote:
                part += ch
                if ch == quote:
                    quote = None
            elif ch in "\"'":
                part += ch
                quote = ch
            elif ch == "#":
                break
            elif ch == ";":
                parts.append(part)
                part = ""
            else:
                part += ch
        if quote:
            raise ScriptError(no, "a quote is not closed")
        parts.append(part)
        for p in parts:
            words = script_words(p)
            if words:
                out.append((no, words))
    return out


def script_kw(w, *names):
    """w is one of these keywords (and was not in quotes)."""
    return not isinstance(w, ScriptText) and w.lower() in names


def script_cond_src(cond):
    """A condition as a script would write it: not focused "About"."""
    if cond[0] in ("and", "or"):
        return f" {cond[0]} ".join(script_cond_src(c) for c in cond[1])
    neg, kind, text, focused = cond
    body = ("keyboard" if kind == "keyboard" else f'screen "{text}"' if kind == "screen"
            else ("focused " if focused else "") + f'"{text}"')
    return ("not " if neg else "") + body


def parse_script(src, _inside=(), _parsed=None):
    """Words -> a tree. Every mistake is found before anything runs.
      ("do", line, name, args)
      ("repeat", line, n, body)            ("until", line, cond, body)
      ("if", line, cond, body, else_body)  (else if: an "if" alone in else_body)
      ("try", line, node)                  ("run", line, name, body)
    A cond is ("and" | "or", [conds]) or (negate, kind, text, focused): kind "text" (focused: only the highlighted item),
    "keyboard" (the TV's keyboard is up) or "screen" (the app or screen in front)."""
    stmts = script_statements(src)
    pos = 0
    parsed = {} if _parsed is None else _parsed   # saved scripts already read, by name

    def num(s, line, what="a number"):
        try:
            return float(s)
        except ValueError:
            raise ScriptError(line, f'"{s}" should be {what}') from None

    def text_arg(w, line, example):
        if not w.strip():
            raise ScriptError(line, f"the text is empty: {example}")
        return str(w)

    def condition(line, a, lead):
        """One or more conditions joined by "and" / "or" ("and" binds tighter)  ->  (cond, rest)."""
        ors, ands = [], []
        while True:
            cond, a = one_condition(line, a, lead)
            if ors and not ands and cond[1] == "text" and not cond[3] and not cond[0]:
                # A plain text after "or": easily meant to share the word before it.
                neg, kind, text, focused = ors[-1][1][-1] if ors[-1][0] == "and" else ors[-1]
                if neg and kind != "keyboard":
                    raise ScriptError(line, '"not" covers only the text right after it: for neither, write '
                                            'not "A" and not "B"; otherwise put the plain one first')
                word = "focused" if focused else kind if kind == "screen" else ""
                if word:
                    raise ScriptError(line, f'write {word} again: {word} "{text}" or {word} "{cond[2]}" '
                                            f'(or, for any text on screen, put "{cond[2]}" first)')
            ands.append(cond)
            join = a[0].lower() if a and script_kw(a[0], "and", "or") else None
            if join != "and":
                ors.append(ands[0] if len(ands) == 1 else ("and", ands))
                ands = []
            if join is None:
                return (ors[0] if len(ors) == 1 else ("or", ors)), a
            a = a[1:]
            if not a:
                raise ScriptError(line, f'say what comes after "{join}": {lead} "Sign in" {join} "Log in"')

    def one_condition(line, a, lead):
        """[not] [focused] "TEXT" | [not] keyboard [up] | [not] screen "NAME"  ->  (cond, rest).
        lead is the command, for examples in errors: "if", "wait until", "repeat until"."""
        example = f'{lead} "Sign in"'
        a = list(a)
        neg = bool(a) and script_kw(a[0], "not")
        if neg:
            a = a[1:]
        if a and script_kw(a[0], "keyboard"):
            a = a[1:]
            if a and script_kw(a[0], "up"):
                a = a[1:]
            return (neg, "keyboard", "", False), a
        kind, focused = "text", False
        if a and script_kw(a[0], "screen"):
            kind, a = "screen", a[1:]
            example = f'{lead} screen "Settings"'
        elif a and script_kw(a[0], "focused", "highlighted"):
            focused, a = True, a[1:]
            example = f'{lead} focused "About"'
        if not a:
            raise ScriptError(line, f"say which text: {example}")
        return (neg, kind, text_arg(a[0], line, example), focused), a[1:]

    def text_and_time(line, a, default, example):
        """click "TEXT" [TIME]: a last word is the time if it has a unit (5s, 300ms), or if the text
        before it was in quotes (click "Sign in" 15)."""
        if len(a) >= 2 and not isinstance(a[-1], ScriptText) and re.fullmatch(r"\d+(\.\d+)?(ms|s)?", a[-1].lower()) \
                and (a[-1].lower().endswith("s")
                     or all(isinstance(w, ScriptText) or script_kw(w, "or") for w in a[:-1])):
            return texts_arg(a[:-1], line, example), script_time(a[-1], line)
        return texts_arg(a, line, example), default

    def texts_arg(a, line, example):
        """The text, or a tuple of them for "A" or "B". Only with quotes: click Trick or Treat is one text."""
        if not any(isinstance(w, ScriptText) for w in a):
            return text_arg(" ".join(a), line, example)
        if any(script_kw(w, "and") for w in a):
            raise ScriptError(line, f'one at a time: use a line for each ({example})')
        parts = [[]]
        for w in a:
            if script_kw(w, "or"):
                parts.append([])
            else:
                parts[-1].append(w)
        texts = tuple(text_arg(" ".join(p), line, example + (' or "Other"' if len(parts) > 1 else "")) for p in parts)
        return texts[0] if len(texts) == 1 else texts

    def rest_of_if(line, a):
        """After the word "if" (or "else if"): the condition, the body, and what follows it."""
        nonlocal pos
        cond, rest = condition(line, a, "if")
        if rest:
            raise ScriptError(line, 'put the text in quotes: if "Skip intro" ... end')
        body, end = block(("else", "end"))
        other = []
        if end == "else":
            at, w = stmts[pos]
            pos += 1
            if len(w) > 1 and script_kw(w[1], "if"):
                return ("if", line, cond, body, [rest_of_if(at, w[2:])])   # they share one "end"
            if len(w) > 1:
                raise ScriptError(at, f'put "{" ".join(w[1:])}" on its own line after else')
            other, end = block(("end",))
        if end is None:
            raise ScriptError(line, 'this if has no "end"')
        pos += 1
        return ("if", line, cond, body, other)

    def block(closers):
        nonlocal pos
        body = []
        while pos < len(stmts):
            line, w = stmts[pos]
            head = w[0].lower()
            if head in closers:
                return body, head
            pos += 1
            body.append(command(line, head, w[1:]))
        return body, None

    def command(line, head, a):
        nonlocal pos
        if head == "press" and a:
            head, a = a[0].lower(), a[1:]
        if head in SCRIPT_KEYS or (head == "input" and not a):
            n = 1
            if a:
                c = a[0].lower().lstrip("x")
                if not c.isdigit() or not 1 <= int(c) <= 100 or len(a) > 1:
                    raise ScriptError(line, f'after "{head}" put how many times (1 to 100)')
                n = int(c)
            return ("do", line, "key", (SCRIPT_KEYS.get(head, 178), n, head))
        if head == "hold":
            if not a or a[0].lower() not in SCRIPT_KEYS or len(a) > 2:
                raise ScriptError(line, 'say which key to hold: hold ok')
            t = script_time(a[1], line) if len(a) > 1 else 1.0
            if t > 10:
                raise ScriptError(line, "hold is limited to 10s")
            return ("do", line, "hold", (SCRIPT_KEYS[a[0].lower()], t, a[0].lower()))
        if head == "type":
            if not a:
                raise ScriptError(line, 'say what to type: type "hello"')
            return ("do", line, "type", (" ".join(a),))
        if head == "open":
            if not a:
                raise ScriptError(line, "say which app: open youtube")
            return ("do", line, "open", (text_arg(" ".join(a), line, "open youtube"),))
        if head in ("click", "tap"):
            if len(a) == 2 and all(not isinstance(x, ScriptText) and re.fullmatch(r"-?\d+(\.\d+)?", x) for x in a):
                return ("do", line, head + "xy", (num(a[0], line), num(a[1], line)))
            if head == "tap":
                raise ScriptError(line, "tap needs a point: tap 960 540")
            if not a:
                raise ScriptError(line, 'say what to click: click "Settings"')
            return ("do", line, "clicktext", text_and_time(line, a, SCRIPT_FIND_WAIT, 'click "Settings"'))
        if head == "highlight":
            if not a:
                raise ScriptError(line, 'say what to highlight: highlight "About"')
            return ("do", line, "highlight", text_and_time(line, a, SCRIPT_FIND_WAIT, 'highlight "About"'))
        if head == "scroll":
            way = a[0].lower() if a and script_kw(a[0], "up", "down", "left", "right") else ""
            words = a[1:] if way else a
            example = f'scroll {way + " " if way else ""}to "About"'
            if len(words) < 2 or not script_kw(words[0], "to"):
                raise ScriptError(line, f"say what to scroll to: {example}")
            return ("do", line, "scroll", (texts_arg(words[1:], line, example), way or "down"))
        if head == "swipe":
            if len(a) not in (4, 5):
                raise ScriptError(line, "swipe needs two points: swipe 960 800 960 300")
            pts = [num(x, line) for x in a[:4]]
            return ("do", line, "swipe", (*pts, script_time(a[4], line) if len(a) == 5 else 0.3))
        if head == "wait":
            if not a:
                raise ScriptError(line, "say how long: wait 2")
            if script_kw(a[0], "for", "until", "gone"):
                gone = script_kw(a[0], "gone")
                cond, rest = condition(line, a[1:], f"wait {a[0].lower()}")
                if gone:
                    if cond[0] in ("and", "or") or cond[1] != "text" or cond[0]:
                        raise ScriptError(line, 'wait gone takes a text: wait gone "Loading"')
                    cond = (True,) + cond[1:]
                if len(rest) > 1:
                    raise ScriptError(line, 'put the text in quotes: wait until "Sign in" 20s')
                t = script_time(rest[0], line) if rest else SCRIPT_COND_WAIT
                return ("do", line, "waituntil", (cond, t))
            if len(a) > 1:
                raise ScriptError(line, "wait takes one time: wait 2")
            return ("do", line, "wait", (script_time(a[0], line),))
        if head == "repeat":
            if a and script_kw(a[0], "until"):
                cond, rest = condition(line, a[1:], "repeat until")
                if rest:
                    raise ScriptError(line, 'put the text in quotes: repeat until focused "About" ... end')
                kind, what = "until", cond
            elif len(a) != 1 or not a[0].isdigit() or not 1 <= int(a[0]) <= 1000:
                raise ScriptError(line, 'repeat needs a count (1 to 1000) or until: repeat 3 ... end')
            else:
                kind, what = "repeat", int(a[0])
            body, end = block(("end",))
            if end is None:
                raise ScriptError(line, 'this repeat has no "end"')
            pos += 1
            return (kind, line, what, body)
        if head == "if":
            return rest_of_if(line, a)
        if head == "try":
            example = 'try click "Skip intro" 5s'
            if not a:
                raise ScriptError(line, f"say what to try: {example}")
            node = command(line, a[0].lower(), a[1:])
            if node[0] != "run" and not (node[0] == "do" and node[2] in SCRIPT_TRY):
                raise ScriptError(line, f"try goes before click, highlight, scroll to, wait until, open, input or run: {example}")
            return ("try", line, node)
        if head == "run":
            saved = saved_scripts()
            if not a:
                raise ScriptError(line, "say which saved script: " + (", ".join(f'run "{n}"' for n in saved[:8])
                                                                      or "none are saved yet (More, Script, Save)"))
            name = saved_script(" ".join(a))
            if not name:
                near = script_closest(" ".join(a), saved, 1)
                raise ScriptError(line, f'no saved script called "{" ".join(a)}"',
                                  f': did you mean "{near[0]}"?' if near else "")
            if name in _inside:
                raise ScriptError(line, f'"{name}" would run itself for ever')
            if name not in parsed:
                try:
                    parsed[name] = parse_script(read_script(name), _inside + (name,), parsed)
                except ScriptError as e:
                    raise ScriptError(line, f'in "{name}", {e}') from None
                except OSError:
                    raise ScriptError(line, f'could not read "{name}"') from None
            return ("run", line, name, parsed[name])
        if head in ("else", "end"):
            raise ScriptError(line, f'"{head}" without a matching if / repeat')
        if head == "stop":
            return ("do", line, "stop", (" ".join(a),))
        if head == "look" and not a:
            return ("do", line, "look", ())
        if head == "search" and not a:
            return ("do", line, "search", ())
        if head == "close" and not a:
            return ("do", line, "close", ())
        if head == "help":
            return ("do", line, "help", ())
        if head == "screenshot":
            return ("do", line, "screenshot", (" ".join(a),))
        if head == "say":
            return ("do", line, "say", (" ".join(a),))
        if head == "sound":
            if len(a) != 1 or a[0].lower() not in SCRIPT_SOUND:
                raise ScriptError(line, "sound tv, sound mac or sound both")
            return ("do", line, "sound", (SCRIPT_SOUND[a[0].lower()],))
        if head == "input":
            words = [x.lower() for x in a]
            if words[:1] == ["hdmi"]:
                words = words[1:]
            if len(words) != 1 or not words[0].isdigit():
                raise ScriptError(line, "input hdmi 1 (or just input for the Input key)")
            return ("do", line, "input", (int(words[0]),))
        mean = script_mean(head, [*SCRIPT_KEYS, *SCRIPT_COMMANDS])
        if saved_script(" ".join([head, *a])):
            hint = f" (to run your saved script: run {' '.join([head, *a])})"
        else:
            hint = f': did you mean "{mean}"?' if mean else " (try help)"
        raise ScriptError(line, f'unknown command "{head}"', hint)

    tree, end = block(())
    return tree


def script_best(items, text, focused=False):
    """The best match on screen for text (see script_rank), then the smallest. With several texts
    (a tuple), the first of them that is there. With focused, only the highlighted item counts."""
    for t in (text,) if isinstance(text, str) else text:
        q, best = script_norm(t), None
        for it in items:
            if focused and not it[4]:
                continue
            rank = script_rank(q, script_norm(it[5]))
            if rank is None:
                continue
            key = (rank, (it[2] - it[0]) * (it[3] - it[1]))
            if best is None or key < best[0]:
                best = (key, it)
        if best:
            return best[1]
    return None


def script_app(dev, name):
    """What `open NAME` opens: ("launch", package, label), ("system", key, label) or None."""
    q = script_norm(name)
    system = [(script_rank(q, script_norm(v[0])), k) for k, v in SYSTEM_SCREENS.items()]
    system = [("system", k, SYSTEM_SCREENS[k][0]) for r, k in sorted(x for x in system if x[0] is not None)
              if r <= 1]
    ranked = [(-1 if x["p"] == name else script_rank(q, script_norm(x["l"])), i, x)
              for i, x in enumerate(dev.all_apps or [])]
    ranked = [r for r in ranked if r[0] is not None]
    if ranked:
        rank, _, x = min(ranked, key=lambda r: r[:2])
        if rank <= 0 or not any(script_norm(s[2]) == q for s in system):
            return "launch", x["p"], x["l"]
    return system[0] if system else None


def script_norm(s):
    return " ".join(s.split()).casefold()


def script_rank(q, t):
    """How well text t matches the wanted q (both script_norm'd): 0 the same, 1 starts with it,
    2 a later word starts with it ("on" finds "Turn on", not "Controllers"); None no match."""
    if t == q:
        return 0
    if t.startswith(q):
        return 1
    i = t.find(q, 1)
    while i != -1:
        if not t[i - 1].isalnum():
            return 2
        i = t.find(q, i + 1)
    return None


class Script:
    """One running script. `emit(text)` reports progress (to the page and the command line)."""

    def __init__(self, hub, emit):
        self.hub, self.dev, self.emit = hub, hub.device, emit
        self.steps = 0
        self.seen = []        # the texts last read from the screen, for "closest on screen"

    def send(self, msg):
        self.hub.web.on_message(msg)   # the same way the page's buttons go

    def video_xy(self, x, y):
        return x * self.dev.w / 1920, y * self.dev.h / 1080

    async def run(self, tree):
        for node in tree:
            kind, line = node[0], node[1]
            self.steps += 1
            if self.steps > SCRIPT_MAX_STEPS:
                raise ScriptLimit(line, f"stopped after {SCRIPT_MAX_STEPS} steps")
            if kind == "repeat":
                for i in range(node[2]):
                    await self.run(node[3])
            elif kind == "until":
                for i in range(SCRIPT_UNTIL_MAX + 1):
                    if await self.check(node[2]):
                        break
                    if i == SCRIPT_UNTIL_MAX:
                        raise ScriptError(line, f"{await self.unmet(node[2])} after {SCRIPT_UNTIL_MAX} rounds",
                                          self.near(node[2]))
                    await self.run(node[3])
            elif kind == "if":
                await self.run(node[3] if await self.check(node[2]) else node[4])
            elif kind == "try":
                try:
                    await self.run([node[2]])
                except ScriptLimit:
                    raise
                except ScriptError as e:
                    self.emit(f"skipped: {e.msg}")
            elif kind == "run":
                self.emit(f"run {node[2]}")
                try:
                    await self.run(node[3])
                except ScriptStop:
                    pass            # stop ends the script it is in; the one that ran it goes on
                except ScriptError as e:
                    raise type(e)(line, f'in "{node[2]}", line {e.line}: {e.msg}', e.hint) from None
            else:
                await self.do(line, node[2], node[3])

    async def settle(self, t=0.1):
        await asyncio.sleep(t)

    async def wait_nav(self):
        """Let a click / search / typing started by on_message finish."""
        for task in (self.dev.nav_task, self.dev.grid_task):
            if task and not task.done():
                try:
                    await asyncio.wait_for(asyncio.shield(task), 30)
                except Exception:  # noqa: BLE001
                    pass

    async def click(self, line, x, y):
        before = self.dev.nav_task
        self.send({"t": "click", **dict(zip("xy", self.video_xy(x, y)))})
        await asyncio.sleep(0.05)
        await self.wait_nav()
        task = self.dev.nav_task
        if task is not before and task.done() and not task.cancelled() and not task.exception() and task.result() is False:
            raise ScriptError(line, "could not read the TV's screen to click there")

    async def texts(self):
        """Every visible text: [(left, top, right, bottom, in_highlight, text)] in 1920 x 1080."""
        dev = self.dev
        try:
            d = await dev.reader.ask("texts", "t")
            items, w = d["t"], d.get("w") or 1920
        except Exception as e:  # noqa: BLE001
            if unreadable(e):
                return []   # (an app is starting: what waits for a text looks again)
            log("script: fast text read failed, using uiautomator dump:", repr(e))
            _, out = await dev.adb.shell(UI_DUMP_CMD, timeout=15)
            start = out.find("<?xml")
            items, w = [], 1920
            if start >= 0:
                root = ET.fromstring(out[start:out.rfind(">") + 1])
                for n in root.iter("node"):
                    r = parse_bounds(n.get("bounds"))
                    t = n.get("text") or n.get("content-desc") or ""
                    if r and t.strip():
                        items.append([*r, 1 if n.get("focused") == "true" else 0, t])
                        w = max(w, r[2])
        s = 1920 / w if w else 1.0
        return [(l * s, t * s, r * s, b * s, bool(f), txt) for l, t, r, b, f, txt in items]

    async def find(self, text, focused=False, items=None):
        """script_best() on the screen as it is now (or on items, just read)."""
        self.seen = await self.texts() if items is None else items
        return script_best(self.seen, text, focused)

    def near(self, wanted):
        """For errors: '; closest on screen: "Sign up"'. wanted is a text, a tuple of them or a condition."""
        if isinstance(wanted, tuple) and len(wanted) == 4 and isinstance(wanted[0], bool):
            if wanted[0] or wanted[1] != "text":
                return ""
            wanted = wanted[2]
        elif isinstance(wanted, tuple) and wanted[0] in ("and", "or") and isinstance(wanted[1], list):
            return ""
        words = (wanted,) if isinstance(wanted, str) else wanted
        found = list(dict.fromkeys(t for w in words for t in script_closest(w, [i[5] for i in self.seen])))[:3]
        return "; closest on screen: " + ", ".join(f'"{t}"' for t in found) if found else ""

    async def scroll(self, line, text, way):
        """Press an arrow until text is on screen. Nothing changing any more is the end of the list."""
        end = time.monotonic() + SCRIPT_FIND_WAIT
        items = await self.texts()
        while not items and time.monotonic() < end:   # the page is still loading
            await asyncio.sleep(0.35)
            items = await self.texts()
        moved = still = 0
        while await self.find(text, items=items) is None:
            # Without a highlight to follow, a press may move it unseen: be more patient.
            if still >= (2 if any(i[4] for i in items) else 12):
                raise ScriptError(line, f"{script_names(text)} is not there: went {way} {moved} times, to the end",
                                  self.near(text))
            if moved >= SCRIPT_SCROLL_MAX:
                raise ScriptError(line, f"{script_names(text)} did not show up after going {way} {moved} times",
                                  self.near(text))
            before = sorted(items)
            self.send({"t": "key", "c": SCRIPT_KEYS[way]})
            end = time.monotonic() + SCRIPT_SCROLL_WAIT
            while True:
                await asyncio.sleep(min(0.1, SCRIPT_SCROLL_WAIT))
                items = await self.texts()
                if sorted(items) != before or time.monotonic() > end:
                    break
            if sorted(items) != before:
                moved, still = moved + 1, 0
            else:
                still += 1

    async def find_wait(self, text, limit):
        """find(), trying again until limit seconds have passed. Says once that it is waiting."""
        end = time.monotonic() + limit
        said = False
        while True:
            it = await self.find(text)
            if it is not None or time.monotonic() > end:
                return it
            if not said:
                self.emit(f"waiting for {script_names(text)}...")
                said = True
            await asyncio.sleep(0.35)

    async def check(self, cond):
        """Is the condition true now?"""
        if cond[0] in ("and", "or"):
            for c in cond[1]:
                if await self.check(c) != (cond[0] == "and"):
                    return cond[0] == "or"
            return cond[0] == "and"
        neg, kind, text, focused = cond
        dev = self.dev
        if kind == "keyboard":
            val = await dev.keyboard_up()
        elif kind == "screen":
            await dev.read_foreground()
            # The whole name or its start only: "Settings" is not "Quick settings".
            rank = script_rank(script_norm(text), script_norm(dev.fg_label()))
            val = text == dev.fg_pkg or (rank is not None and rank <= 1)
        else:
            val = await self.find(text, focused) is not None
        return val != neg

    async def unmet(self, cond):
        """What is wrong, for an error: "About" is not highlighted."""
        if cond[0] in ("and", "or"):
            return f"still not true: {script_cond_src(cond)}"
        neg, kind, text, focused = cond
        if kind == "keyboard":
            return "the TV's keyboard is still up" if neg else "the TV's keyboard did not come up"
        if kind == "screen":
            now = self.dev.fg_label() or "?"
            return f'the screen is still {now}' if neg else f'the screen is {now}, not "{text}"'
        if focused:
            return f'"{text}" still has the highlight' if neg else f'"{text}" did not get the highlight'
        return f'"{text}" is still on the screen' if neg else f'"{text}" did not show up'

    async def do(self, line, name, a):
        dev, emit = self.dev, self.emit
        if name == "key":
            code, n, label = a
            emit(f"{label}" + (f" x{n}" if n > 1 else ""))
            for i in range(n):
                if i:
                    await asyncio.sleep(SCRIPT_KEY_GAP)
                if label == "enter":
                    # As the Mac's Enter: the keyboard's Next while it is up (any Enter key
                    # would type the highlighted letter there), else OK.
                    self.send({"t": "enter"})
                    await dev.turns_done()
                else:
                    self.send({"t": "key", "c": code})
            await self.settle()
        elif name == "hold":
            code, t, label = a
            emit(f"hold {label} {t:g}s")
            dev.note_input()
            await dev.hold_key(code, t)
            await self.settle()
        elif name == "type":
            emit(f'type "{a[0]}"')
            text = a[0]
            while text:   # the remote sends at most 300 characters per message
                self.send({"t": "text", "s": text[:300]})
                text = text[300:]
            await dev.turns_done()
            await asyncio.sleep(0)   # (the typing task has started: wait_nav waits for it)
            await self.wait_nav()
            await self.settle()
        elif name == "open":
            if dev.all_apps is None:
                await dev.load_apps()
            pick = script_app(dev, a[0])
            if not pick:
                near = script_closest(a[0], [x["l"] for x in dev.all_apps or []] + [v[0] for v in SYSTEM_SCREENS.values()])
                raise ScriptError(line, f'no app called "{a[0]}"', "; closest: " + ", ".join(f'"{t}"' for t in near)
                                  if near else " (the More panel lists them)")
            kind, target, label = pick
            emit(f"open {label}")
            self.send({"t": "launch", "p": target} if kind == "launch" else {"t": "system", "a": target})
            task = dev.more_tasks.get(kind)
            if task:   # a sleeping TV is woken first
                await asyncio.shield(task)
            names = {label, SYSTEM_LABELS.get(SYSTEM_SCREENS[target][2])} if kind == "system" else ()
            # Until it is in front (then its page may still be loading). Something else may come up
            # for it, such as a question or a profile picker: that is taken as open too.
            before, start = (dev.fg_pkg, dev.fg_label()), time.monotonic()
            while True:
                await asyncio.sleep(0.15)
                await dev.read_foreground()
                now, waited = (dev.fg_pkg, dev.fg_label()), time.monotonic() - start
                if now[0] == target or now[1] in names:
                    break
                if waited > SCRIPT_OPEN_WAIT * 0.6 and now != before and now[1] != "Home":
                    break
                if waited > SCRIPT_OPEN_WAIT:
                    raise ScriptError(line, f"{label} did not open after {SCRIPT_OPEN_WAIT:g}s (in front: {now[1] or '?'})")
            await self.settle(0.3)
        elif name == "clicktext":
            it = await self.find_wait(a[0], a[1])
            if it is None:
                raise ScriptError(line, f"{script_names(a[0])} did not show up after {a[1]:g}s", self.near(a[0]))
            x, y = (it[0] + it[2]) / 2, (it[1] + it[3]) / 2
            emit(f'click "{it[5]}" at {x:.0f},{y:.0f}')
            await self.click(line, x, y)
            await self.settle(0.3)
        elif name == "highlight":
            it = await self.find_wait(a[0], a[1])
            if it is None:
                raise ScriptError(line, f"{script_names(a[0])} did not show up after {a[1]:g}s", self.near(a[0]))
            x, y = (it[0] + it[2]) / 2, (it[1] + it[3]) / 2
            emit(f'highlight "{it[5]}" at {x:.0f},{y:.0f}')
            dev.note_input()
            dev.grid_at = None
            if dev.nav_task and not dev.nav_task.done():
                dev.nav_task.cancel()
            dev.nav_task = spawn(dev.dpad_click(*self.video_xy(x, y), press=False), "highlight")
            await asyncio.sleep(0.05)
            await self.wait_nav()
            end = time.monotonic() + SCRIPT_HIGHLIGHT_WAIT   # it is drawn a moment after the move
            while await self.find(it[5], focused=True) is None:
                if time.monotonic() > end:
                    raise ScriptError(line, f'could not move the highlight to "{it[5]}"')
                await asyncio.sleep(0.15)
            await self.settle()
        elif name == "scroll":
            emit(f"scroll {a[1]} to {script_names(a[0])}")
            dev.note_input()
            await self.scroll(line, *a)
            await self.settle(0.3)
        elif name == "clickxy":
            emit(f"click {a[0]:g} {a[1]:g}")
            await self.click(line, *a)
            await self.settle(0.3)
        elif name == "tapxy":
            emit(f"tap {a[0]:g} {a[1]:g}")
            x, y = self.video_xy(*a)
            self.send({"t": "touch", "a": TOUCH_DOWN, "x": x, "y": y})
            await asyncio.sleep(0.05)
            self.send({"t": "touch", "a": TOUCH_UP, "x": x, "y": y})
            await self.settle(0.2)
        elif name == "swipe":
            x1, y1, x2, y2, t = a
            emit(f"swipe {x1:g} {y1:g} -> {x2:g} {y2:g}")
            steps = max(2, int(t / 0.016))
            for i in range(steps + 1):
                f = i / steps
                x, y = self.video_xy(x1 + (x2 - x1) * f, y1 + (y2 - y1) * f)
                self.send({"t": "touch", "a": TOUCH_DOWN if i == 0 else TOUCH_MOVE, "x": x, "y": y})
                await asyncio.sleep(t / steps)
            self.send({"t": "touch", "a": TOUCH_UP, "x": x, "y": y})
            await self.settle(0.2)
        elif name == "search":
            emit("search")
            self.send({"t": "search"})
            await asyncio.sleep(0.05)
            await self.wait_nav()
            await self.settle()
        elif name == "wait":
            emit(f"wait {a[0]:g}s")
            await asyncio.sleep(a[0])
        elif name == "waituntil":
            cond, limit = a
            emit(f"wait until {script_cond_src(cond)}")
            end = time.monotonic() + limit
            while not await self.check(cond):
                if time.monotonic() > end:
                    raise ScriptError(line, f"{await self.unmet(cond)} after {limit:g}s", self.near(cond))
                await asyncio.sleep(0.35)
        elif name == "stop":
            emit(f'stop "{a[0]}"' if a[0] else "stop")
            if a[0]:
                dev.say(a[0])
            raise ScriptStop(a[0])
        elif name == "look":
            await dev.read_foreground()
            items = await self.texts()
            seen = set()
            emit(f"on screen ({dev.fg_label() or '?'}{', keyboard up' if await dev.keyboard_up() else ''}):")
            for it in sorted(items, key=lambda i: (round(i[1] / 20), i[0])):
                key = (it[5], round(it[0] / 40), round(it[1] / 40))
                if key in seen:
                    continue
                seen.add(key)
                text = " ".join(it[5].split())
                emit(f"  {'>' if it[4] else ' '} \"{text[:70]}\"  {(it[0] + it[2]) / 2:.0f},{(it[1] + it[3]) / 2:.0f}")
        elif name == "screenshot":
            png = await dev.screenshot()
            base = re.sub(r'[\\/:*?"<>|]+', "-", a[0]).strip(" .") or time.strftime("Fire TV %Y-%m-%d at %H.%M.%S")
            folder = os.path.expanduser("~/Downloads")
            path = os.path.join(folder, base + ".png")
            n = 2
            while os.path.exists(path):
                path = os.path.join(folder, f"{base} {n}.png")
                n += 1
            with open(path, "wb") as f:
                f.write(png)
            emit(f"screenshot saved: {path}")
        elif name == "sound":
            emit(f"sound {next(k for k, v in SCRIPT_SOUND.items() if v == a[0])}")
            self.send({"t": "audio", "mode": a[0]})
        elif name == "input":
            await dev.load_inputs()
            want = f"HDMI {a[0]}"
            iid = next((i["id"] for i in dev.inputs if i["name"] == want), None)
            if not iid:
                raise ScriptError(line, f"this TV has no {want}")
            emit(f"input {want}")
            self.send({"t": "input", "id": iid})
            await self.settle(1.0)
        elif name == "close":
            emit(f"close {SYSTEM_LABELS.get(dev.fg_pkg) or dev.app_label(dev.fg_pkg) or 'app'}")
            self.send({"t": "closeapp"})
            await self.settle(0.8)
        elif name == "say":
            emit(f'say "{a[0]}"')
            dev.say(a[0])
        elif name == "help":
            for ln in SCRIPT_HELP.splitlines():
                emit(ln)


async def run_script(hub, src, emit):
    """Parse, connect if needed (a script counts as a viewer), run. Returns "done",
    "stopped" or "error: ..."; every step and the result also go to emit()."""
    try:
        tree = parse_script(src)
    except ScriptError as e:
        emit(f"error: {e}")
        return f"error: {e}"
    if not tree:
        emit("nothing to run")
        return "done"
    dev = hub.device
    hub.scripts += 1
    hub.update_viewers()       # keeps (or makes) the connection to the TV
    try:
        if not dev.ctrl_writer:
            emit("connecting to the TV...")
            end = time.monotonic() + 45
            while not dev.ctrl_writer:
                if dev.away == "setup":
                    raise ScriptError(0, "no TV is set up yet: open the Couch Remote app")
                if time.monotonic() > end:
                    raise ScriptError(0, "the TV did not connect")
                await asyncio.sleep(0.2)
            try:   # know what is in front before the first step (look, screen "…")
                await dev.read_foreground()
            except Exception as e:  # noqa: BLE001
                log("script: first foreground check failed:", repr(e))
        s = Script(hub, emit)
        try:
            await s.run(tree)
        except ScriptStop:
            pass
        emit("done")
        return "done"
    except asyncio.CancelledError:
        emit("stopped")
        raise
    except ScriptError as e:
        emit(f"error: {e}" if e.line else f"error: {e.msg}")
        return f"error: {e}"
    except Exception as e:  # noqa: BLE001
        log("script failed:", repr(e), exc=e)
        emit(f"error: {e or type(e).__name__}")
        return f"error: {e or type(e).__name__}"
    finally:
        hub.scripts -= 1
        hub.update_viewers()


RECORD_KEYS = {code: name for name, code in reversed(list(SCRIPT_KEYS.items()))} | {178: "input"}
RECORD_TYPES = ("key", "enter", "text", "touch", "click", "wheel", "search", "launch", "system",
                "input", "closeapp", "audio")
RECORD_PAUSE = 1.0        # a pause this long after something that loads becomes a wait


class Recorder:
    """Record in the Script tab: carries out what one page does and writes it down as script lines.
    One message at a time, because a click has to be read off the screen before it changes it."""

    def __init__(self, web, emit):
        self.web, self.dev, self.emit = web, web.hub.device, emit   # emit(line, replaces the last one)
        self.queue = asyncio.Queue()
        self.kind = self.what = None    # the last line: its kind, and what it repeats or holds
        self.count = 0
        self.at = 0.0                   # when the last line was written or added to
        self.loads = False              # the last line may open something that needs time
        self.finger = None              # touch: (x, y, time) where the finger went down
        self.task = spawn(self.work(), "record")

    def put(self, m):
        self.queue.put_nowait((m, time.monotonic()))

    def stop(self):
        self.queue.put_nowait((None, 0))    # after what is still waiting

    async def work(self):
        while True:
            m, when = await self.queue.get()
            if m is None:
                return
            after = None
            try:
                after = await self.before(m, when)
            except Exception as e:  # noqa: BLE001
                log("record:", repr(e))
            try:
                self.web.on_message(m)
                if after:
                    after()
            except Exception as e:  # noqa: BLE001
                log("bad message:", repr(e), exc=e)

    def line(self, text, kind, what=None, when=None, loads=False, waits=True, again=False):
        """Write a line, or with again replace the last one. waits: put the pause before it in too."""
        when = when or time.monotonic()
        if not again:
            pause = when - self.at
            if waits and self.loads and pause >= RECORD_PAUSE:
                self.emit(f"wait {min(5.0, round(pause * 2) / 2):g}", False)
            self.count = 1
        self.emit(text, again)
        self.kind, self.what, self.at, self.loads = kind, what, when, loads

    def key(self, name, when):
        again = (self.kind == "key" and self.what == name and self.count < 100
                 and not (self.loads and when - self.at >= RECORD_PAUSE))
        self.count = self.count + 1 if again else 1
        loads = name not in ("up", "down", "left", "right", "vol+", "vol-", "mute", "space", "delete")
        self.line(name + (f" {self.count}" if self.count > 1 else ""), "key", name, when, loads, again=again)

    def xy(self, x, y):
        return round(x * 1920 / self.dev.w), round(y * 1080 / self.dev.h)

    async def ask(self, command, expect):
        """The helper's answer, or None. Never cancelled: that would restart the helper."""
        task = spawn(self.dev.reader.ask(command, expect), "record")
        await asyncio.wait({task}, timeout=1.5)
        return task.result() if task.done() and not task.cancelled() and not task.exception() else None

    async def text_at(self, x, y):
        """The text a script can click to hit this point (1920 x 1080), or None."""
        d = await self.ask("texts", "t")
        if not d:
            return None
        k = 1920 / (d.get("w") or 1920)
        items = [(i[0] * k, i[1] * k, i[2] * k, i[3] * k, bool(i[4]), i[5]) for i in d["t"]]
        here = lambda i: i[0] <= x < i[2] and i[1] <= y < i[3]  # noqa: E731
        for it in sorted(filter(here, items), key=lambda i: (i[2] - i[0]) * (i[3] - i[1])):
            text = " ".join(it[5].split())
            found = script_best(items, text) if text and len(text) <= 60 else None
            if found and here(found):       # not another item with the same text
                return text
        return None

    async def before(self, m, when):
        """Write the line for a message about to be carried out. May return a function for after it."""
        t, dev = m.get("t"), self.dev
        num = lambda k: float(m.get(k, 0))  # noqa: E731
        if t == "key":
            code = int(m["c"])
            if code == KC_DEL and self.kind == "secret":
                return None
            if code == KC_DEL and self.kind == "type" and self.what:
                self.typed(self.what[:-1], when, True)
            elif code in RECORD_KEYS:
                self.key(RECORD_KEYS[code], when)
        elif t == "enter":
            self.key("enter", when)
        elif t == "text":
            text = " ".join(re.split(r"[\x00-\x1f]+", str(m.get("s", ""))[:TEXT_LIMIT]))
            if self.kind == "type":
                self.typed(self.what + text, when, True)
            elif self.kind != "secret" and text:
                # Never write down a password. Home's search letters can't be one.
                d = {"pw": 0} if dev.fg_pkg == LAUNCHER_PKG else await self.ask("pw", "pw")
                if d is None or d["pw"]:
                    self.line("# type the password here (not recorded)" if d else
                              "# type the text here (not recorded: could not rule out a password box)",
                              "secret", when=when)
                else:
                    self.typed(text, when, False)
        elif t == "click":
            x, y = self.xy(num("x"), num("y"))
            text = await self.text_at(x, y)
            if text:
                slow = self.loads and when - self.at > 4     # click waits 5 s by itself
                self.line(f"click {script_quote(text)}" + (" 15s" if slow else ""), "click",
                          when=when, loads=True, waits=False)
            else:
                self.line(f"click {x} {y}", "click", when=when, loads=True)
        elif t == "touch":
            x, y = self.xy(num("x"), num("y"))
            if m.get("a") == TOUCH_DOWN:
                self.finger = (x, y, when)
            elif m.get("a") == TOUCH_UP and self.finger:
                (x0, y0, t0), self.finger = self.finger, None
                secs = max(0.1, when - t0)
                if abs(x - x0) + abs(y - y0) < 20 and secs < 0.4:
                    self.line(f"tap {x} {y}", "tap", when=when, loads=True)
                else:   # (a press held still is a swipe that goes nowhere)
                    self.line(f"swipe {x0} {y0} {x} {y} {min(secs, 10):.1f}s", "swipe", when=when, loads=True)
        elif t == "wheel":
            key_at, finger = dev.last_wheel_key, dev.wheel_finger
            start = self.xy(*dev.clamp(num("x"), num("y")))

            def after():
                f = dev.wheel_finger
                if f is not None:       # a touch app: one finger drag, written down as it grows
                    again = f is finger and self.kind == "drag"
                    x0, y0, t0 = self.what if again else (*start, when)
                    x, y = self.xy(*f)
                    self.line(f"swipe {x0} {y0} {x} {y} {min(10, max(0.1, when - t0)):.1f}s", "drag",
                              (x0, y0, t0), when, again=again)
                elif dev.last_wheel_key != key_at:
                    self.key(RECORD_KEYS[dev.wheel_code], when)
            return after
        elif t in ("launch", "system"):
            name = SYSTEM_SCREENS[m["a"]][0] if t == "system" else str(m.get("p", ""))
            if t != "system" and dev.all_apps:
                label = dev.app_label(name)
                pick = script_app(dev, label)
                name = label if pick and pick[1] == name else name
            self.line(f"open {script_quote(name)}", "open", when=when, loads=True, waits=False)
        elif t == "search":
            self.line("search", "search", when=when, loads=True)
        elif t == "closeapp":
            self.line("close", "close", when=when, loads=True)
        elif t == "input":
            name = next((i["name"] for i in dev.inputs if i["id"] == m.get("id")), "")
            if name.startswith("HDMI "):
                self.line(f"input hdmi {name[5:]}", "input", when=when, loads=True)
        elif t == "audio":
            mode = next((k for k, v in SCRIPT_SOUND.items() if v == m.get("mode")), None)
            if mode:
                self.line(f"sound {mode}", "sound", when=when)
        return None

    def typed(self, text, when, again):
        self.line(f"type {script_quote(text)}" if text else "# (typed text deleted again)", "type", text, when, again=again)


# ----------------------------------------------------------------- guided setup

TV_FILE = os.path.join(HERE, ".tv.json")   # {"home": "IP:5555", "tailscale": "IP:5555"}, written by the setup
ADB_DIR = os.path.join(HERE, ".adb")       # the adb the setup downloads, if this Mac has none
ADB_URL = "https://dl.google.com/android/repository/platform-tools-latest-darwin.zip"
ADB_SIGNED = 'anchor apple generic and certificate leaf[subject.OU] = "EQHXZ8M8AV"'   # Google LLC
# (Tailscale is not in Amazon's Appstore; its own server is where its Fire TV guide sends people.)
TAILSCALE_MAC_URL = "https://pkgs.tailscale.com/stable/Tailscale-latest-macos.pkg"
TAILSCALE_TV_URL = "https://pkgs.tailscale.com/stable/tailscale-android-universal-latest.apk"
TAILSCALE_SIGNED = "Developer ID Installer: Tailscale Inc. (W5364U7YZB)"
TAILSCALE_APPS = ("/Applications/Tailscale.app", os.path.expanduser("~/Applications/Tailscale.app"))
TAILSCALE_SDK = 26    # Android 8: it doesn't run on Fire OS 5 and 6
TAILNET = ipaddress.ip_network("100.64.0.0/10")   # the addresses Tailscale gives out
ALLOW_WAIT = 180.0    # seconds the setup waits for "Allow" on the TV
ASK_EVERY = 1.5       # seconds between two looks whether it was allowed
ADDR_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9.-]{0,99}(:\d{1,5})?")


def find_adb():
    """adb, wherever this Mac has it; "" when it has none (the setup offers to download it)."""
    for p in (shutil.which("adb"), "/opt/homebrew/bin/adb", "/usr/local/bin/adb",
              os.path.expanduser("~/Library/Android/sdk/platform-tools/adb"),
              os.path.join(ADB_DIR, "platform-tools", "adb")):
        if p and os.access(p, os.X_OK):
            return p
    return ""


def tv_address(s):
    """What someone typed as the TV's address -> "host:port", or "" if it can't be one."""
    s = str(s or "").strip()
    if not ADDR_RE.fullmatch(s):
        return ""
    host, _, port = s.partition(":")
    return f"{host}:{int(port or 5555)}" if 0 < int(port or 5555) < 65536 else ""


def on_tailnet(addr):
    try:
        return ipaddress.ip_address(addr.partition(":")[0]) in TAILNET
    except ValueError:
        return False


def load_tv():
    d = load_json_file(TV_FILE) or {}
    return {k: tv_address(d.get(k)) for k in ("home", "tailscale")}


def home_networks(ifconfig):
    """The addresses to look for a TV at: this Mac's home networks, at most 254 each. A network
    larger than that is searched only around the Mac's own address."""
    out = []
    for ip in re.findall(r"^\s+inet (\d+\.\d+\.\d+\.\d+) netmask \S+ broadcast ", ifconfig, re.M):
        a = ipaddress.ip_address(ip)
        if a.is_private and not a.is_loopback and not a.is_link_local and a not in TAILNET:
            out += [str(h) for h in ipaddress.ip_network(f"{ip}/24", strict=False).hosts() if h != a]
    return list(dict.fromkeys(out))


def install_problem(out):
    """What `adb install` answered, in words."""
    m = re.search(r"INSTALL_[A-Z_]+", out)
    code = m.group(0) if m else ""
    return {
        "INSTALL_FAILED_INSUFFICIENT_STORAGE": "The TV has too little free storage.",
        "INSTALL_FAILED_OLDER_SDK": "This TV's Fire OS is too old for it.",
        "INSTALL_FAILED_NO_MATCHING_ABIS": "It doesn't run on this TV's processor.",
        "INSTALL_FAILED_UPDATE_INCOMPATIBLE": "The TV already has it from another store. Uninstall that one first.",
    }.get(code, f"The TV refused it ({code})." if code else "The TV did not install it.")


class SetupError(Exception):
    """Shown in the setup as it is."""


class Setup:
    """The guided setup (#setup in the page): gets adb, finds the TV, waits for "Allow" on it, and
    sets up Tailscale on the Mac and the TV. Runs one job at a time and tells every page how it goes."""

    def __init__(self, hub):
        self.hub, self.dev = hub, hub.device
        self.task = None
        self.looking = None   # the running look()
        self.busy = ""        # the running job ("adb", "find", "use", "tsmac", "tstv")
        self.text = ""        # how it is going
        self.err = ""
        self.found = None     # addresses that answered, after a search
        self.asking = False   # the TV shows its "Allow debugging?" question
        self.tv = ""          # the TV's model, once this setup has connected to it
        self.ts = {}          # Tailscale: {mac, tv, addr, reach}
        self.open_mac = False   # open Tailscale on the Mac as soon as it is installed

    def msg(self):
        return {"t": "setup", "adb": bool(self.dev.adb.adb), "busy": self.busy, "text": self.text, "err": self.err,
                "found": self.found, "asking": self.asking, "tv": self.tv, "home": self.dev.addrs["home"],
                "tailscale": self.dev.addrs["tailscale"], "live": bool(self.dev.ctrl_writer),
                "ts": self.ts}

    def tell(self, text=None):
        if text is not None:
            self.text = text
        self.hub.broadcast_json(self.msg())

    # ---- jobs

    JOBS = ("adb", "find", "use", "tsmac", "tstv")

    def act(self, m):
        a = m.get("a")
        if a in self.JOBS:
            if a == "use":
                self.tv = ""    # (the page takes a new name here as "connected")
            if self.task and not self.task.done():
                if a not in ("find", "use"):
                    return          # one download at a time
                self.task.cancel()  # (another search, or another TV: the newest click counts)
            self.task = spawn(self.job(a, m, self.task), "setup")
        elif a == "stop":
            if self.task:
                self.task.cancel()
        elif a == "forget":
            self.dev.set_addr("tailscale", "")
            self.tell()
        elif a == "tsopen":
            spawn(self.command("/usr/bin/open", "-a", self.mac_app() or "Tailscale"), "open Tailscale")
        elif a == "tstvopen":
            self.dev.more("launch", lambda: self.dev.open_app(TAILSCALE_PKG), after=True)
        elif a == "look":
            if not (self.looking and not self.looking.done()):
                self.looking = spawn(self.look(), "Tailscale check")
        else:
            self.tell()

    async def job(self, a, m, before):
        if before and not before.done():
            await asyncio.wait({before})
        self.busy, self.err = a, ""
        self.tell("")
        try:
            await getattr(self, "do_" + a)(m)
        except asyncio.CancelledError:
            pass   # (Stop, or a newer job)
        except SetupError as e:
            self.err = str(e)
        except asyncio.TimeoutError:
            self.err = "It took too long. Please try again."
        except Exception as e:  # noqa: BLE001
            log(f"setup ({a}) failed:", repr(e), exc=e)
            self.err = "That didn't work. Please try again."
        self.busy, self.asking = "", False
        note("setup", a=a, err=self.err or None)
        self.tell("")

    async def command(self, *cmd, timeout=60):
        """Run a program on this Mac -> (exit code, output)."""
        p = await asyncio.create_subprocess_exec(*cmd, stdin=asyncio.subprocess.DEVNULL,
                                                 stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
        try:
            out, _ = await asyncio.wait_for(p.communicate(), timeout)
        except BaseException:   # also when the job is stopped: leave nothing running
            if p.returncode is None:
                p.kill()
                await p.wait()
            raise
        return p.returncode, out.decode("utf-8", "replace")

    async def fetch(self, url, path, what):
        """Download with macOS's curl (which knows the system's certificates), saying how far it is."""
        # (the last answer's length: the ones before are redirections)
        _, head = await self.command("/usr/bin/curl", "-sIL", "--proto-redir", "=https", "--max-time", "20", url)
        size = re.findall(r"^content-length: (\d+)", head, re.I | re.M)
        total = f" of {int(size[-1]) / 1e6:.0f}" if size else ""

        async def progress():
            while True:
                have = os.path.getsize(path) if os.path.exists(path) else 0
                self.tell(f"Downloading {what}: {have / 1e6:.0f}{total} MB")
                await asyncio.sleep(0.5)
        shown = spawn(progress(), "download progress")
        try:
            rc, out = await self.command("/usr/bin/curl", "-fsSL", "--proto", "=https", "--proto-redir", "=https",
                                         "--connect-timeout", "20", "--speed-limit", "1000", "--speed-time", "30",
                                         "-o", path, url, timeout=1800)
        finally:
            shown.cancel()
        if rc != 0:
            log(f"download of {what} failed:", out.strip()[-200:])
            raise SetupError(f"Couldn't download {what}. Check this Mac's internet connection and try again.")

    async def do_adb(self, _):
        with tempfile.TemporaryDirectory() as tmp:
            zipped, new = os.path.join(tmp, "adb.zip"), os.path.join(tmp, "new")
            await self.fetch(ADB_URL, zipped, "ADB")
            self.tell("Checking it...")
            rc, _ = await self.command("/usr/bin/ditto", "-x", "-k", zipped, new)
            adb = os.path.join(new, "platform-tools", "adb")
            if rc == 0:
                rc, _ = await self.command("/usr/bin/codesign", "--verify", "--strict", "-R=" + ADB_SIGNED, adb)
            if rc != 0:
                raise SetupError("The download isn't signed by Google, so it wasn't used. Please try again.")
            shutil.rmtree(ADB_DIR, ignore_errors=True)
            shutil.move(new, ADB_DIR)
        self.dev.adb.adb = find_adb()
        self.dev.addr_set.set()

    async def do_find(self, _):
        self.found = None
        _, out = await self.command("/sbin/ifconfig")
        hosts = home_networks(out)
        if not hosts:
            raise SetupError("This Mac isn't on a home network. Connect it to the TV's network first.")
        self.tell("Looking for TVs...")
        gate = asyncio.Semaphore(64)   # (macOS allows a background program 256 open files)

        async def look(host):
            async with gate:
                return await self.dev.port_open(f"{host}:5555", 1.0)
        res = await asyncio.gather(*(look(h) for h in hosts))
        self.found = [f"{h}:5555" for h, ok in zip(hosts, res) if ok]

    async def do_use(self, m):
        addr = tv_address(m.get("addr"))
        if not addr:
            raise SetupError("That isn't an address. It looks like 192.168.1.20.")
        adb = Adb(self.dev.adb.adb, addr)
        self.tell("Connecting...")
        if not await self.dev.port_open(addr, 3):
            raise SetupError(f"Nothing answers at {addr.partition(':')[0]}. Is the TV on, with ADB debugging turned on?")
        live = self.dev.ctrl_writer and self.dev.adb.serial == addr
        if not live:   # a fresh connection, so the TV asks (again)
            await adb.run("disconnect", addr, timeout=10, serial=False)
        end, bad = time.monotonic() + ALLOW_WAIT, 0
        while True:
            await adb.run("connect", addr, timeout=30, serial=False)
            _, out = await adb.run("get-state", timeout=10)
            if out.strip().splitlines()[-1:] == ["device"]:
                break
            asking = "unauthorized" in out or "authorizing" in out
            if asking != self.asking:
                self.asking = asking
                self.tell()
            bad = 0 if asking else bad + 1
            if bad == 4:
                raise SetupError("The TV answers, but not to ADB. Turn ADB debugging off and on again on the TV, then try again.")
            if time.monotonic() > end:
                raise SetupError("The TV wasn't told to allow this Mac.")
            await asyncio.sleep(ASK_EVERY)
        self.asking = False
        _, model = await adb.shell("getprop ro.product.manufacturer; getprop ro.product.model", timeout=15)
        self.tv = " ".join(model.split())[:60] or "the TV"
        self.dev.set_addr("tailscale" if on_tailnet(addr) else "home", addr)

    # ---- Tailscale

    async def put_on_tv(self, url, what):
        if not self.dev.ctrl_writer:
            raise SetupError("The TV isn't connected.")
        with tempfile.TemporaryDirectory() as tmp:
            apk = os.path.join(tmp, "app.apk")
            await self.fetch(url, apk, what)
            self.tell(f"Installing {what} on the TV...")
            rc, out = await self.dev.adb.run("install", "-r", apk, timeout=600)
            if rc != 0 or "Success" not in out:
                log(f"installing {what} failed:", out.strip()[-200:])
                raise SetupError(install_problem(out))
        self.dev.more("allapps", self.dev.load_apps)

    async def do_tstv(self, _):
        _, out = await self.dev.adb.shell("getprop ro.build.version.sdk", timeout=10)
        if out.strip().isdigit() and int(out) < TAILSCALE_SDK:
            raise SetupError("Tailscale needs Fire OS 7 or newer, and this TV has an older one.")
        await self.put_on_tv(TAILSCALE_TV_URL, "Tailscale")
        self.dev.more("launch", lambda: self.dev.open_app(TAILSCALE_PKG), after=True)

    @staticmethod
    def mac_app():
        return next((p for p in TAILSCALE_APPS if os.path.isdir(p)), "")

    async def do_tsmac(self, _):
        folder = os.path.join(HERE, ".downloads")
        os.makedirs(folder, exist_ok=True)
        pkg = os.path.join(folder, "Tailscale.pkg")
        await self.fetch(TAILSCALE_MAC_URL, pkg, "Tailscale")
        self.tell("Checking it...")
        rc, out = await self.command("/usr/sbin/pkgutil", "--check-signature", pkg)
        if rc != 0 or TAILSCALE_SIGNED not in out:
            os.remove(pkg)
            raise SetupError("The download isn't signed by Tailscale, so it wasn't opened. Please try again.")
        self.open_mac = True
        await self.command("/usr/bin/open", pkg)   # macOS's Installer takes over

    async def look(self):
        """How far Tailscale is, on the Mac and on the TV. The page asks while it shows this part."""
        try:
            await self.look_now()
        except (asyncio.TimeoutError, OSError) as e:   # the TV just dropped off: ask again next time
            log("Tailscale check failed:", repr(e), quiet=True)

    async def look_now(self):
        ts = {"mac": "none", "tv": None, "addr": "", "reach": None}
        app = self.mac_app()
        if app:
            if self.open_mac:
                self.open_mac = False
                await self.command("/usr/bin/open", "-a", app)
            ts["mac"] = "off"
            try:
                rc, out = await self.command(app + "/Contents/MacOS/Tailscale", "status", "--json", "--peers=false", timeout=6)
                state = json.loads(out[out.index("{"):]).get("BackendState", "")
                ts["mac"] = {"Running": "on", "NeedsLogin": "login", "NeedsMachineAuth": "login"}.get(state, "off")
            except (asyncio.TimeoutError, ValueError, AttributeError):
                pass   # it isn't open
        if self.dev.ctrl_writer:
            _, out = await self.dev.adb.shell(f"pm path {TAILSCALE_PKG}; echo @@; ip -4 addr", timeout=15)
            app, _, ips = out.partition("@@")
            ts["tv"] = "package:" in app
            ts["addr"] = next((ip for ip in re.findall(r"inet (\d+\.\d+\.\d+\.\d+)", ips) if on_tailnet(ip)), "")
        if ts["mac"] == "on" and ts["addr"]:
            addr = ts["addr"] + ":5555"
            ts["reach"] = await self.dev.port_open(addr, 4)
            if ts["reach"] and self.dev.addrs["tailscale"] != addr:
                self.dev.set_addr("tailscale", addr)
        self.ts = ts
        self.tell()


class Hub:
    def __init__(self):
        self.clients = set()
        self.viewer_event = asyncio.Event()   # set while watching() (the TV stays connected)
        self.video_wanted = asyncio.Event()   # set while a page is in view (video is read)
        self.last_viewer = time.monotonic()
        self.device = None
        self.setup = None
        self.web = None
        self.frame_log = collections.deque(maxlen=3000)   # (sent, captured, bytes): dev/measure
        self.seen = (0, 0, 0)       # the last "viewers" note
        self.resting = False        # the screensaver is on: no picture (Device.check_rest)
        self.restarts = 0           # times LagGuard restarted the encoder
        self.scripts = 0            # running scripts also keep the TV connected
        self.script_task = None

    def watching(self):
        """Does anyone need the TV connected: an open page (in view or not), or a script?"""
        return bool(self.clients or self.scripts)

    def update_viewers(self):
        if self.watching():
            self.viewer_event.set()
        elif self.viewer_event.is_set():
            self.viewer_event.clear()
            self.last_viewer = time.monotonic()
        # Video only while a page is in view: with every page minimised, hidden or covered its
        # program on the TV is stopped (Device.video_loop); sound and control go on.
        seen = (len(self.clients), sum(c.visible for c in self.clients), self.scripts)
        if seen != self.seen:
            self.seen = seen
            note("viewers", pages=seen[0], in_view=seen[1], scripts=seen[2])
        want = any(c.visible for c in self.clients) and not self.resting
        if want != self.video_wanted.is_set():
            if want:
                self.video_wanted.set()
            else:
                self.video_wanted.clear()

    def start_script(self, src, out=None):
        """Run a script (stopping one that is still running). Progress goes to every
        open page, and to out() for the command line."""
        if self.script_task and not self.script_task.done():
            self.script_task.cancel()

        def emit(text):
            self.broadcast_json({"t": "script", "m": text})
            if out:
                out(text)

        async def wrapper():
            self.broadcast_json({"t": "script", "state": "running"})
            try:
                return await run_script(self, src, emit)
            finally:
                if asyncio.current_task() is self.script_task:
                    self.broadcast_json({"t": "script", "state": "idle"})
        self.script_task = spawn(wrapper(), "script")
        return self.script_task

    def broadcast_json(self, obj):
        data = json.dumps(obj).encode()
        for c in list(self.clients):
            c.send(0x1, data)

    def broadcast_audio(self, pcm):
        msg = struct.pack(">BQ", 3, 0) + pcm
        for c in list(self.clients):
            if c.writer.transport.get_write_buffer_size() < 1024 * 1024:  # drop when behind
                c.send(0x2, msg)

    def broadcast_still(self, jpg):
        msg = struct.pack(">BQ", 2, 0) + jpg
        for c in list(self.clients):
            if c.writer.transport.get_write_buffer_size() < WsClient.MAX_BUFFER:
                c.send(0x2, msg)

    def broadcast_frame(self, key, pts, payload):
        self.frame_log.append((time.monotonic(), pts / 1e6, len(payload)))
        msg = struct.pack(">BQ", 1 if key else 0, pts) + payload
        for c in list(self.clients):
            c.send_frame(key, msg)


class WsClient:
    MAX_BUFFER = 6 * 1024 * 1024

    def __init__(self, writer, hub):
        self.writer, self.hub = writer, hub
        self.waiting_key = True
        self.asked_key_at = time.monotonic()   # the page asks for a key frame when it opens
        self.visible = True                    # until the page says it is hidden
        self.recorder = None                   # while this page records a script

    def record(self, on):
        if self.recorder:
            self.recorder.stop()
            self.recorder = None
        if on:
            tell = lambda o: self.send(0x1, json.dumps({"t": "rec", **o}).encode())  # noqa: E731
            self.recorder = Recorder(self.hub.web, lambda line, again: tell({"line": line, "again": again}))
            self.recorder.task.add_done_callback(lambda _: self.writer.is_closing() or tell({"off": True}))

    def send(self, opcode, data):
        n = len(data)
        if n < 126:
            head = struct.pack(">BB", 0x80 | opcode, n)
        elif n < 65536:
            head = struct.pack(">BBH", 0x80 | opcode, 126, n)
        else:
            head = struct.pack(">BBQ", 0x80 | opcode, 127, n)
        try:
            self.writer.write(head + data)
        except Exception:  # noqa: BLE001
            pass

    def send_frame(self, key, msg):
        """Send a video frame; when this page falls behind, skip ahead to a fresh key frame."""
        if self.writer.transport.get_write_buffer_size() > self.MAX_BUFFER:
            self.waiting_key = True   # behind: drop frames until the backlog drains
            return
        if self.waiting_key and not key:
            # Caught up but the key frame we asked for may have been dropped while still
            # behind: ask again (at most once a second) instead of waiting for the next
            # scheduled key frame, which can be 10 s away.
            now = time.monotonic()
            if now - self.asked_key_at > 1.0:
                self.asked_key_at = now
                self.hub.device.reset_video("page waits for a key frame")
            return
        self.waiting_key = False
        self.send(0x2, msg)


async def read_ws_message(reader):
    """Read one complete (possibly fragmented) client message: (opcode, payload)."""
    chunks, first_op = [], None
    while True:
        b1, b2 = await reader.readexactly(2)
        fin, op = b1 & 0x80, b1 & 0x0F
        n = b2 & 0x7F
        if n == 126:
            n = struct.unpack(">H", await reader.readexactly(2))[0]
        elif n == 127:
            n = struct.unpack(">Q", await reader.readexactly(8))[0]
        if n > 1 << 20:
            raise ValueError("message too large")
        mask = await reader.readexactly(4) if b2 & 0x80 else b"\0\0\0\0"
        data = bytearray(await reader.readexactly(n))
        for i in range(n):
            data[i] ^= mask[i & 3]
        if op >= 0x8:  # control frame
            return op, bytes(data)
        if first_op is None:
            first_op = op
        chunks.append(bytes(data))
        if fin:
            return first_op, b"".join(chunks)


def note_message(t, m):
    """Every input in the journal, without what was typed. Not the page's regular questions."""
    if t == "note":   # the page reports: an error, or the message over the picture
        if m.get("k") in ("error", "decoder", "cover", "picture", "stuck"):
            note("page", k=m["k"], m=str(m.get("m", ""))[:300])
    elif t in ("xray", "blank", "health", "rv") or t == "setup" and m.get("a") in ("look", None) or t == "touch" and m.get("a") != TOUCH_DOWN:
        return
    elif t == "wheel":
        if time.monotonic() - journal.wheel_at > 2:
            journal.wheel_at = time.monotonic()
            note("input", t=t)
    else:
        text = m.get("s", m.get("src"))
        note("input", t=t, chars=len(str(text)) if text is not None else None,
             **{k: m[k] for k in ("c", "a", "p", "q", "on", "mode", "v") if isinstance(m.get(k), (str, int))})


INPUTS = ("key", "enter", "text", "touch", "click", "wheel", "search", "launch", "system")


class Web:
    def __init__(self, hub, port, token):
        self.hub, self.port, self.token = hub, port, token
        self.hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
        self.origins = {f"http://{h}" for h in self.hosts}
        hub.web = self

    async def handle(self, reader, writer):
        try:
            request = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 10)
        except Exception:  # noqa: BLE001
            writer.close()
            return
        lines = request.decode("latin-1").split("\r\n")
        try:
            method, target, _ = lines[0].split(" ", 2)
        except ValueError:
            writer.close()
            return
        headers = {}
        for line in lines[1:]:
            if ":" in line:
                k, v = line.split(":", 1)
                headers[k.strip().lower()] = v.strip()
        path, _, query = target.partition("?")
        params = dict(p.split("=", 1) for p in query.split("&") if "=" in p)
        authorized = (headers.get("host") in self.hosts and
                      secrets.compare_digest(params.get("t", "").encode(), self.token.encode()))

        if method == "GET" and path == "/ws" and "websocket" in headers.get("upgrade", "").lower():
            if not authorized or headers.get("origin") not in self.origins:
                return self.respond(writer, 403, b"forbidden")
            accept = base64.b64encode(hashlib.sha1(
                (headers.get("sec-websocket-key", "") + WS_GUID).encode()).digest()).decode()
            writer.write(("HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\n"
                          "Connection: Upgrade\r\nSec-WebSocket-Accept: " + accept + "\r\n\r\n").encode())
            await self.websocket(reader, writer)
            return
        if method == "POST" and path == "/run":
            # Command line scripts (the ftv tool): the reply streams one line per step.
            if not authorized:
                return self.respond(writer, 403, b"forbidden")
            try:
                n = int(headers.get("content-length", "0"))
            except ValueError:
                n = -1
            if not 0 <= n <= 65536:
                return self.respond(writer, 400, b"scripts are limited to 64 KB")
            src = (await reader.readexactly(n)).decode("utf-8", "replace")
            writer.write(b"HTTP/1.1 200 OK\r\nContent-Type: text/plain; charset=utf-8\r\n"
                         b"Cache-Control: no-store\r\nConnection: close\r\n\r\n")

            def out(text):
                if not writer.is_closing():
                    writer.write((text + "\n").encode())
            task = self.hub.start_script(script_shorthand(src), out)
            gone = asyncio.ensure_future(reader.read(1))   # the caller hung up (Ctrl-C)
            await asyncio.wait({task, gone}, return_when=asyncio.FIRST_COMPLETED)
            if not task.done():
                task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                if being_cancelled():
                    raise
            gone.cancel()
            try:
                await writer.drain()
            except ConnectionError:
                pass
            writer.close()
            return
        if method == "GET" and path == "/shot":
            if not authorized:
                return self.respond(writer, 403, b"forbidden")
            if params.get("fast") == "1":
                # A JPEG from the screen reader (no PNG made on the TV): well under a second
                # where `screencap -p` of a detailed picture takes 10 s. For quick checks.
                # Some screens refuse it (the Ambient screensaver): then the PNG below.
                try:
                    w = max(160, min(1920, int(params.get("w", "960"))))
                    d = await self.hub.device.reader.ask(f"shot {w} 85", "img")
                    return self.respond(writer, 200, base64.b64decode(d["img"]), "image/jpeg")
                except Exception as e:  # noqa: BLE001
                    log("quick screenshot refused, sending the PNG:", repr(e)[:120])
            try:
                png = await self.hub.device.screenshot()
            except Exception as e:  # noqa: BLE001
                log("screenshot failed:", repr(e))
                return self.respond(writer, 503, b"The TV did not send a picture")
            name = time.strftime("Fire TV %Y-%m-%d at %H.%M.%S.png")
            return self.respond(writer, 200, png, "image/png",
                                f'Content-Disposition: attachment; filename="{name}"\r\n')
        if method == "GET" and path == "/frames":   # dev/measure: the frames sent to pages lately
            if not authorized:
                return self.respond(writer, 403, b"forbidden")
            return self.respond(writer, 200, json.dumps({
                "now": time.monotonic(), "restarts": self.hub.restarts,
                "viewers": sum(c.visible for c in self.hub.clients), "frames": list(self.hub.frame_log)}).encode(),
                "application/json")
        if method == "GET" and path == "/":
            if not authorized:
                return self.respond(writer, 403, b"This is the server of the Couch Remote app. Open the app instead.")
            return self.respond(writer, 200, PAGE.encode(), "text/html; charset=utf-8")
        return self.respond(writer, 404, b"not found")

    @staticmethod
    def respond(writer, code, body, ctype="text/plain; charset=utf-8", headers=""):
        reason = {200: "OK", 400: "Bad Request", 403: "Forbidden", 404: "Not Found", 503: "Service Unavailable"}[code]
        writer.write((f"HTTP/1.1 {code} {reason}\r\nContent-Type: {ctype}\r\n{headers}"
                      f"Content-Length: {len(body)}\r\nCache-Control: no-store\r\n"
                      "Connection: close\r\n\r\n").encode() + body)
        writer.close()

    async def websocket(self, reader, writer):
        client = WsClient(writer, self.hub)
        dev = self.hub.device
        self.hub.clients.add(client)
        self.hub.update_viewers()
        client.send(0x1, json.dumps({"t": "hello", "run": SERVER_RUN}).encode())
        if dev.codec_string:
            client.send(0x1, json.dumps(dev.cfg_msg()).encode())
        client.send(0x1, json.dumps(dev.apps_msg()).encode())
        client.send(0x1, json.dumps({"t": "quality", "q": dev.quality}).encode())
        client.send(0x1, json.dumps({"t": "stills", "on": dev.stills}).encode())
        client.send(0x1, json.dumps(dev.delay_msg()).encode())
        client.send(0x1, json.dumps({"t": "audio", "mode": dev.audio_mode}).encode())
        client.send(0x1, json.dumps(dev.routes_msg()).encode())
        dev.want_still_again()
        client.send(0x1, json.dumps(dev.fg_msg()).encode())
        client.send(0x1, json.dumps({"t": "sleep", "on": dev.tv_asleep}).encode())
        client.send(0x1, json.dumps({"t": "saver", "on": self.hub.resting}).encode())
        client.send(0x1, json.dumps({"t": "away", "why": dev.away}).encode())
        client.send(0x1, json.dumps(self.hub.setup.msg()).encode())
        running = self.hub.script_task is not None and not self.hub.script_task.done()
        client.send(0x1, json.dumps({"t": "script", "state": "running" if running else "idle"}).encode())
        client.send(0x1, json.dumps({"t": "status", "s": "live" if dev.ctrl_writer else "connecting",
                                     "m": "Connected" if dev.ctrl_writer else "Connecting to the TV..."}).encode())
        dev.reset_video("page opened")  # ask for a fresh key frame for the new viewer
        try:
            while True:
                op, data = await read_ws_message(reader)
                if op == 0x8:
                    break
                if op == 0x9:
                    client.send(0xA, data)
                    continue
                if op != 0x1:
                    continue
                try:
                    m = json.loads(data)
                    if isinstance(m, dict) and m.get("t") == "visible":   # this page in view or not
                        client.visible = bool(m.get("on"))
                        self.hub.update_viewers()
                    elif isinstance(m, dict) and m.get("t") == "record":
                        client.record(bool(m.get("on")))
                    elif client.recorder and m.get("t") in RECORD_TYPES:
                        client.recorder.put(m)      # carries it out too
                    else:
                        self.on_message(m)
                except Exception as e:  # noqa: BLE001
                    log("bad message:", repr(e), exc=e)
        except (asyncio.IncompleteReadError, ConnectionError, ValueError):
            pass
        finally:
            self.hub.clients.discard(client)
            client.record(False)
            self.hub.update_viewers()
            writer.close()

    def on_message(self, m):
        note_message(m.get("t"), m)
        if m.get("t") in INPUTS:
            self.hub.device.in_turn(m, lambda m: Web.act(self, m))
        else:
            Web.act(self, m)

    def act(self, m):
        """Carry out one message."""
        dev, t = self.hub.device, m.get("t")
        num = lambda k: float(m.get(k, 0))  # noqa: E731
        if t in INPUTS:
            dev.note_input()
        if t in ("key", "enter", "touch", "click", "wheel", "search", "launch", "input", "system") and not (
                t == "key" and m.get("c") == KC_DEL):
            dev.grid_at = None   # the highlight may move: find it again before typing
        if t == "key":
            code = int(m["c"])
            code = dev.model_keys.get(code, code)
            if code == KC_DEL and (dev.grid_pending or dev.fg_pkg == LAUNCHER_PKG):
                dev.grid_type("\b")   # in order with letters still being typed
            elif int(m["c"]) == KC_LIVE_TV and dev.tv_asleep:
                dev.more("launch", lambda: dev.open_key(code), after=True)
            elif 0 < code < 400:
                dev.key(code)
        elif t == "text":
            s = str(m.get("s", ""))[:TEXT_LIMIT]
            if s:
                dev.text(s)
        elif t == "touch":
            a = int(m["a"])
            if a in (TOUCH_DOWN, TOUCH_UP, TOUCH_MOVE):
                dev.touch(a, num("x"), num("y"))
        elif t == "click":
            dev.click(num("x"), num("y"))
        elif t == "wheel":
            dev.wheel(num("x"), num("y"), num("dx"), num("dy"), float(m.get("k", 1)) or 1.0)
        elif t == "rv":
            dev.reset_video("page asked")
        elif t == "via":
            dev.set_via(str(m.get("v", "")))
        elif t == "setup":
            self.hub.setup.act(m)
        elif t == "audio":
            dev.set_audio(str(m.get("mode", "")))
        elif t == "showsaver":
            dev.show_saver()
        elif t == "blank":
            dev.more("blank", dev.read_blank)   # the page's picture is black: why?
        elif t == "xray":
            dev.more("xray", dev.read_xray)   # the page asks every 1.5 s while its overlay is on
        elif t == "system":
            name = m.get("a")
            if name in SYSTEM_SCREENS:
                dev.more("system", lambda: dev.open_system(name))
        elif t == "search":
            if not (dev.nav_task and not dev.nav_task.done()):
                dev.nav_task = spawn(dev.open_search(), "search")
        elif t == "stills":
            dev.set_stills(m.get("on"))
        elif t == "shortdelay":
            dev.set_short_delay(m.get("on"))
        elif t == "quality":
            dev.set_quality(str(m.get("q", "")))
        elif t == "allapps":
            # The last list at once, to every asker: a refresh may already be running (then this
            # request starts none), and a refresh that finds no change sends nothing.
            if dev.all_apps:
                self.hub.broadcast_json({"t": "allapps", "apps": dev.all_apps})
            dev.more("allapps", dev.load_apps)
        elif t == "launch":
            dev.launch(str(m.get("p", "")))
        elif t == "inputs":
            dev.more("inputs", dev.load_inputs)
        elif t == "input":
            iid = str(m.get("id", ""))
            dev.more("input", lambda: dev.switch_input(iid))
        elif t == "health":
            dev.more("health", dev.load_health)
        elif t == "info":
            update = bool(m.get("update"))
            dev.more("info", lambda: dev.load_info(update=update), after=update)
        elif t == "raw":
            dev.more("raw", dev.load_raw)
        elif t == "enter":
            dev.take_turn(dev.enter(), "enter")
        elif t == "closeapp":
            dev.more("closeapp", dev.close_app)
        elif t == "uninstall":
            pkg = str(m.get("p", ""))
            if PKG_RE.match(pkg):
                dev.more("uninstall", lambda: dev.uninstall(pkg))
        elif t == "reboot":
            dev.more("reboot", dev.reboot)
        elif t == "run":
            self.hub.start_script(str(m.get("src", ""))[:65536])
        elif t in ("scripts", "savescript", "delscript"):
            reply, name = {"t": "scripts"}, str(m.get("n", ""))
            try:
                if t == "savescript":
                    reply["saved"] = write_script(name, str(m.get("src", "")))
                elif t == "delscript" and saved_script(name):
                    os.remove(os.path.join(SCRIPTS_DIR, saved_script(name) + ".ftv"))
                    reply["gone"] = name
            except (ValueError, OSError) as e:
                reply["err"] = str(e) if isinstance(e, ValueError) else "Could not write the script file"
            reply["list"] = []
            for n in saved_scripts():
                try:
                    reply["list"].append({"n": n, "s": read_script(n)})
                except OSError:
                    pass
            self.hub.broadcast_json(reply)
        elif t == "stopscript":
            if self.hub.script_task and not self.hub.script_task.done():
                self.hub.script_task.cancel()


# ------------------------------------------------------------------------- page

PAGE = r"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<title>Couch Remote</title>
<meta name="viewport" content="width=device-width, initial-scale=1">
<style>
  :root { color-scheme: dark; --bg:#0e0f12; --panel:#17191e; --btn:#24272e; --btn2:#2e323b;
          --text:#e8e9ec; --muted:#8a8f99; --accent:#4fb3e8; }
  * { box-sizing: border-box; }
  html, body { margin:0; height:100%; background:var(--bg); color:var(--text);
               font: 13px/1.3 -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif; }
  body { display:flex; }
  body.notapp { align-items:center; justify-content:center; color:var(--muted); font-size:15px; }
  #stage { flex:1; display:flex; flex-direction:column; min-width:0; }
  #bar { display:flex; flex-wrap:wrap; row-gap:6px; gap:12px; align-items:center; padding:8px 14px; color:var(--muted); }
  #bar b { color:var(--text); font-weight:600; }
  #fg { cursor:pointer; }
  #dot { width:8px; height:8px; border-radius:50%; background:#a33; }
  #dot.live { background:#3c9; } #dot.connecting { background:#db3; }
  .seg { display:flex; border:1px solid var(--btn2); border-radius:8px; overflow:hidden; }
  .seg button { background:none; border:0; color:var(--muted); padding:4px 10px; cursor:pointer; font:inherit; }
  .seg button.on { background:var(--btn2); color:var(--text); }
  .srow[hidden] { display:none; }
  #via { margin-left:-8px; }
  #rate.sharp { color:var(--accent); font-weight:600; }
  /* settings popover: connection, clicks, picture size, still screens */
  #setwrap { margin-left:auto; position:relative; display:flex; gap:8px; }
  #settings { position:absolute; right:0; top:calc(100% + 8px); z-index:10; display:none; min-width:330px;
              background:var(--panel); border:1px solid #2c3038; border-radius:12px; padding:6px 14px;
              box-shadow:0 14px 36px rgba(0,0,0,.6); }
  #settings.open { display:block; }
  .srow { display:flex; align-items:center; justify-content:space-between; gap:16px; padding:9px 0; }
  .srow + .srow { border-top:1px solid #23262d; }
  .srow > span { color:var(--muted); }
  #qnote { color:var(--muted); font-size:11.5px; text-align:right; margin:-3px 0 8px; }
  #routes.fixed { display:none; }
  #routes button { display:flex; align-items:center; gap:6px; }
  /* each route's dot: can it reach the TV (green yes, red no, ring while checking); the highlight is the one in use */
  #routes button::before { content:""; width:6px; height:6px; border-radius:50%; box-sizing:border-box; border:1px solid #6a707b; }
  #routes button.up::before { background:#3c9; border-color:#3c9; }
  #routes button.down::before { background:#e5534b; border-color:#e5534b; }

  #routes button.off { opacity:.4; cursor:not-allowed; }
  #routes button.unset::before { display:none; }
  #view { flex:1; display:flex; align-items:flex-start; justify-content:center; min-height:0; padding:0 14px 14px; }
  #pic { position:relative; }
  canvas { display:block; background:#000; border-radius:6px; cursor:pointer;
           outline:none; touch-action:none; }
  .tog { background:none; border:1px solid var(--btn2); border-radius:8px; color:var(--muted);
         padding:4px 10px; cursor:pointer; font:inherit; }
  .tog.on { background:var(--btn2); color:var(--text); }
  /* What there is to say instead of a picture (showCover() in the page). Clicks pass through to the
     TV, except on its buttons. .covered hides a picture that is only the last one there was. */
  #cover { position:absolute; left:50%; top:50%; transform:translate(-50%,-50%); display:none; width:min(400px,86%);
           text-align:center; color:var(--muted); font-size:14px; line-height:1.45; pointer-events:none;
           background:rgba(0,0,0,.8); padding:14px 18px; border-radius:16px; }
  #cover.on { display:block; }
  #cover svg { width:34px; height:34px; }
  #cover b { display:block; margin:10px 0 4px; color:var(--text); font-size:15px; font-weight:600; }
  #cover div { display:flex; justify-content:center; gap:10px; margin-top:14px; min-height:36px; }
  #cover div:empty { display:none; }
  #cover button { background:var(--btn2); border:0; border-radius:16px; color:var(--text); cursor:pointer;
                  font:inherit; font-weight:600; padding:8px 22px; pointer-events:auto; }
  #cover button:hover { background:#3a3f49; }
  #view.covered canvas { filter:brightness(0); }
  /* the guided setup: over everything, one step open at a time (showSetup() in the page) */
  #setup { position:fixed; inset:0; z-index:20; display:none; overflow-y:auto; padding:24px; background:var(--bg);
           -webkit-user-select:text; user-select:text; }
  #setup.on { display:flex; }
  #setup .card { position:relative; width:min(520px,100%); margin:auto; background:var(--panel); border:1px solid #2c3038;
                 border-radius:16px; padding:24px 26px 22px; font-size:13.5px; line-height:1.5; }
  #setup h1 { margin:0 28px 4px 0; font-size:20px; font-weight:650; }
  #setup .lead { margin:0 0 14px; color:var(--muted); }
  #setup .x { position:absolute; top:18px; right:18px; background:none; border:0; color:var(--muted); cursor:pointer; padding:4px; border-radius:8px; }
  #setup .x:hover { color:var(--text); background:var(--btn); }
  #setup .x svg.i { width:18px; height:18px; display:block; }
  #setup .st { display:flex; gap:12px; padding:12px 0; border-top:1px solid #23262d; }
  #setup .st > i { flex:none; width:22px; height:22px; border-radius:50%; background:var(--btn2); color:var(--text); text-align:center;
                   font-size:12px; font-weight:600; font-style:normal; line-height:22px; }
  #setup .st.ok > i { background:#2c8f63; color:#fff; }
  #setup .st.later { opacity:.45; }
  #setup .st > div { flex:1; min-width:0; }
  #setup .st b { font-weight:600; }
  #setup .st p, #setup .st ol { margin:4px 0 0; color:#b9bec8; }
  #setup .st ol { padding-left:18px; }
  #setup .st li + li { margin-top:3px; }
  #setup .st small { display:block; margin-top:6px; color:var(--muted); font-size:12px; }
  #setup a { color:var(--accent); }
  #setup .go { display:flex; flex-wrap:wrap; gap:8px; margin-top:11px; align-items:center; }
  #setup .go button, #setup .tvs button { background:var(--btn2); border:0; border-radius:9px; color:var(--text); cursor:pointer; font:inherit;
                      font-weight:600; padding:7px 14px; }
  #setup .go button:hover, #setup .tvs button:hover { background:#3a3f49; }
  #setup .go button.main { background:var(--accent); color:#0c1a22; }
  #setup .go button.main:hover { filter:brightness(1.08); }
  #setup .go button.plain { background:none; color:var(--muted); padding:7px 6px; }
  #setup .tvs { margin-top:10px; display:grid; gap:6px; }
  #setup .tvs div { display:flex; align-items:center; justify-content:space-between; background:#1f2229; border-radius:9px; padding:7px 7px 7px 13px; }
  #setup input { background:#22252c; border:1px solid #2c3038; border-radius:9px; color:var(--text); padding:7px 10px; font:inherit; width:190px; outline:none; }
  #setup input:focus { border-color:var(--accent); }
  #setup .busy { display:flex; gap:9px; align-items:center; margin-top:10px; color:var(--text); }
  #setup .busy::before { content:""; width:13px; height:13px; border:2px solid var(--btn2); border-top-color:var(--accent); border-radius:50%; animation:turn .8s linear infinite; }
  @keyframes turn { to { transform:rotate(360deg); } }
  #setup .err { margin-top:10px; color:#f0b04a; }
  #setup button:focus-visible { outline:2px solid var(--accent); outline-offset:2px; }
  /* System X-Ray: what the picture, processor, memory and network are doing. Under the picture when
     the window has room there, else over its top left corner (clicks pass through). */
  #xray { position:absolute; top:10px; left:10px; z-index:3; display:none; gap:20px; padding:9px 13px;
          background:rgba(12,14,18,.84); border:1px solid rgba(255,255,255,.08); border-radius:10px;
          color:#e8ebf0; font-size:11px; line-height:1.35; pointer-events:none; backdrop-filter:blur(6px); }
  #xray.on { display:flex; }
  #xray.below { top:calc(100% + 10px); left:0; right:0; background:var(--panel); border-color:#23262d; }
  #xray.below .g { flex:1 1 0; }
  #xray .g { display:flex; flex-direction:column; gap:2px; min-width:104px; }
  #xray .h { font-size:9.5px; font-weight:600; letter-spacing:.09em; color:#8a93a6; }
  #xray .big { font-size:16px; font-weight:600; font-variant-numeric:tabular-nums; white-space:nowrap; }
  #xray .big small { font-size:11px; font-weight:500; color:#aab2c0; }
  #xray .s { color:#aab2c0; font-variant-numeric:tabular-nums; white-space:nowrap; overflow:hidden; text-overflow:ellipsis; }
  #xray .bad { color:#f0b04a; }
  #xray .bar { display:flex; width:100%; height:5px; margin:4px 0 5px; border-radius:3px; overflow:hidden; background:#343a46; }
  #xray .bar i { display:block; height:100%; }
  #xray svg { display:block; width:100%; height:14px; overflow:visible; }
  #xray polyline { fill:none; stroke:#6ea8ff; stroke-width:1.5; vector-effect:non-scaling-stroke; stroke-linejoin:round; }
  #xray .sig { display:inline-flex; align-items:flex-end; gap:2px; height:11px; margin-right:5px; }
  #xray .sig i { width:3px; background:#4a5160; border-radius:1px; }
  #xray .sig i.on { background:#e8ebf0; }
  #nav { position:absolute; left:50%; bottom:16px; transform:translateX(-50%); background:rgba(20,22,27,.9);
         padding:6px 12px; border-radius:16px; color:var(--text); display:none; }
  /* ---- remote: modelled on the real one (brushed dark body, round keys, teal mic) */
  #remote { width:262px; background:var(--panel); padding:14px 14px 12px; overflow:hidden; border-left:1px solid #000;
            position:relative;
            display:flex; justify-content:center; }
  /* The whole remote is scaled (zoom) to fit the window height; see fitRemote(). */
  #rwrap { display:flex; flex-direction:column; gap:12px; align-items:center; height:max-content; }
  #rwrap > * { flex-shrink:0; }
  .chips { display:flex; gap:8px; }
  .chip { background:#22252c; color:var(--muted); border:1px solid #2c3038; border-radius:14px; padding:4px 11px;
          font:500 11px/1 inherit; cursor:pointer; display:flex; align-items:center; gap:5px; }
  .chip:hover { color:var(--text); border-color:#3a3f49; }
  .chip svg { width:13px; height:13px; }
  /* Sound chip: a small menu with the three choices */
  #soundwrap { position:relative; }
  #soundbtn.open { color:var(--text); border-color:#3a3f49; }
  #soundmenu { position:absolute; top:calc(100% + 6px); left:50%; transform:translateX(-50%); z-index:6; display:none;
               flex-direction:column; gap:2px; width:200px; padding:4px; background:var(--panel); border:1px solid #2c3038;
               border-radius:11px; box-shadow:0 12px 30px rgba(0,0,0,.6); }
  #soundmenu.open { display:flex; }
  #soundmenu button { background:none; border:0; color:var(--text); text-align:left; padding:7px 10px; border-radius:8px;
                      cursor:pointer; font:500 12px/1.25 inherit; display:flex; flex-direction:column; gap:2px; }
  #soundmenu button small { color:var(--muted); font-weight:400; font-size:10.5px; }
  #soundmenu button:hover { background:var(--btn); }
  #soundmenu button.on { background:#343944; }
  .body { width:212px; border-radius:38px; padding:22px 18px 26px; display:flex; flex-direction:column; gap:15px;
          background:
            repeating-linear-gradient(90deg, rgba(255,255,255,.018) 0 1px, rgba(0,0,0,.025) 1px 3px),
            linear-gradient(180deg, #2b2c30 0%, #1d1e21 55%, #19191c 100%);
          box-shadow: 0 18px 40px rgba(0,0,0,.55), inset 0 1px 0 rgba(255,255,255,.07), inset 0 -2px 6px rgba(0,0,0,.5); }
  .swap { align-self:center; margin:1px 0 -12px; padding:7px 14px; border-radius:14px; border:1px solid #454a55; background:none;
          color:#c3c8d1; font:600 11.5px/1 inherit; cursor:pointer; }
  .swap:hover { color:#fff; border-color:#6a7180; background:rgba(255,255,255,.05); }
  .body .row { display:flex; justify-content:space-between; align-items:center; }
  .body .row.c { justify-content:center; }
  svg.i { width:22px; height:22px; fill:none; stroke:currentColor; stroke-width:2; stroke-linecap:round; stroke-linejoin:round; }
  svg.i .f { fill:currentColor; stroke:none; }
  .k { width:50px; height:50px; border-radius:50%; border:0; color:#eceef2; cursor:pointer; padding:0;
       display:flex; align-items:center; justify-content:center; user-select:none; -webkit-user-select:none;
       background: radial-gradient(circle at 50% 30%, #3a3b40 0%, #26272b 55%, #1b1b1e 100%);
       box-shadow: 0 3px 6px rgba(0,0,0,.55), 0 1px 0 rgba(255,255,255,.05), inset 0 1px 0 rgba(255,255,255,.09);
       transition: transform .06s, filter .12s; font:600 11px/1.05 inherit; }
  .k:hover { filter:brightness(1.18); }
  .k:active, .k.down { transform:translateY(1px) scale(.96); box-shadow: 0 1px 2px rgba(0,0,0,.6), inset 0 1px 3px rgba(0,0,0,.5); }
  .k[disabled] { opacity:.38; cursor:default; filter:none; }
  .k.power { color:#ff6b5e; }
  .k.mic { width:58px; height:58px; color:#073238;
           background: radial-gradient(circle at 50% 30%, #6fd3dc 0%, #3eb3bf 60%, #2c96a1 100%); }
  .k.mic svg.i { width:26px; height:26px; }
  /* D-pad */
  .ring { position:relative; width:176px; height:176px; border-radius:50%; margin:2px auto;
          background: radial-gradient(circle at 50% 35%, #34353a 0%, #232428 60%, #19191c 100%);
          box-shadow: 0 6px 14px rgba(0,0,0,.6), inset 0 1px 0 rgba(255,255,255,.08), inset 0 -3px 8px rgba(0,0,0,.45); }
  .ring > * { position:absolute; background:none; border:0; color:#9fa4ad; cursor:pointer; width:56px; height:56px;
                 display:flex; align-items:center; justify-content:center; padding:0; border-radius:50%; }
  .ring > :hover { color:#fff; }
  .ring > :active { color:var(--accent); }
  .ring .u { top:2px; left:60px; } .ring .d { bottom:2px; left:60px; }
  .ring .l { left:2px; top:60px; } .ring .r { right:2px; top:60px; }
  .ring .ok { left:48px; top:48px; width:80px; height:80px; color:#d9dce1; font:600 12px/1 inherit; letter-spacing:.08em;
              background: radial-gradient(circle at 50% 30%, #2f3034 0%, #1e1f22 70%);
              box-shadow: 0 0 0 3px #151518, 0 0 0 4px rgba(255,255,255,.05), inset 0 2px 4px rgba(255,255,255,.06), 0 4px 10px rgba(0,0,0,.5); }
  .ring .ok:active { transform:scale(.97); color:var(--accent); }
  /* rockers */
  .rocker { display:flex; flex-direction:column; align-items:center; gap:5px; }
  .rocker .lbl { color:#c9ccd2; font:700 10px/1 inherit; letter-spacing:.08em; }
  .rocker .pill { display:flex; flex-direction:column; justify-content:space-between; width:50px; height:132px;
                  border-radius:25px; padding:4px 0;
                  background: linear-gradient(180deg, #34353a, #1f2023);
                  box-shadow: 0 3px 6px rgba(0,0,0,.55), inset 0 1px 0 rgba(255,255,255,.09); }
  .rocker .pill > :not(.dots) { background:none; border:0; color:#eceef2; width:50px; height:58px; cursor:pointer;
                         display:flex; align-items:center; justify-content:center; padding:0; border-radius:25px; }
  .rocker .pill button:hover { background:rgba(255,255,255,.05); }
  .rocker .pill button:active { color:var(--accent); }
  .rocker .dots { color:#666a72; font-size:9px; letter-spacing:2px; text-align:center; line-height:1; }
  .mid { display:flex; flex-direction:column; gap:14px; align-items:center; }
  /* brand-coloured text labels for the app keys */
  .k.app { font-weight:800; font-size:10.5px; letter-spacing:-.01em; }
  .k.app.big { width:54px; height:54px; }
  .k .nf { color:#e50914; font-size:9.5px; letter-spacing:0; transform:scaleY(1.2); }
  .k .pv { color:#e9f3ff; font-size:10px; line-height:.95; text-align:center; }
  .k .pv small { display:block; color:#00a8e1; font-size:8.5px; }
  .k .ds { color:#f2f5ff; font-size:10.5px; font-style:italic; }
  .k .yt { color:#fff; font-size:10px; letter-spacing:-.02em; }
  .k.app.wide { width:80px; height:42px; border-radius:21px; }
  .k.app img { width:100%; height:100%; border-radius:inherit; object-fit:cover; }
  .k.app b { font-size:10px; line-height:1.05; max-width:46px; overflow:hidden; text-overflow:ellipsis; }
  .k.app.none { opacity:.38; }   /* not on this TV */
  .k.app.empty { color:#6a707b; background:none; box-shadow:inset 0 0 0 1.5px #3a3f49; }
  .k.app.empty svg.i { width:18px; height:18px; }
  /* volume across, on the smaller remotes */
  .vol { display:flex; align-items:center; justify-content:space-between; width:114px; height:50px; border-radius:25px;
         background:linear-gradient(180deg, #34353a, #1f2023); box-shadow:0 3px 6px rgba(0,0,0,.55), inset 0 1px 0 rgba(255,255,255,.09); }
  .vol > :not(span) { background:none; border:0; color:#eceef2; width:42px; height:50px; padding:0; display:flex; align-items:center;
                justify-content:center; cursor:pointer; border-radius:25px; }
  .vol button:hover { background:rgba(255,255,255,.05); } .vol button:active { color:var(--accent); }
  .vol span { color:#c9ccd2; font:700 10px/1 inherit; letter-spacing:.08em; }
  /* choosing a remote (setup, "Remote"): each one drawn small */
  #setup.wide .card { width:min(860px,100%); }
  #remotes { display:flex; flex-wrap:wrap; gap:12px; justify-content:center; align-items:stretch; margin:16px 0 4px; }
  #remotes button { background:none; border:1.5px solid transparent; border-radius:16px; color:var(--text); cursor:pointer; font:inherit;
                    padding:12px 11px 10px; display:flex; flex-direction:column; align-items:center; gap:9px; width:146px; }
  #remotes button:hover { background:var(--btn); }
  #remotes button.on { border-color:var(--accent); background:#1d2229; }
  #remotes .pic { zoom:.5; flex:1; pointer-events:none; } #remotes .pic i { font-style:normal; }
  #remotes b { font-weight:600; } #remotes small { color:var(--muted); font-size:11.5px; margin-top:-7px; min-height:15px; }
  #pickbar { display:flex; align-items:center; gap:8px; background:#1d2f3a; border-radius:10px; padding:8px 8px 8px 12px; margin-bottom:10px; }
  #pickbar span { flex:1; } #pickbar button { background:var(--btn2); border:0; border-radius:8px; color:var(--text); cursor:pointer; font:inherit; padding:5px 10px; }
  .tog svg.i { width:16px; height:16px; display:block; }
  #shot { padding:4px 8px; }
  /* ---- "More" panel: slides over the remote */
  #more { position:absolute; inset:0; background:var(--panel); z-index:5; display:none; flex-direction:column;
          gap:12px; padding:14px 12px 12px; }
  #more.open { display:flex; }
  #more .head { display:flex; align-items:center; gap:8px; }
  #more .seg { flex:1; }
  #more .seg button { flex:1; padding:6px 0; }
  #more .x { background:none; border:0; color:var(--muted); cursor:pointer; padding:4px; display:flex; border-radius:8px; }
  #more .x:hover { color:var(--text); background:var(--btn); }
  #more .x svg.i { width:18px; height:18px; }
  #more .pane { flex:1; min-height:0; overflow-y:auto; display:none; }
  #more .pane.on { display:block; }
  #infobox, #proplist { -webkit-user-select:text; user-select:text; }
  #propq { margin-top:4px; }
  #topics { display:flex; flex-wrap:wrap; gap:6px; margin-bottom:6px; }
  #topics .srcbtn.on { background:var(--accent); border-color:var(--accent); color:#0c1a22; }
  .isec { border-bottom:1px solid #23262d; }
  .isec summary { display:flex; align-items:center; gap:10px; padding:9px 2px; cursor:pointer; list-style:none; }
  .isec summary::-webkit-details-marker { display:none; }
  .isec summary small { margin-left:auto; color:var(--muted); font-size:12px; text-align:right; }
  .isec summary::after { content:""; flex:none; width:6px; height:6px; margin:0 4px 3px 0; border:solid var(--muted); border-width:0 1.5px 1.5px 0; transform:rotate(45deg); }
  .isec[open] summary::after { transform:rotate(-135deg); margin-bottom:-3px; }
  .isec[open] summary small { visibility:hidden; }
  .isec summary:hover small { color:var(--text); }
  .isec .stat { margin-left:12px; } .isec .stat:last-child { border-bottom:0; margin-bottom:6px; }
  #propcount { display:flex; justify-content:space-between; align-items:center; gap:8px; }
  #propcount button { background:none; border:0; color:var(--accent); cursor:pointer; font:inherit; }
  #proplist .sect { margin:12px 2px 4px; }
  .prop s { color:#6f7480; }
  #propcount { color:var(--muted); font-size:11.5px; padding:6px 2px 2px; }
  .prop { display:flex; justify-content:space-between; gap:12px; padding:7px 6px; margin:0 -4px; border-bottom:1px solid #23262d;
          cursor:pointer; border-radius:6px; }
  .prop:hover { background:#1f2229; }
  .prop .pname { min-width:0; overflow-wrap:anywhere; }
  .prop small { display:block; color:#6f7480; font:10px/1.4 ui-monospace, SFMono-Regular, Menlo, monospace; word-break:break-all; }
  .prop .pval { max-width:48%; text-align:right; overflow-wrap:anywhere; display:-webkit-box; -webkit-box-orient:vertical;
                -webkit-line-clamp:4; overflow:hidden; }
  .prop mark { background:#3d4a5e; color:inherit; border-radius:2px; }
  .prop .pval.unset { color:#6f7480; }
  #appq, #propq { width:100%; background:#22252c; border:1px solid #2c3038; border-radius:9px; color:var(--text);
          padding:7px 10px; font:inherit; margin-bottom:10px; outline:none; }
  #appq:focus { border-color:#4a505c; }
  .apps { display:grid; grid-template-columns:repeat(3, 1fr); gap:8px 4px; }
  .appitem { background:none; border:0; color:var(--text); cursor:pointer; display:flex; flex-direction:column; align-items:center;
         gap:5px; padding:7px 2px 6px; border-radius:10px; font:inherit; font-size:11px; min-width:0; }
  .appitem:hover { background:var(--btn); }
  .appitem img, .appitem .ph { width:44px; height:44px; border-radius:11px; }
  .appitem .ph { background:var(--btn2); display:flex; align-items:center; justify-content:center; font-size:18px; font-weight:700; }
  .appitem span { max-width:100%; overflow:hidden; display:-webkit-box; -webkit-box-orient:vertical; -webkit-line-clamp:2;
                  line-height:1.25; overflow-wrap:anywhere; }
  /* System buttons: Fire TV's own screens, drawn as line icons on blue tiles so they stand apart from apps */
  #syslist { display:flex; flex-wrap:wrap; justify-content:center; gap:8px 4px; }   /* two rows, the second centred */
  #syslist.none { display:none; }
  .sysitem { padding-left:0; padding-right:0; width:calc((100% - 8px) / 3); }   /* the apps' columns */
  .sysitem b { width:40px; height:40px; border-radius:10px; display:flex; align-items:center; justify-content:center;
               background:linear-gradient(160deg, #2c3756, #1c2336); border:1px solid #3d4c78; color:#aec0ff; }
  .sysitem span { color:#b8c4ea; }
  #p-apps > .sect:first-of-type { margin-top:14px; }
  #p-apps [hidden], #p-tv [hidden] { display:none; }
  #sources .none { color:var(--muted); font-size:12px; align-self:center; padding-left:2px; }
  .sysitem:hover b { border-color:#5d70a8; }
  .sysitem[hidden] { display:none; }
  /* right-click on an app: uninstall (or why not) */
  #appmenu { position:fixed; z-index:8; display:none; flex-direction:column; gap:10px; width:230px; padding:12px;
             background:var(--panel); border:1px solid #2c3038; border-radius:11px; box-shadow:0 12px 30px rgba(0,0,0,.6);
             font-size:12.5px; line-height:1.4; }
  #appmenu.open { display:flex; }
  #appmenu .row { display:flex; gap:6px; justify-content:flex-end; }
  #appmenu button { background:var(--btn); border:1px solid #2c3038; border-radius:8px; color:var(--text);
                    padding:6px 12px; font:inherit; cursor:pointer; }
  #appmenu button:hover { border-color:#3a3f49; }
  #appmenu #appdo { background:#5a1d19; border-color:#8a2b24; color:#fff; }
  .note { grid-column:1/-1; color:var(--muted); text-align:center; padding:18px 6px; font-size:12px; }
  .rowbtn { width:100%; display:flex; align-items:center; justify-content:space-between; gap:8px; margin-bottom:8px;
            background:#22252c; border:1px solid #2c3038; border-radius:10px; color:var(--text); padding:10px 12px;
            cursor:pointer; font:inherit; text-align:left; }
  .rowbtn:hover { border-color:#3a3f49; background:#272a31; }
  .rowbtn small { color:var(--muted); font-size:11px; text-align:right; }
  #closeapp { margin-top:4px; }
  #closeapp[hidden] + .sect { margin-top:4px; }
  #reboot { margin-top:18px; }
  .stat .more { cursor:pointer; border-bottom:1px dotted #5a606c; }
  #infohead .sect { margin:0; } #infosaved { margin-left:auto; }
  #infohead { display:flex; align-items:center; gap:10px; margin:20px 2px 4px;
              color:var(--muted); font-size:11.5px; }
  #infohead:not(.on) { display:none; }
  #infoupd { background:var(--btn); color:var(--text); border:1px solid #2c3038; border-radius:7px; padding:3px 10px;
             font:inherit; cursor:pointer; }
  #infoupd:hover { border-color:#3a3f49; }
  #infoupd:disabled { opacity:.5; cursor:default; }
  .rowbtn.danger { color:#ff8a7e; }
  .rowbtn.danger.armed { background:#5a1d19; border-color:#8a2b24; color:#fff; }
  .rowbtn.danger.armed small { color:#f3c3bd; }
  .stat { display:flex; flex-wrap:wrap; justify-content:space-between; gap:10px; padding:8px 2px; border-bottom:1px solid #23262d; }
  .stat .use { flex-basis:100%; height:4px; margin-top:-3px; border-radius:2px; background:#2a2e37; overflow:hidden; }
  .stat .use b { display:block; height:100%; border-radius:2px; background:#4d7ea0; }
  .stat .use.low b { background:#e0a13a; }
  .stat span:first-child { color:var(--muted); white-space:nowrap; }
  .stat span:last-child { text-align:right; }
  .sect { color:var(--muted); font-size:10.5px; font-weight:600; letter-spacing:.08em; text-transform:uppercase; margin:18px 2px 8px; }
  /* picture only: the Mac app's expand button hides the remote; the window stays as it is */
  body.picfs #remote { display:none; }
  body.picfs #view { padding:0; align-items:center; }
  body.picfs canvas { border-radius:0; }
  /* Apps tab: Live TV and HDMI inputs as small chips above the apps */
  #sources { display:flex; flex-wrap:wrap; gap:6px; }
  .srcbtn { background:#22252c; color:var(--text); border:1px solid #2c3038; border-radius:14px; padding:5px 11px;
            font:500 11.5px/1 inherit; cursor:pointer; }
  .srcbtn:hover { border-color:#3a3f49; }
  .srcbtn.dim { color:var(--muted); opacity:.55; }
  /* TV and Script tabs: the side panel widens while one is open */
  body.widepanel #remote { width:440px; }
  #more #p-script.on { display:flex; flex-direction:column; gap:8px; }
  #scr { width:100%; min-height:150px; height:38%; resize:vertical; background:#111318; color:var(--text);
         border:1px solid #2c3038; border-radius:9px; padding:8px 10px; outline:none;
         font:12px/1.45 ui-monospace, SFMono-Regular, Menlo, monospace; }
  #scr:focus { border-color:#4a505c; }
  #scrrun { margin:0; justify-content:center; gap:10px; font-weight:600; }
  #scrrun.running { background:#3a2a1a; border-color:#6b4a24; color:#ffcf99; }
  #scrrun small { font-weight:400; }
  #scrout { flex:1; min-height:60px; margin:0; overflow:auto; white-space:pre-wrap; color:#b9bec8;
            font:11px/1.45 ui-monospace, SFMono-Regular, Menlo, monospace; }
  #scrout .err { color:#ff8a7e; } #scrout .ok { color:#7fd6a5; }
  #scrrow { display:flex; gap:8px; }
  #scrrow .rowbtn { margin:0; }
  #scrrun { flex:1; }
  #scrhead { display:flex; gap:6px; }
  #scrpick, #scrname { flex:1; min-width:0; background:#22252c; color:var(--text); border:1px solid #2c3038; border-radius:8px;
                       padding:6px 8px; font:inherit; outline:none; }
  #scrname, #scrhead.naming #scrpick, #scrhead.naming #scrdel { display:none; }
  #scrhead.naming #scrname { display:block; }
  #scrhead button { background:var(--btn); color:var(--text); border:1px solid #2c3038; border-radius:8px; padding:5px 12px;
                    font:inherit; cursor:pointer; }
  #scrhead button:hover { border-color:#3a3f49; }
  #scrhead button:disabled { opacity:.45; cursor:default; }
  #scrhead button.armed { background:#5a1d19; border-color:#8a2b24; color:#fff; }
  #scrhead button[hidden] { display:none; }
  #recbtn { width:auto; font-size:12px; justify-content:center; }
  #recbtn::before, #recpill::before { content:""; width:8px; height:8px; border-radius:50%; background:#e5534b; }
  #recpill { display:none; align-items:center; gap:7px; background:#3a1a18; border:1px solid #8a2b24; border-radius:14px;
             color:#ffd9d5; padding:4px 12px; font:inherit; cursor:pointer; }
  body.recording #recpill { display:flex; }
  #guidebtn { width:auto; color:var(--muted); font-size:12px; }
  /* syntax guide: replaces the editor while it is open */
  #p-script.guide > :not(#guide) { display:none; }
  #guide { display:none; overflow-y:auto; flex:1; padding:0 4px 20px; color:#c9cdd5; font-size:12.5px; line-height:1.5; }
  #p-script.guide #guide { display:block; }
  #guide .top { position:sticky; top:0; background:var(--panel); padding:2px 0 8px; display:flex; align-items:center; gap:8px; }
  #guide .top button { background:none; border:0; color:var(--accent); cursor:pointer; font:inherit; padding:2px 0; }
  #guide h3 { font-size:15px; margin:4px 0 6px; color:var(--text); }
  #guide h4 { font-size:11px; letter-spacing:.08em; text-transform:uppercase; color:var(--muted); margin:20px 0 6px; }
  #guide p { margin:0 0 8px; }
  #guide code, #guide pre { font-family:ui-monospace, SFMono-Regular, Menlo, monospace; font-size:11.5px; }
  #guide code { background:#22252c; border-radius:4px; padding:1px 5px; color:#e8e9ec; }
  #guide pre { background:#111318; border:1px solid #2c3038; border-radius:8px; padding:8px 10px; margin:0 0 10px;
               white-space:pre-wrap; color:#e8e9ec; line-height:1.5; }
  #guide pre .c { color:#7d828c; }
  #guide table { width:100%; border-collapse:collapse; margin:0 0 10px; }
  #guide td { padding:5px 4px; border-bottom:1px solid #23262d; vertical-align:top; }
  #guide td:first-child { white-space:nowrap; width:1%; padding-right:12px; }
  #guide ul { margin:0 0 8px; padding-left:18px; }
  #guide kbd { background:var(--btn); border-radius:4px; padding:0 4px; font-size:11px; }
  #guide li { margin-bottom:3px; }
  #keys { border-top:1px solid #23262d; }
  #keys summary { color:var(--muted); padding:10px 0; cursor:pointer; list-style:none; display:flex; justify-content:space-between; }
  #keys summary::-webkit-details-marker { display:none; }
  #keys summary::after { content:""; width:6px; height:6px; margin:4px 4px 0 0; border:solid var(--muted); border-width:0 1.5px 1.5px 0; transform:rotate(45deg); }
  #keys[open] summary::after { transform:rotate(-135deg); margin-top:7px; }
  #keys summary:hover { color:var(--text); }
  #help { display:grid; grid-template-columns:max-content 1fr max-content max-content; gap:6px 8px; align-items:center;
          color:var(--muted); font-size:11.5px; padding:8px 0 10px; white-space:nowrap; }
  #help kbd.m { background:none; border:1px solid #3a3f49; }   /* mouse actions: outlined, keys filled */
  #help kbd.m:first-of-type { margin-top:4px; }
  #help kbd { justify-self:start; background:var(--btn); color:var(--text); border-radius:4px; padding:1px 5px;
              font-size:10.5px; font-family:inherit; white-space:nowrap; }
  #settings .sect { margin:14px 0 0; }
  #settings .sect:first-child { margin-top:8px; }
  .srow.sub > span { padding-left:14px; position:relative; font-size:12.5px; }   /* options of the row above */
  .srow.sub > span::before { content:""; position:absolute; left:2px; top:-2px; width:7px; height:9px;
                             border-left:1px solid #3a3f49; border-bottom:1px solid #3a3f49; border-bottom-left-radius:3px; }
</style></head>
<body>
<div id="stage">
  <div id="bar"><span id="dot"></span><span id="status">Starting...</span><span id="via"></span>
    <span>&middot; <b id="fg">-</b></span>
    <span>&middot; <span id="rate" title="Frames per second. The TV only sends a new frame when something on screen moves, so a still screen shows 0.">0 fps</span></span>
    <button id="recpill" title="Stop recording and show the script">Recording: stop</button>
  <div id="setwrap">
      <button id="setbtn" class="tog" title="Connection and picture settings"><i data-i="sliders"></i></button>
      <button id="shot" class="tog" title="Save a full-resolution screenshot to Downloads (copy-protected video shows black)"><i data-i="camera"></i></button>
      <button id="fs" class="tog" title="Hide the remote (Esc brings it back)"><i data-i="expand"></i></button>
      <div id="settings">
        <div class="srow" id="routerow"><span>Route</span>
          <div id="routes" class="seg" title="How this Mac reaches the TV. Click to prefer a route; the other one stays as the fallback.">
          <button data-r="home">Home network</button><button data-r="tailscale">Tailscale</button></div></div>
        <div class="srow"><span>Setup</span>
          <div class="seg"><button data-setup="tv" title="Connect another TV, or this one at its new address">TV</button><button
            data-setup="away" title="Reach the TV away from home">Tailscale</button></div></div>
        <div class="sect">Picture</div>
        <div class="srow"><span>Size</span>
          <div id="quality" class="seg" title="The TV encodes video in software: smaller pictures move more smoothly.">
          <button data-q="sharp" title="1080p video">1080p</button><button data-q="balanced" title="720p video">720p</button><button data-q="smooth" title="540p video (best with sharp stills)">540p</button></div></div>
        <div id="qnote"></div>
        <div class="srow sub" id="delayrow"><span>Shorten delay</span>
          <div id="delayseg" class="seg" title="Send fewer frames, so the picture stays closer to what the TV shows. It moves about as smoothly.">
          <button data-d="0">Off</button><button data-d="1">On</button></div></div>
        <div class="srow sub" id="stillsrow"><span>When nothing moves</span>
          <div id="stills" class="seg" title="When nothing moves, replace the video with a full-resolution screenshot">
          <button data-s="0">Video</button><button data-s="1">Sharp still</button></div></div>
        <div class="srow"><span>System X-Ray</span>
          <div id="xrayseg" class="seg" title="What the picture, processor, memory and network are doing, live (X-Ray can stay off on the TV)">
          <button data-x="0">Off</button><button data-x="1">On</button></div></div>
        <details id="keys"><summary>Keyboard and mouse</summary>
        <div id="help">
          <kbd>&larr;&uarr;&rarr;&darr;</kbd><span>D-pad</span><kbd>Esc</kbd><span>Back</span>
          <kbd>Enter</kbd><span title="Next while the TV's keyboard is up">OK or Next</span><kbd>&#9003;</kbd><span>Delete</span>
          <kbd>&#8963;H</kbd><span>Home</span><kbd>&#8963;M</kbd><span>Menu</span>
          <kbd>Letters</kbd><span>Type on the TV</span><kbd>&#8984;V</kbd><span>Paste</span>
          <kbd class="m">Click</kbd><span>Select</span><kbd class="m">Right-click</kbd><span>Back</span>
          <kbd class="m">Drag</kbd><span>Swipe</span><kbd class="m">Middle-click</kbd><span>Home</span>
          <kbd class="m">Two fingers</kbd><span title="Moves the highlight on Fire TV screens, scrolls in touch apps">Scroll</span><i></i><i></i>
        </div></details>
      </div>
    </div>
  </div>
  <div id="view"><div id="pic"><canvas id="screen" width="1920" height="1080" tabindex="0"></canvas><div id="nav"></div><div id="cover"><i data-i="tv"></i><b></b><span></span><div></div></div><div id="xray"></div></div></div>
</div>
<div id="setup" role="dialog" aria-modal="true" aria-label="Setup"><div class="card"></div></div>
<div id="remote"><div id="rwrap">
  <div class="chips">
    <button class="chip" id="sleepbtn" data-k="223" title="Put the TV to sleep"><i data-i="moon"></i><span>Sleep</span></button>
    <div id="soundwrap"><button class="chip" id="soundbtn" title="Where the sound plays"><i data-i="speaker"></i><span>TV</span></button>
      <div id="soundmenu">
        <button data-a="off">TV only<small>Nothing is streamed to the Mac</small></button>
        <button data-a="both">TV + Mac<small>Sound on both</small></button>
        <button data-a="mac">Mac only<small>The TV goes quiet while the app streams</small></button>
      </div></div>
    <button class="chip" id="morebtn" title="Apps, inputs, TV status and details, scripts"><i data-i="grid"></i>More</button>
  </div>
  <div id="body"></div>
</div>
<div id="more">
  <div class="head"><div class="seg" id="mtabs"><button data-p="apps" class="on">Apps</button><button data-p="tv">TV</button><button data-p="script">Script</button></div>
    <button class="x" id="mclose" title="Close (Esc)"><i data-i="close"></i></button></div>
  <div class="pane on" id="p-apps"><div id="pickbar" hidden><span>Choose an app for this button</span><button id="pickno">Leave empty</button></div><input id="appq" placeholder="Search apps and system screens" autocomplete="off" spellcheck="false">
    <div class="sect" id="h-recent" hidden>Recent</div>
    <div id="recentlist" class="apps" hidden></div>
    <div class="sect" id="h-inputs">Inputs</div>
    <div id="sources"><button class="srcbtn" id="livetv" title="Live TV channels">Live TV</button><span id="inlist" style="display:contents"></span></div>
    <div class="sect" id="h-system">System</div>
    <div id="syslist" title="Built into Fire TV">
      <button class="appitem sysitem" data-sys="settings" title="Fire TV Settings"><b><i data-i="gear"></i></b><span>Settings</span></button>
      <button class="appitem sysitem" data-sys="quick" title="Quick settings (the TV's Settings button)"><b><i data-i="sliders"></i></b><span>Quick settings</span></button>
      <button class="appitem sysitem" data-sys="search" title="Fire TV Search"><b><i data-i="search"></i></b><span>Search</span></button>
      <button class="appitem sysitem" data-sys="ambient" title="Ambient Experience (the screensaver)"><b><i data-i="frame"></i></b><span>Ambient</span></button>
      <button class="appitem sysitem" data-sys="devtools" title="Amazon's Developer Tools Menu: System X-Ray, Safezone, Network Advisor, Network Proxy"><b><i data-i="code"></i></b><span>Dev tools</span></button>
    </div>
    <div class="sect" id="h-apps">Apps</div>
    <div id="applist" class="apps"><div class="note">Loading apps...</div></div>
    <div id="appmenu"><div id="appmsg"></div><div class="row"><button id="appno">Cancel</button><button id="appdo">Uninstall</button></div></div></div>
  <div class="pane" id="p-tv">
    <button class="rowbtn" id="closeapp">Close app<small id="closewhat"></small></button>
    <div class="sect">Status</div>
    <div id="stats"><div class="note">Reading...</div></div>
    <div id="infohead"><span class="sect">Details</span><span id="infosaved"></span><button id="infoupd" title="Read the TV's model, software and hardware details again (about 5 seconds)">Update</button></div>
    <div id="infobox"><div class="note">Reading the TV's details (a few seconds)...</div></div>
    <div class="sect">All settings</div>
    <input id="propq" type="search" placeholder="Search all settings" autocomplete="off" spellcheck="false">
    <div id="topics"></div>
    <div id="proplist"></div>
    <button class="rowbtn danger" id="reboot">Restart TV<small>Back in about a minute</small></button></div>
  <div class="pane" id="p-script">
    <div id="scrhead"><select id="scrpick" title="Your saved scripts"></select>
      <input id="scrname" placeholder="Name for this script" maxlength="60" autocomplete="off" spellcheck="false">
      <button id="scrsave">Save</button><button id="scrdel">Delete</button></div>
    <textarea id="scr" spellcheck="false" autocomplete="off" placeholder="home&#10;open youtube&#10;wait for &quot;Search&quot;&#10;click &quot;Search&quot;"></textarea>
    <div id="scrrow"><button class="rowbtn" id="scrrun">Run<small>&#8984;&#8617;</small></button>
      <button class="rowbtn" id="recbtn" title="Use the remote and get it written down as a script">Record</button>
      <button class="rowbtn" id="guidebtn">Syntax guide</button></div>
    <pre id="scrout"></pre>
    <div id="guide">
      <div class="top"><button id="guideback">&larr; Back to script</button></div>
      <h3>Script syntax</h3>
      <p>A script is a list of commands the remote carries out one after another, the same way you would press the buttons yourself.</p>

      <h4>Basics</h4>
      <ul>
        <li>One command per line, or several on one line separated by <code>;</code></li>
        <li>Put text in quotes: <code>click "Sign in"</code>. Quotes keep spaces and <code>;</code> inside the text.</li>
        <li><code>#</code> starts a comment: the rest of the line is ignored.</li>
        <li>Upper or lower case doesn't matter.</li>
        <li>The whole script is checked before it starts. A mistake is reported with its line number, and nothing runs.</li>
        <li>If a step fails (something never shows up, for example), the script stops and says why.</li>
      </ul>
      <pre>home
down 2; right; ok   <span class="c"># three commands on one line</span></pre>

      <h4>Remote buttons</h4>
      <table>
        <tr><td><code>up</code> <code>down</code> <code>left</code> <code>right</code></td><td>Arrows</td></tr>
        <tr><td><code>ok</code></td><td>The middle button (also <code>select</code>)</td></tr>
        <tr><td><code>back</code> <code>home</code> <code>menu</code></td><td>Back, Home, Menu</td></tr>
        <tr><td><code>play</code> <code>rewind</code> <code>forward</code></td><td>Play / pause, rewind, fast-forward</td></tr>
        <tr><td><code>vol+</code> <code>vol-</code> <code>mute</code></td><td>Volume</td></tr>
        <tr><td><code>ch+</code> <code>ch-</code> <code>livetv</code></td><td>Channels and Live TV</td></tr>
        <tr><td><code>settings</code> <code>input</code></td><td>Settings, the Input button</td></tr>
        <tr><td><code>sleep</code> <code>wake</code> <code>power</code></td><td>Sleep and wake the TV</td></tr>
        <tr><td><code>delete</code> <code>space</code></td><td>Keyboard keys</td></tr>
        <tr><td><code>enter</code></td><td>Like Enter on the Mac: Next on the TV's keyboard while it is up, otherwise OK</td></tr>
        <tr><td>Other names</td><td><code>pause</code> (play), <code>backspace</code> (delete), <code>rew</code>, <code>ff</code>, <code>volup</code>, <code>voldown</code>, <code>chup</code>, <code>chdown</code>. <code>press down</code> is the same as <code>down</code>.</td></tr>
      </table>
      <p>Add a number to press a button several times, up to 100: <code>down 3</code>.
         Hold a button with <code>hold</code>: <code>hold ok</code> holds it 1 second, <code>hold ok 2s</code> for 2, up to 10 (useful for &ldquo;press and hold&rdquo; menus).</p>

      <h4>Typing and apps</h4>
      <table>
        <tr><td><code>type "lofi beats"</code></td><td>Types text into whatever is selected. On the Home screen it uses the Search letters.</td></tr>
        <tr><td><code>open youtube</code></td><td>Opens an app by name. Part of the name is enough (<code>open prime</code>); the More &rarr; Apps list shows every name.</td></tr>
        <tr><td><code>open settings</code></td><td>The System buttons work too: <code>quick settings</code>, <code>ambient</code>, <code>developer tools</code>.</td></tr>
        <tr><td><code>search</code></td><td>Opens Fire TV search.</td></tr>
        <tr><td><code>close</code></td><td>Closes the app in front.</td></tr>
      </table>

      <h4>Finding things on the screen</h4>
      <p><code>click "Settings"</code> selects whatever shows that text, the way you would point at it. If the text isn't there yet it waits for it, up to 5 seconds; give it longer for slow pages: <code>click "Search" 15s</code>.</p>
      <p>It matches the whole text first, then text that starts with it, then text with a word that starts with it: <code>"on"</code> finds &ldquo;Turn on&rdquo; but not &ldquo;Controllers&rdquo;. Case doesn't matter.</p>
      <p>If a button can have different names, list them: <code>click "Skip" or "Not now"</code> takes the first one that is there.</p>
      <p><code>scroll to "About"</code> goes down until that text is on the screen, and stops with an error at the end of the list. Also <code>scroll up to</code>, <code>left</code> and <code>right</code>. It only finds the text; <code>click</code> it next.</p>
      <p><code>highlight "About"</code> moves the highlight onto that item without pressing OK, so you can check where you are first. It stops the script if the highlight doesn't get there.</p>
      <p><code>look</code> lists all the text on the screen, with where it is. <code>&gt;</code> marks the highlighted item, and the first line names the screen and says when the TV's keyboard is up. Run it on its own to see what a script can click:</p>
      <pre>look
<span class="c">  &gt; "YouTube"  198,852
    "Disney+"  376,852</span></pre>

      <h4>Pointing at a spot</h4>
      <p>Spots are given as <code>X Y</code> on a 1920 &times; 1080 screen: <code>0 0</code> is the top left, <code>960 540</code> the middle. The numbers that <code>look</code> prints are in the same units.</p>
      <table>
        <tr><td><code>click 960 540</code></td><td>Selects the item at that spot. Works on Fire TV screens, like clicking the picture.</td></tr>
        <tr><td><code>tap 960 540</code></td><td>A finger tap. Only for apps that accept touch.</td></tr>
        <tr><td><code>swipe 960 800 960 300</code></td><td>Drags from the first spot to the second. Add a time to drag slower: <code>swipe 960 800 960 300 1s</code></td></tr>
      </table>

      <h4>Waiting</h4>
      <table>
        <tr><td><code>wait 2</code></td><td>Waits 2 seconds. Also <code>wait 1.5s</code> or <code>wait 300ms</code>.</td></tr>
        <tr><td><code>wait until "Sign in"</code></td><td>Waits until that text is on the screen, for up to 10 seconds. <code>wait for "Sign in"</code> is the same.</td></tr>
        <tr><td><code>wait until "Sign in" 30s</code></td><td>The same, waiting up to 30 seconds.</td></tr>
        <tr><td><code>wait until not "Loading"</code></td><td>Waits until that text has left the screen (also <code>wait gone "Loading"</code>).</td></tr>
        <tr><td><code>wait until keyboard</code></td><td>Any condition from the list below works.</td></tr>
      </table>
      <p>Prefer <code>wait until</code> to a fixed wait: it goes on as soon as the screen is ready, and stops the script with a clear message if it never is.</p>

      <h4>Conditions</h4>
      <p><code>wait until</code>, <code>if</code> and <code>repeat until</code> all take the same conditions:</p>
      <table>
        <tr><td><code>"Skip intro"</code></td><td>That text is on the screen</td></tr>
        <tr><td><code>focused "About"</code></td><td>The highlighted item shows that text (also <code>highlighted "About"</code>)</td></tr>
        <tr><td><code>keyboard</code></td><td>The TV's on-screen keyboard is up</td></tr>
        <tr><td><code>screen "Settings"</code></td><td>That screen or app is in front: <code>Home</code>, <code>Settings</code>, <code>YouTube</code>&hellip; The name must match from its start: <code>"You"</code> finds YouTube, but <code>"Settings"</code> doesn't find Quick settings.</td></tr>
        <tr><td><code>not &hellip;</code></td><td>Put <code>not</code> in front of any of them to flip it</td></tr>
        <tr><td><code>&hellip; or &hellip;</code></td><td>Either is true: <code>"Sign in" or "Log in"</code></td></tr>
        <tr><td><code>&hellip; and &hellip;</code></td><td>Both are true: <code>screen "Home" and not "Loading"</code>. With <code>or</code> in the same line, <code>and</code> goes first.</td></tr>
      </table>
      <p>Words in quotes are always text, so <code>if "keyboard"</code> looks for the word on the screen.</p>

      <h4>Decisions</h4>
      <p>For a step that may not be needed, put <code>try</code> in front. If it doesn't work out, the script carries on:</p>
      <pre>try click "Skip intro" 5s</pre>
      <p>Do something only if a condition is true. Every <code>if</code> ends with <code>end</code>; <code>else</code> is optional, and <code>else if</code> checks something else (still one <code>end</code>).</p>
      <pre>if "Skip intro"
  click "Skip intro"
end

if not "Home"
  home
else
  say "Already home"
end</pre>
      <p><code>if focused "TEXT"</code> checks the highlighted item only, not the whole screen. Use it before <code>ok</code> so a script never presses the wrong thing:</p>
      <pre>if focused "About"
  ok
else
  stop "The highlight is somewhere else"
end</pre>
      <p><code>stop</code> ends the script on the spot. With a text, <code>stop "Done"</code>, it shows it over the picture first.</p>

      <h4>Repeating</h4>
      <pre>repeat 5
  right
  wait 1
end</pre>
      <p><code>repeat until</code> goes round until a condition is true, checking before each round. It gives up with an error after 100 rounds, so a wrong text can't loop forever:</p>
      <pre>repeat until focused "About"
  down
end
ok</pre>
      <p>Blocks can go inside each other. Indenting is optional but easier to read.</p>

      <h4>TV and Mac</h4>
      <table>
        <tr><td><code>sound mac</code></td><td>Where the sound plays: <code>tv</code>, <code>mac</code> or <code>both</code></td></tr>
        <tr><td><code>input hdmi 2</code></td><td>Switches to an HDMI input</td></tr>
        <tr><td><code>screenshot</code></td><td>Saves a picture of the screen to Downloads. Give it a name: <code>screenshot menu</code></td></tr>
        <tr><td><code>say "Done!"</code></td><td>Shows a short message over the picture</td></tr>
      </table>

      <h4>Running scripts</h4>
      <ul>
        <li><b>Run</b> or <kbd>&#8984;&#8617;</kbd> starts the script; the same button stops it. Each step appears below as it happens.</li>
        <li><b>Save</b> keeps the script under a name, and the menu above the box switches between saved ones. Changes you haven't saved are marked <i>edited</i> and are kept too.</li>
        <li><code>run bedtime</code> runs a saved script inside another one. <code>stop</code> in it ends only that one.</li>
        <li><b>Record</b> writes down what you do with the remote in this window, at the end of the script. The TV's own remote isn't recorded.</li>
        <li>Read a recording through before you save it. Password boxes are left out where the TV says they are one, but a PIN picked on the screen is recorded.</li>
        <li>From Terminal: <code>ftv 'home; open youtube'</code>, or <code>ftv bedtime</code> for a saved script, or <code>ftv myscript.ftv</code> for a file. Ctrl-C stops it; its steps show here too.</li>
        <li><code>ftv look</code> in Terminal is a quick way to read the TV's screen.</li>
      </ul>

      <h4>Examples</h4>
      <pre><span class="c"># Search YouTube</span>
open youtube
click "Search" 15s
type "lofi beats"
enter</pre>
      <pre><span class="c"># Skip the intro whenever it appears, for 10 minutes</span>
repeat 120
  try click "Skip intro" 5s
end</pre>
      <pre><span class="c"># Play sound on the Mac and switch to the game console</span>
sound mac
input hdmi 1
say "Game time"</pre>

      <h4>Tips</h4>
      <ul>
        <li>Watch the picture while a script runs, and start with a few lines.</li>
        <li>Apps take a moment to react. <code>click</code> waits up to 5 seconds by itself; for slower pages give it more time (<code>click "Search" 15s</code>) or add a <code>wait until</code>.</li>
        <li>Before an <code>ok</code>, check where the highlight is with <code>if focused</code>, or move it there with <code>highlight</code>.</li>
        <li>Copy-protected video (Live TV, Prime Video) shows black, but its text can still be read and clicked.</li>
      </ul>
    </div>

  </div>
</div>
</div>
<script>
"use strict";
// The page is the app's window (which marks itself with this handler), not a web site.
const inApp = window.webkit && window.webkit.messageHandlers && window.webkit.messageHandlers.ftvr;
if (!inApp) {
  document.body.className = "notapp";
  document.body.textContent = "Open the Couch Remote app to use the remote.";
  throw new Error("not in the app");   // nothing below runs: no connection to the server or the TV
}
const TOKEN = new URLSearchParams(location.search).get("t");
const cv = document.getElementById("screen"), ctx = cv.getContext("2d");
const $ = id => document.getElementById(id);
// Why there is no picture to see; stale: the one there is the last from before (see showCover()).
const cov = { away: "", asleep: false, saver: false, waking: false, blank: null, stale: false };
let stillShown = false, liveGen = 0, cfgKey = "", ws, decoder = null, codec = null, haveKey = false, W = 1920, H = 1080, frames = 0;

let serverRun = null;   // the server restarted with new page code: reload (see SERVER_RUN)
function status(s, m) { $("dot").className = s; $("status").textContent = m; }
// Tell the server's journal (dev/log) what went wrong here, and which message is up.
let reports = 0;
let came = 0, shown = 0, stuck = 0;   // frames that came and were shown since the decoder was made
function report(k, m) { if (reports++ < 200) send({ t: "note", k, m: String(m).slice(0, 300) }); }
addEventListener("error", e => { if (!/^ResizeObserver loop/.test(e.message)) report("error", `${e.message} (line ${e.lineno})`); });   // (that one is harmless)
addEventListener("unhandledrejection", e => report("error", "promise: " + (e.reason && e.reason.message || e.reason)));
function send(o) { if (ws && ws.readyState === 1) ws.send(JSON.stringify(o)); }

function makeDecoder() {
  if (decoder) { try { decoder.close(); } catch (e) {} }
  decoder = new VideoDecoder({
    output: f => {
      frames++; shown++;
      if (!stillShown) ctx.drawImage(f, 0, 0, cv.width, cv.height);
      f.close();
      if (cov.stale && !cov.saver && !cov.away) { cov.stale = false; showCover(); }
    },
    error: e => { console.warn(e); report("decoder", e.message || e); haveKey = false; setTimeout(() => { makeDecoder(); send({t:"rv"}); }, 200); }
  });
  decoder.configure({ codec, optimizeForLatency: true });
  haveKey = false; came = shown = stuck = 0;
}

let cfgBusy = false, early = [];   // frames that arrive while the decoder is being made
async function onCfg(m) {
  if (!("VideoDecoder" in window)) { status("", "The picture needs a newer macOS"); return; }
  const key = m.codec + "@" + m.w + "x" + m.h;
  if (key === cfgKey && (cfgBusy || decoder && decoder.state === "configured")) return;
  cfgKey = key; codec = m.codec; cfgBusy = true; early = [];
  const ok = await VideoDecoder.isConfigSupported({ codec }).catch(() => ({ supported: false }));
  if (key !== cfgKey) return;   // another size came meanwhile
  cfgBusy = false;
  if (!ok.supported) { status("", "This Mac can't decode " + codec); return; }
  makeDecoder();
  early.splice(0).forEach(decodeFrame);   // the key frame is among them, or on its way
}
function decodeFrame(buf) {
  if (cfgBusy) { if (early.length < 60) early.push(buf); return; }
  if (!decoder || decoder.state !== "configured") return;
  came++;
  const dv = new DataView(buf), key = dv.getUint8(0) === 1;
  if (!haveKey) { if (!key) return; haveKey = true; }
  if (decoder.decodeQueueSize > 6) { haveKey = false; send({t:"rv"}); return; }
  decoder.decode(new EncodedVideoChunk({ type: key ? "key" : "delta",
    timestamp: Number(dv.getBigUint64(1)), data: new Uint8Array(buf, 9) }));
}

function connect() {
  ws = new WebSocket(`ws://${location.host}/ws?t=${encodeURIComponent(TOKEN)}`);
  ws.binaryType = "arraybuffer";
  ws.onopen = () => { status("connecting", "Waiting for video..."); send({t:"visible", on: !document.hidden}); };
  ws.onclose = () => { status("", "Disconnected from the local server. Retrying..."); setTimeout(connect, 1500); };
  ws.onmessage = ev => {
    if (typeof ev.data === "string") {
      const m = JSON.parse(ev.data);
      if (m.t === "hello") { if (serverRun && serverRun !== m.run) location.reload(); serverRun = m.run;
                                 if (rec) recMsg({off:true}); }   // a new connection: the recording ended with the old one
      else if (m.t === "status") status(m.s, m.m);
      else if (m.t === "cfg") { W = m.w; H = m.h; sizeCanvas(); onCfg(m); }
      else if (m.t === "size") { W = m.w; H = m.h; sizeCanvas(); }
      else if (m.t === "fg") { fgLabel = m.label || m.pkg || "-"; fgRaw = m.pkg || "-"; showFg();
        if (fgPkg !== (m.pkg || "")) blankAgain(); fgPart = !!m.part;
        fgPkg = m.pkg || ""; fgMode = m.mode || ""; updateCloseLabel(); noteRecent(fgPkg); }
      else if (m.t === "allapps") { if (!m.err) { allApps = m.apps; renderApps(); updateCloseLabel(); noteRecent(fgPkg); }
        else if (!allApps) $("applist").innerHTML = '<div class="note">Could not read the app list</div>'; }
      else if (m.t === "inputs") showInputs(m);
      else if (m.t === "script") scriptMsg(m);
      else if (m.t === "scripts") showScripts(m);
      else if (m.t === "rec") recMsg(m);
      else if (m.t === "health") showHealth(m);
      else if (m.t === "info") showInfo(m);
      else if (m.t === "raw") { if (!m.err) { liveRaw = true; setRaw(m.raw); if (privateValues.length) noteChanges(); } }   // (the next reading tries again)
      else if (m.t === "blank") { if (!m.err) { cov.blank = m; showCover(); } }   // (an error there needs no popup)
      else if (m.t === "xray") showXray(m);   // shows its own error, not a popup every reading
      else if (m.err) showNav(m.err);
      else if (m.t === "apps") { if (m.installed.length) onTv = new Set(m.installed);
        if (m.remote && m.remote !== fits) { fits = m.remote; localStorage.setItem("remoteFits", fits); }
        drawRemote(); showSetup(); }
      else if (m.t === "nav") showNav(m.m);
      else if (m.t === "sleep") showSleep(m.on);
      else if (m.t === "saver") { cov.saver = m.on; cov.stale = cov.stale || m.on; showWaking(false); }
      else if (m.t === "away") { cov.away = m.why; cov.stale = cov.stale || !!m.why; showCover(); if (m.why === "setup") openSetup("tv"); }
      else if (m.t === "quality") { document.querySelectorAll("#quality button").forEach(b =>
        b.classList.toggle("on", b.dataset.q === m.q)); picQ = m.q; showPicOptions(); }
      else if (m.t === "routes") showRoutes(m);
      else if (m.t === "setup") { su = m; showSetup(); }
      else if (m.t === "audio") { audioMode = m.mode; document.querySelectorAll("#soundmenu button").forEach(b =>
        b.classList.toggle("on", b.dataset.a === m.mode));
        $("soundbtn").querySelector("span").textContent = SOUND_LABEL[m.mode] || "TV";
        if (m.mode !== "off") ensureAudio(); }
      else if (m.t === "live") { liveGen++; setStill(false); }
      else if (m.t === "shortdelay") { document.querySelectorAll("#delayseg button").forEach(b =>
        b.classList.toggle("on", b.dataset.d === (m.on ? "1" : "0"))); picFast = m.fast; showPicOptions(); }
      else if (m.t === "stills") { stillsOn = m.on; document.querySelectorAll("#stills button").forEach(b =>
        b.classList.toggle("on", b.dataset.s === (m.on ? "1" : "0"))); if (!m.on) { liveGen++; setStill(false); } }
      return;
    }
    const kind = new DataView(ev.data).getUint8(0);
    if (kind === 2) showStill(ev.data);
    else if (kind === 3) playPCM(ev.data);
    else decodeFrame(ev.data);
  };
}

// ---- full-size canvas, fitted to the window
// The canvas always has the TV's full resolution: video frames are scaled up into it
// and sharp stills are drawn 1:1, so switching between them never changes the layout.
function sizeCanvas() {
  const cw = 1920, ch = Math.round(1920 * H / W);
  if (cv.width !== cw || cv.height !== ch) {
    cv.width = cw; cv.height = ch;
    ctx.imageSmoothingEnabled = true; ctx.imageSmoothingQuality = "high";
  }
  fit();
}
function fit() {
  const v = $("view"), cs = getComputedStyle(v);
  const aw = v.clientWidth - parseFloat(cs.paddingLeft) - parseFloat(cs.paddingRight);
  const ah = v.clientHeight - parseFloat(cs.paddingTop) - parseFloat(cs.paddingBottom);
  const ar = cv.width / cv.height, w = Math.max(1, Math.min(aw, ah * ar));
  cv.style.width = w + "px"; cv.style.height = (w / ar) + "px";
}
new ResizeObserver(fit).observe($("view"));
sizeCanvas();

// One indicator: frames per second while the picture moves, "Sharp" while a full-resolution still is shown.
function showRate() { const r = $("rate");
  r.classList.toggle("sharp", stillShown);
  r.textContent = stillShown ? "Sharp" : frames + " fps";
  r.title = stillShown ? "Nothing on the TV is moving, so this is a full-resolution screenshot"
    : "Frames per second. The TV only sends a new frame when something on screen moves, so a still screen shows 0."; }
function setStill(on) { stillShown = on; showRate(); }
async function showStill(buf) {
  const gen = liveGen;
  try {
    const bmp = await createImageBitmap(new Blob([new Uint8Array(buf, 9)], { type: "image/jpeg" }));
    if (gen === liveGen) { ctx.drawImage(bmp, 0, 0, cv.width, cv.height); setStill(true); }
    bmp.close();
  } catch (e) { console.warn("still", e); }
}
let stillsOn = true;
// At 1080p the picture's options don't apply: the video is already full resolution (no sharp
// stills), and the delay is always shortened (it costs no smoothness there). Hide them then;
// the saved choices count again at 720p and 540p. With x264 (picFast) the delay is always short.
let picQ = "", picFast = false;
function showPicOptions() {
  $("stillsrow").hidden = picQ === "sharp";
  $("delayrow").hidden = picQ === "sharp" || picFast;
  $("qnote").textContent = (picFast ? QNOTE_FAST : QNOTE)[picQ] || "";
}
document.querySelectorAll("#delayseg button").forEach(b => b.onclick = () => send({t:"shortdelay", on: b.dataset.d === "1"}));
document.querySelectorAll("#stills button").forEach(b => b.onclick = () => send({t:"stills", on: b.dataset.s === "1"}));

// ---- said over the picture when there is none to see: the most important reason, or nothing
function coverNow() {
  const wake = c => [["Wake", () => { send({t:"key", c}); showWaking(true); }]];
  if (cov.away && !navigator.onLine) return { hide: true, icon: "tv", title: "This Mac is offline",
    text: "Connect it to a network to reach the TV." };
  if (cov.away === "setup") return { hide: true, icon: "tv", title: "No TV yet", text: "", buttons: [["Set up", () => openSetup("tv")]] };
  if (cov.away === "gone") return { hide: true, icon: "tv", title: "Can't reach the TV",
    text: "It may be unplugged, restarting or off the network. The picture comes back by itself.",
    buttons: [["Find it again", () => openSetup("tv")]] };   // (routers give out new addresses)
  if (cov.away) return { hide: true, icon: "tv", title: "The TV isn't ready yet",
    text: "It answers, but doesn't accept the connection. If it asks whether to allow this Mac, choose Allow." };
  if (cov.waking && (cov.asleep || cov.saver)) return { hide: true, icon: "sun", title: "Waking the TV...", text: "" };
  if (cov.asleep) return { hide: true, icon: "moon", title: "The TV is sleeping", text: "", buttons: wake(224) };
  if (cov.saver) return { hide: true, icon: "moon", title: "The screensaver is on",
    text: "Its picture is paused here to give the TV a rest.",
    buttons: [...wake(4), ["Show", () => send({t:"showsaver"})]] };   // (Back ends it)
  const b = cov.blank, app = b && b.app || "This app";
  const reason = b && blackFor > 0 && {
    airplay: ["AirPlay is playing on the TV", "AirPlay video goes straight to the TV's screen, so it can't be shown here.", "AirPlay video"],
    hdmi: [`The TV is on ${/\d/.test(app) ? app : "an HDMI input"}`, b.plugged === false
      ? "The TV says nothing is plugged in there."
      : "Its picture goes straight to the TV's screen, so it can't be shown here.", "an HDMI input's picture"],
    protected: ["Protected video", `${app} doesn't allow its picture to be copied, so it only shows on the TV.`, "protected video"],
    direct: ["Only visible on the TV", "This video goes straight to the TV's screen, so it can't be shown here.", "this video"],
  }[b.why];
  if (reason) return { hide: cov.stale, icon: "tv", title: reason[0], text: reason[1] + " The remote's buttons still work.", what: reason[2] };
  return cov.stale ? { hide: true } : null;
}
let coverSaid = "";
function showCover() {
  const c = coverNow(), el = $("cover");
  const said = c ? c.title || "(hidden)" : "";
  if (said !== coverSaid) { coverSaid = said; report("cover", said || "none"); }
  $("view").classList.toggle("covered", !!c && !!c.hide);
  el.classList.toggle("on", !!c && !!c.title);
  if (!c || !c.title) return;
  el.querySelector("svg").innerHTML = ICONS[c.icon];
  el.querySelector("b").textContent = c.title;
  el.querySelector("span").textContent = c.text;
  el.querySelector("div").replaceChildren(...(c.buttons || []).map(([label, act]) => {
    const b = document.createElement("button");
    b.textContent = label; b.onclick = () => { act(); cv.focus(); };
    return b; }));
}
addEventListener("online", showCover); addEventListener("offline", showCover);

// ---- why the picture is black: AirPlay, copy-protected video and HDMI inputs can't be mirrored.
// The page looks at its own picture once a second and asks the TV only while it is black.
const probe = document.createElement("canvas"); probe.width = 32; probe.height = 18;
const probeCtx = probe.getContext("2d", { willReadFrequently: true });
let blackFor = 0;   // seconds in a row
let askIn = 2, asked = 0;   // seconds until the TV is asked (0.5 s of work for it), times asked for this app
function pictureBlack() {   // mostly: subtitles or the player's controls may be over it
  probeCtx.drawImage(cv, 0, 0, 32, 18);
  const d = probeCtx.getImageData(0, 0, 32, 18).data;
  let dark = 0;
  for (let i = 0; i < d.length; i += 4) if (d[i] < 24 && d[i+1] < 24 && d[i+2] < 24) dark++;
  return dark >= 0.8 * d.length / 4;
}
function watchBlack() {
  if (document.hidden) return;
  const live = decoder && $("dot").className === "live" && !cov.asleep && !cov.stale;
  const was = blackFor;
  blackFor = live && pictureBlack() ? blackFor + 1 : 0;
  if (!blackFor) cov.blank = null;
  if (!blackFor !== !was) showCover();   // (another page's answer may be here already)
  if (!blackFor) { askIn = 2; asked = 0; return; }
  if (--askIn > 0) return;
  send({t:"blank"}); asked++;
  // Then seldom: the reason only changes with the app (blankAgain). Not for HDMI, where another input
  // may be chosen; that question is a quick one.
  const why = cov.blank && cov.blank.why;
  askIn = asked < 2 || why === "hdmi" ? 4 : why ? 60 : 20;
}
setInterval(watchBlack, 1000);
setInterval(() => {   // the picture comes, but the page shows none of it
  if (!document.hidden && came && !shown && ++stuck === 3) report("stuck", `${came} frames came, none is shown (${haveKey ? "decoder" : "no key frame"})`);
}, 1000);
function blankAgain() { asked = 0; askIn = Math.min(askIn, 2); }   // another app is in front

// ---- System X-Ray: the TV's display, memory and network figures over the picture, read by the
// server's helper the way Amazon's X-Ray reads them. Asked for every 1.5 s while it is on.
let xrayTimer = null;
const XRAY_APP = "#6ea8ff", XRAY_OTHER = "#8b93a3";   // the free part is the bar's own green
const escHtml = s => String(s ?? "").replace(/[&<>"]/g, c => ({"&":"&amp;", "<":"&lt;", ">":"&gt;", '"':"&quot;"}[c]));
const fmtKB = k => { const mb = k * 1024 / 1e6; return mb >= 1000 ? (mb / 1000).toFixed(1) + " GB" : mb.toFixed(1) + " MB"; };
const fmtBps = b => b == null ? "\u2026" : b >= 1e6 ? (b / 1e6).toFixed(1) + " Mbps" : b >= 1e3 ? (b / 1e3).toFixed(1) + " kbps" : b + " bps";
function setXray(on) {
  localStorage.setItem("xray", on ? "1" : "0");
  document.querySelectorAll("#xrayseg button").forEach(b => b.classList.toggle("on", b.dataset.x === (on ? "1" : "0")));
  clearInterval(xrayTimer); xrayTimer = null;
  $("xray").classList.toggle("on", on); xrayPast = {cpu: [], bps: []};
  if (!on) return;
  $("xray").innerHTML = '<div class="g"><span class="s">Reading the TV\u2026</span></div>';
  send({t:"xray"});
  xrayTimer = setInterval(() => { if (!document.hidden) send({t:"xray"}); }, 1500);
}
let xrayPast = {cpu: [], bps: []};
function spark(v, top) {   // the last minute as a line, newest at the right
  if (v.length < 2) return '<svg></svg>';
  return `<svg viewBox="0 0 39 14" preserveAspectRatio="none"><polyline points="${v.map((y, i) =>
    `${39 - v.length + 1 + i},${(13 - 12 * Math.min(1, y / top)).toFixed(1)}`).join(" ")}"/></svg>`; }
function placeXray() {   // under the picture if that much of the window is free
  $("xray").classList.toggle("below", $("view").getBoundingClientRect().bottom - $("pic").getBoundingClientRect().bottom > 96); }
function showXray(m) {
  if (!xrayTimer) return;
  if (m.err) { $("xray").innerHTML = '<div class="g"><span class="s">X-Ray: the TV did not answer</span></div>'; return; }
  // Amber only where it explains a picture that lags or an app that struggles.
  const g = [], bad = on => on ? " bad" : "";
  const box = (title, big, line, warn, mid = "", warnLine = false) => g.push(`<div class="g"><span class="h">${title}</span>
    <span class="big${bad(warn)}">${big}</span>${mid}<span class="s${bad(warnLine)}">${line}</span></div>`);
  const late = m.behind != null && m.behind >= 0.6;
  box("PICTURE", m.fps ? `${m.fps} <small>fps</small>` : "Still",
    m.behind == null ? "Nothing is moving" : m.behind < 0.2 ? "Up to date" : `${m.behind.toFixed(1)} s behind the TV`, false,
    `<span class="s">${m.vh ? m.vh + "p here" : ""}${m.h ? `, TV ${m.h === 2160 ? "4K" : m.h + "p"} ${Math.round(m.hz)} Hz` : ""}</span>`, late);
  if (m.cpu != null) xrayPast.cpu.push(m.cpu); if (m.bps != null) xrayPast.bps.push(m.bps);
  for (const k in xrayPast) xrayPast[k] = xrayPast[k].slice(-40);   // the last minute
  if (m.cpu != null || m.temp != null)
    box("PROCESSOR", m.cpu != null ? `${m.cpu}<small>%</small>` : "\u2013",
      (m.temp != null ? m.temp + " \u00b0C" : "") + (m.hot ? ", slowed by heat" : ""), m.cpu >= 90, spark(xrayPast.cpu, 100), m.hot > 0);
  if (m.totalk) {
    const app = m.appk || 0, pct = k => (100 * k / m.totalk).toFixed(1) + "%", low = m.availk / m.totalk < .12;
    box("MEMORY", `${size(m.availk * 1024)} <small>free</small>`, `${escHtml(m.app || "App")} uses ${m.appk != null ? fmtKB(app) : "\u2013"}`, low,
      `<span class="bar"><i style="width:${pct(app)};background:${XRAY_APP}"></i><i style="width:${pct(Math.max(0, m.totalk - m.availk - app))};background:${XRAY_OTHER}"></i></span>`);
  }
  const bars = m.rssi == null ? 0 : m.rssi >= -55 ? 4 : m.rssi >= -67 ? 3 : m.rssi >= -75 ? 2 : 1;   // as in the TV tab
  const sig = [5, 7, 9, 11].map((h, i) => `<i style="height:${h}px" class="${i < bars ? "on" : ""}"></i>`).join("");
  box("NETWORK", `\u2193 ${fmtBps(m.bps)}`, m.rssi == null ? "Wired" :
    `<span class="sig">${sig}</span>${["", "Weak", "Fair", "Good", "Excellent"][bars]} (${m.rssi} dBm)`, false,
    spark(xrayPast.bps, Math.max(1e6, ...xrayPast.bps)), bars === 1);
  $("xray").innerHTML = g.join(""); placeXray();
}
addEventListener("resize", placeXray);
document.querySelectorAll("#xrayseg button").forEach(b => b.onclick = () => setXray(b.dataset.x === "1"));
setXray(localStorage.getItem("xray") === "1");
// This button only hides the remote; the window's green button is the real full screen.
function pictureOnly(on) {
  document.body.classList.toggle("picfs", on);
  $("fs").classList.toggle("on", on); cv.focus(); }
$("fs").onclick = () => pictureOnly(!document.body.classList.contains("picfs"));

// ---- sound: raw 16-bit stereo PCM at 48 kHz, scheduled back to back with a small buffer
let actx = null, nextT = 0, audioMode = "off";
function ensureAudio() {
  try {
    if (!actx) actx = new AudioContext({ sampleRate: 48000, latencyHint: "interactive" });
    if (actx.state === "suspended") actx.resume();
  } catch (e) { console.warn("audio", e); }
}
function playPCM(buf) {
  if (!actx || audioMode === "off" || actx.state !== "running") return;
  const n = (buf.byteLength - 9) >> 2;
  if (n <= 0) return;
  const pcm = new Int16Array(buf.slice(9, 9 + n * 4));
  const ab = actx.createBuffer(2, n, 48000), L = ab.getChannelData(0), R = ab.getChannelData(1);
  for (let i = 0; i < n; i++) { L[i] = pcm[2 * i] / 32768; R[i] = pcm[2 * i + 1] / 32768; }
  const src = actx.createBufferSource(); src.buffer = ab; src.connect(actx.destination);
  const now = actx.currentTime;
  if (nextT < now + 0.02 || nextT > now + 0.35) nextT = now + 0.08;  // resync: keep delay low
  src.start(nextT); nextT += ab.duration;
}
const SOUND_LABEL = { off: "TV", both: "TV + Mac", mac: "Mac" };
function closeSoundMenu() { $("soundmenu").classList.remove("open"); $("soundbtn").classList.remove("open"); }
$("soundbtn").onclick = () => { const open = !$("soundmenu").classList.contains("open");
  $("soundmenu").classList.toggle("open", open); $("soundbtn").classList.toggle("open", open); };
document.querySelectorAll("#soundmenu button").forEach(b => b.onclick = () => {
  if (b.dataset.a !== "off") ensureAudio();   // sound may only start after a click
  send({t:"audio", mode:b.dataset.a}); closeSoundMenu(); });
document.addEventListener("pointerdown", e => {
  if ($("soundmenu").classList.contains("open") && !$("soundwrap").contains(e.target)) closeSoundMenu(); }, true);
// After a reload the page may need one click or key press before it may play sound.
["pointerdown", "keydown"].forEach(ev => document.addEventListener(ev, () => { if (audioMode !== "off") ensureAudio(); }));

// ---- route switch: the route in use is highlighted; unreachable ones are greyed out
function showRoutes(m) {
  $("routes").classList.toggle("fixed", m.via === "fixed");
  $("routerow").style.display = m.via === "fixed" ? "none" : "";
  $("via").textContent = m.active ? " via " + (m.active === "home" ? "home network" : "Tailscale") : "";
  document.querySelectorAll("#routes button").forEach(b => {
    const r = b.dataset.r, up = m[r];
    b.classList.toggle("unset", m.unset.includes(r));
    b.classList.toggle("on", m.active === r);
    b.classList.toggle("up", up === true);
    b.classList.toggle("down", up === false);
    b.classList.toggle("off", up === false && m.active !== r);
    b.title = up === false ? (r === "home" ? "Offline: the TV isn't on this network" : "Offline: the TV can't be reached over Tailscale")
            : (up ? "Online" : "Checking\u2026") + (m.active === r ? ", in use" : up ? ": click to switch to it" : "");
    if (m.unset.includes(r)) b.title = "Not set up yet: click to set it up";
  });
}
document.querySelectorAll("#routes button").forEach(b => b.onclick = () => {
  if (b.classList.contains("unset")) { openSetup(b.dataset.r === "home" ? "tv" : "away"); return; }
  if (b.classList.contains("off") || b.classList.contains("on")) return;
  send({t:"via", v:b.dataset.r}); });

// ---- the guided setup: "tv" connects a TV, "away" sets up Tailscale. The server does the work and
// sends how far it is (class Setup); the steps here follow from that.
let suFrom = "";   // where "Remote" was opened from
let su = null, suView = "", suOn = false, suDone = false, suHtml = "", suTimer = null;   // suOn: "ADB debugging is on" was clicked
const suBusy = (...jobs) => su.busy && jobs.includes(su.busy) ? `<div class="busy">${escHtml(su.text || "Working...")}</div>` : "";
const suErr = on => on && su.err ? `<div class="err" role="alert">${escHtml(su.err)}</div>` : "";
const suBtn = (a, label, cls = "", extra = "") => `<button data-a="${a}" class="${cls}" ${extra}>${label}</button>`;
function suSteps(steps) {   // [title, done, body]: the first one that isn't done is open
  const now = steps.findIndex(x => !x[1]);
  return steps.map(([title, done, body], i) => `<div class="st ${done ? "ok" : i === now ? "now" : "later"}"${i === now ? ' aria-current="step"' : ""}><i>${done ? "\u2713" : i + 1}</i>
    <div><b>${title}</b>${i === now || done && body.keep ? body.html || body : ""}</div></div>`).join("");
}
function setupTv() {
  const ip = a => escHtml(a.replace(/:5555$/, ""));
  const adb = su.adb ? "" : `<p>The app talks to the TV with ADB, a small free tool from Google (17&nbsp;MB). It stays in this app's own folder.</p>
    ${suBusy("adb") || `<div class="go">${suBtn("adb", "Download", "main")}</div>`}${suErr(true)}
    <small>Downloading it means accepting Google's <a href="https://developer.android.com/studio/releases/platform-tools">Android SDK terms</a>.</small>`;
  const debug = `<ol><li>On the TV, open <b>Settings</b>, then <b>My Fire TV</b> (on some TVs <b>Device &amp; Software</b>).</li>
    <li>Open <b>Developer options</b> and turn on <b>ADB debugging</b>.</li></ol>
    <small>No Developer options? Open <b>About</b> next to it, press OK on the first line seven times, then go back.</small>
    <small>The newest Fire TV sticks run Vega OS instead of Android and can't be used.</small>
    <div class="go">${suBtn("on", "It's on", "main")}</div>`;
  const list = su.found && su.found.length ? `<div class="tvs">${su.found.map(a =>
      `<div><span>${ip(a)}</span>${suBtn("use", "Connect", "", `data-addr="${escHtml(a)}"`)}</div>`).join("")}</div>
      <small>More than one? The TV shows its own address in Settings, under About, then Network.</small>`
    : su.found && !su.busy ? `<p>No TV answered. Check that the TV is on, on the same network as this Mac, and that ADB debugging is on.</p>
      <small>macOS may also be blocking it: System Settings, Privacy &amp; Security, Local Network.</small>` : "";
  const ask = su.asking ? `<p>The TV is asking whether to allow this Mac. On the TV, tick <b>Always allow from this computer</b>, then choose <b>Allow</b> (or <b>OK</b>).</p>` : "";
  const find = ask || suBusy("use") ? `${ask || suBusy("use")}<div class="go">${su.asking ? suBtn("again", "Ask again") : ""}${suBtn("stop", "Cancel", "plain")}</div>`
    : `${suBusy("find") || list}${suErr(true)}<div class="go">${su.busy ? "" : suBtn("find", "Search again")}
      <input id="suaddr" placeholder="or type its address" aria-label="The TV's address" spellcheck="false" autocomplete="off">${suBtn("typed", "Connect")}</div>`;
  return `<h1>Set up your TV</h1><p class="lead">It takes about two minutes, and you need the TV's own remote once.</p>` + suSteps([
    ["Get ADB", su.adb, adb],
    ["Turn on ADB debugging on the TV", su.adb && (suOn || suDone), debug],
    [su.asking ? "Allow this Mac on the TV" : "Find the TV", suDone, find],
    [suDone ? `Connected to ${escHtml(su.tv || "the TV")}` : "Use it", false,
      `<p>That's it. To reach the TV away from home too, set up Tailscale, a free private network. You can also do that later.</p>
       <p>Your remote: <b>${REMOTES[remoteName()][0]}</b>${!localStorage.getItem("remote") && fits ? ", which suits this TV" : ""}.</p>
       <div class="go">${suBtn("close", "Start using it", "main")}${suBtn("remotes", "Choose another remote")}${suBtn("away", "Set up Tailscale")}</div>`],
  ]);
}
function setupAway() {
  const t = su.ts || {}, mac = t.mac === "on", tv = !!t.addr;
  const macBody = !t.mac ? `<p>Checking...</p>`
    : t.mac === "none" ? `<p>Tailscale's own installer opens after the download (23&nbsp;MB). Follow its steps; the app opens when it's done.</p>
        ${suBusy("tsmac") || `<div class="go">${suBtn("tsmac", "Download Tailscale", "main")}</div>`}`
    : `<p>${t.mac === "login" ? "Sign in to Tailscale, or make a free account." : "Open it and turn it on."} Its icon is in the menu bar.</p>
        <div class="go">${suBtn("tsopen", "Open Tailscale", "main")}</div>`;
  const tvBody = !su.live ? `<p>Connect the TV over the home network first.</p>`
    : t.tv ? `<p>Open it on the TV, choose <b>Log in</b> and scan the code with your phone. Use the <b>same account</b> as on this Mac, and allow the VPN when the TV asks.</p>
        <div class="go">${suBtn("tstvopen", "Open it on the TV", "main")}</div>`
    : `<p>The app isn't in Amazon's store, so this gets it from Tailscale (108&nbsp;MB) and installs it on the TV.</p>
        ${suBusy("tstv") || `<div class="go">${suBtn("tstv", "Install it on the TV", "main")}</div>`}`;
  const link = su.tailscale && !(mac && tv && t.reach === false) ? ""
    : t.reach === false ? `<p>The TV is on Tailscale, but this Mac can't reach it. Check that both use the same account.</p>`
    : `<p>Checking...</p>`;
  const done = !!su.tailscale;
  return `<h1>Reach the TV away from home</h1><p class="lead">Tailscale is a free private network between your own devices. You need an account with it.</p>` + suSteps([
      ["Tailscale on this Mac", mac || done, macBody],
      ["Tailscale on the TV", tv || done, tvBody],
      ["Connect them", done, link],
    ]) + (done ? `<div class="st ok"><i>\u2713</i><div><b>Ready</b><p>Away from home, the app switches to Tailscale by itself.</p>
        <small>Sign-ins run out after a while (usually 180 days). To avoid that, turn off key expiry for the TV in
        <a href="https://login.tailscale.com/admin/machines">Tailscale's list of machines</a>.</small>
        <div class="go">${suBtn("close", "Done", "main")}${suBtn("forget", "Stop using Tailscale", "plain")}</div></div></div>`
      : suBusy("use") + suErr(true) + `<div class="go"><input id="suaddr" placeholder="or type its 100.x address" aria-label="The TV's Tailscale address" spellcheck="false" autocomplete="off">${suBtn("typed", "Connect")}</div>`);
}
function setupRemotes() {
  return `<h1>Your remote</h1><p class="lead">Pick the one you like. They all work with any Fire TV, but a stick may ignore some of the TV's buttons.</p>
    <div id="remotes">${Object.entries(REMOTES).map(([k, [name]]) => `<button data-a="remote" data-r="${k}" class="${k === remoteName() ? "on" : ""}" aria-pressed="${k === remoteName()}">
      <span class="pic" aria-hidden="true">${remoteHtml(k, false).replace(/<button/g, "<i").replace(/<\/button>/g, "</i>")}</span><b>${name}</b><small>${k === fits ? "Suits your TV" : ""}</small></button>`).join("")}</div>
    <p class="lead" style="margin:12px 0 0">To change an app button, right-click it on the remote. An empty one shows a plus.</p>
    <div class="go">${suBtn("back", "Done", "main")}</div>`;
}
function showSetup() {
  if (!suView || !su) return;
  if (suView === "tv" && su.tv && !su.busy && !su.err && suWait) { suWait = false; suDone = true; }
  const x = su.home || su.tailscale ? `<button class="x" data-a="close" title="Close"><svg class="i" viewBox="0 0 24 24" aria-hidden="true">${ICONS.close}</svg></button>` : "";
  const html = x + (suView === "tv" ? setupTv() : suView === "away" ? setupAway() : setupRemotes());
  $("setup").classList.toggle("wide", suView === "remotes");
  if (html === suHtml) return;   // (keeps what is being typed, and the focus)
  const typed = $("suaddr") && $("suaddr").value, focused = document.activeElement === $("suaddr");
  suHtml = html;
  document.querySelector("#setup .card").innerHTML = html;
  if (typed && $("suaddr")) $("suaddr").value = typed;
  if (focused && $("suaddr")) $("suaddr").focus();
}
let suWait = false;   // a TV was chosen here: the setup is done once the server has connected to it
function openSetup(view) {
  if (suView === view) return;
  closeSettings();
  suFrom = view === "remotes" ? suView : ""; if (view !== "remotes") suDone = suWait = false;
  suView = view; suHtml = "";
  if (view === "tv") suOn = !!(su && su.home);   // (it was on before: go straight to finding it)
  $("setup").classList.add("on");
  clearInterval(suTimer);
  if (view === "away") { send({t:"setup", a:"look"}); suTimer = setInterval(() => { if (!document.hidden) send({t:"setup", a:"look"}); }, 3000); }
  if (view === "tv" && suOn && su.adb) send({t:"setup", a:"find"});
  showSetup();
}
function closeSetup() {
  if (su && ["find", "use"].includes(su.busy)) send({t:"setup", a:"stop"});
  suView = ""; clearInterval(suTimer);
  $("setup").classList.remove("on"); cv.focus();
}
let suAddr = "";
function suUse(addr) { if (!addr.trim()) return; suAddr = addr; suWait = suView === "tv"; send({t:"setup", a:"use", addr}); }
$("setup").addEventListener("click", e => {
  const b = e.target.closest("button[data-a]"); if (!b) return;
  const a = b.dataset.a;
  if (a === "close") closeSetup();
  else if (a === "away" || a === "remotes") openSetup(a);
  else if (a === "remote") { localStorage.setItem("remote", b.dataset.r); drawRemote(); showSetup(); }
  else if (a === "back") { if (suFrom === "tv") { suView = "tv"; suHtml = ""; showSetup(); } else closeSetup(); }
  else if (a === "on") { suOn = true; send({t:"setup", a:"find"}); showSetup(); }
  else if (a === "use") suUse(b.dataset.addr);
  else if (a === "typed") suUse($("suaddr").value);
  else if (a === "again") suUse(suAddr);   // (Cancel was chosen on the TV, or the question went away)
  else send({t:"setup", a});
});
$("setup").addEventListener("keydown", e => { if (e.key === "Enter" && e.target.id === "suaddr") suUse(e.target.value); });
document.querySelectorAll("[data-setup]").forEach(b => b.onclick = () => openSetup(b.dataset.setup));

let navTimer;
function showNav(t) { const n = $("nav"); n.textContent = t; n.style.display = "block";
  clearTimeout(navTimer); navTimer = setTimeout(() => n.style.display = "none", 3500); }

setInterval(() => { showRate(); frames = 0; }, 1000);

document.querySelectorAll("#quality button").forEach(b => b.onclick = () => send({t:"quality", q:b.dataset.q}));

// ---- pointer on the video
function dev(e) { const r = cv.getBoundingClientRect();
  return { x: Math.round((e.clientX - r.left) / r.width * W), y: Math.round((e.clientY - r.top) / r.height * H) }; }
let down = null, dragging = false, pendingMove = null, moveRaf = 0, holdTimer = 0, fgMode = "";
// In touch apps a press held still puts the finger down after 0.25 s, so Android sees a long
// press (menus, moving icons); a quick click stays a tap. Fire OS screens get D-pad clicks instead.
const HOLD_MS = 250;
// A click on a picture that can't be seen would be a blind one: a swipe ended AirPlay, and a
// right-click is Back. So what the picture sends depends on the message over it (blind_tests has the
// whole table: every message against every input). The remote's buttons and the keys always work.
// how: "click", "back" (right or middle button) or "swipe" (a drag, two fingers).
function blindPicture(how) {
  const c = coverNow();
  const why = /airplay/i.test(fgPkg) ? "airplay" : fgPkg === "com.amazon.tv.inputpreference.service" ? "hdmi"
    : blackFor > 0 && cov.blank && cov.blank.why || "";
  let say = "";
  if (c && c.hide) say = c.title ? c.title.replace(/\.+$/, "") + ": the picture takes no clicks now"
    : "The picture is on its way: it takes no clicks yet";
  else if (why === "airplay" || why === "hdmi") {   // (a swipe never, also before the picture has turned black)
    if (how === "swipe" || pictureBlack())
      say = `Clicks and swipes on the picture are off during ${why === "hdmi" ? "HDMI" : "AirPlay"}. Use the remote's buttons.`; }
  else if (why && how !== "click")   // protected video: a click may pause it or show its controls
    say = "Only clicks work while the video can't be shown here. For the rest, use the remote's buttons.";
  if (say) showNav(say);
  return !!say;
}
cv.addEventListener("pointerdown", e => {
  if (e.button <= 2 && blindPicture(e.button ? "back" : "click")) { cv.focus(); return; }
  if (e.button === 2) { send({t:"key", c:4}); return; }
  if (e.button === 1) { send({t:"key", c:3}); return; }
  if (e.button !== 0) return;
  cv.focus(); cv.setPointerCapture(e.pointerId);
  down = { e, p: dev(e) }; dragging = false;
  clearTimeout(holdTimer);
  if (fgMode === "touch") holdTimer = setTimeout(() => {
    if (down && !dragging) { dragging = true; send({t:"touch", a:0, ...down.p}); } }, HOLD_MS);
});
cv.addEventListener("pointermove", e => {
  if (!down) return;
  if (!dragging && Math.hypot(e.clientX - down.e.clientX, e.clientY - down.e.clientY) > 8) {
    clearTimeout(holdTimer);
    if (blindPicture("swipe")) { down = null; return; }
    dragging = true; send({t:"touch", a:0, ...down.p}); }
  if (dragging) { if (!pendingMove) moveRaf = requestAnimationFrame(() => {
      moveRaf = 0; if (pendingMove) send({t:"touch", a:2, ...pendingMove}); pendingMove = null; });
    pendingMove = dev(e); }
});
function endPointer(e, cancelled) {
  if (!down) return;
  clearTimeout(holdTimer);
  cancelAnimationFrame(moveRaf); moveRaf = 0; pendingMove = null;   // nothing may follow the "up"
  if (dragging) send({t:"touch", a:1, ...dev(e)}); else if (!cancelled) send({t:"click", ...down.p});
  down = null; dragging = false;
}
cv.addEventListener("pointerup", e => endPointer(e, false));
cv.addEventListener("pointercancel", e => endPointer(e, true));
cv.addEventListener("contextmenu", e => e.preventDefault());
let wheelAcc = null;
cv.addEventListener("wheel", e => {
  e.preventDefault();
  if (blindPicture("swipe")) return;
  const k = e.deltaMode === 1 ? 40 : 1;
  // k turns page pixels into TV pixels, so a two-finger drag moves the TV's finger as far as yours
  if (!wheelAcc) { wheelAcc = { ...dev(e), dx: 0, dy: 0, k: W / cv.getBoundingClientRect().width };
    requestAnimationFrame(() => { send({t:"wheel", ...wheelAcc}); wheelAcc = null; }); }
  wheelAcc.dx += e.deltaX * k; wheelAcc.dy += e.deltaY * k;
}, { passive: false });

// ---- keyboard
const KEYS = { ArrowUp:19, ArrowDown:20, ArrowLeft:21, ArrowRight:22, Enter:23, Escape:4, Backspace:67, Tab:61 };
document.addEventListener("keydown", e => {
  if (suView) { if (e.key === "Escape" && su && (su.home || su.tailscale)) { e.preventDefault(); closeSetup(); } return; }   // nothing goes to the TV
  if (e.key === "Escape" && document.body.classList.contains("picfs")) { e.preventDefault(); pictureOnly(false); return; }
  if (e.key === "Escape" && $("soundmenu").classList.contains("open")) { e.preventDefault(); closeSoundMenu(); return; }
  if ($("settings").classList.contains("open") && e.key === "Escape") { e.preventDefault(); closeSettings(); return; }
  if ($("more").classList.contains("open")) {
    if (e.key === "Escape" && $("appmenu").classList.contains("open")) { e.preventDefault(); closeAppMenu(); return; }
    if (e.key === "Escape") { e.preventDefault(); closeMore(); return; }
    if (e.target.matches("input, textarea, select")) return;
  }
  if (e.metaKey || e.altKey) return;
  let code = null;
  if (e.ctrlKey) {    // (by the key's place where the layout isn't Latin)
    code = { h:3, m:82 }[e.key.toLowerCase()] || (e.key > "\x7f" && { KeyH:3, KeyM:82 }[e.code]) || null; if (!code) return; }
  else if (e.key === "Enter" && e.shiftKey) code = 66;
  else if (e.key === "Enter") { e.preventDefault(); send({t:"enter"}); return; }   // OK, or the keyboard's Next
  else code = KEYS[e.key] || null;
  if (code) { e.preventDefault(); send({t:"key", c:code}); return; }
  if (e.key.length === 1 && !e.ctrlKey) { e.preventDefault(); send({t:"text", s:e.key}); }
});

// ⌘V with no box of this page in use: type the Mac's clipboard on the TV (one line, as its boxes are)
document.addEventListener("paste", e => {
  if (suView || e.target.matches && e.target.matches("input, textarea")) return;
  e.preventDefault();
  const s = e.clipboardData.getData("text/plain").replace(/[\r\n]+$/, "").replace(/[\r\n\t]+/g, " ");
  if (!s) showNav("There is no text to paste");
  else if (s.length > 5000) showNav("Too long to paste on the TV (5,000 characters at most)");
  else send({t:"text", s});
});

// ---- remote icons (drawn here so the markup stays readable)
const ICONS = {
  mute: '<path d="M4 9.5v5h3.5L12 18.5v-13L7.5 9.5H4z"/><path d="M16 9.5l5 5M21 9.5l-5 5"/>',
  power: '<path d="M12 3.5v8"/><path d="M6.6 7a7.5 7.5 0 1 0 10.8 0"/>',
  input: '<rect x="3.5" y="5" width="17" height="14" rx="2.5"/><path d="M8 12h7.5M12.5 9l3 3-3 3"/>',
  menu: '<path d="M5 7h14M5 12h14M5 17h14"/>',
  up: '<path d="M6.5 14.5l5.5-5.5 5.5 5.5"/>', down: '<path d="M6.5 9.5l5.5 5.5 5.5-5.5"/>',
  left: '<path d="M14.5 6.5L9 12l5.5 5.5"/>', right: '<path d="M9.5 6.5L15 12l-5.5 5.5"/>',
  back: '<path d="M9 14.5L4.5 10 9 5.5"/><path d="M4.5 10H15a4.5 4.5 0 0 1 0 9h-3"/>',
  home: '<path d="M4 11.5L12 4.5l8 7"/><path d="M6.5 10v9.5h11V10"/>',
  mic: '<rect x="9" y="3" width="6" height="11.5" rx="3"/><path d="M5.5 11.5a6.5 6.5 0 0 0 13 0M12 18v3"/>',
  gear: '<circle cx="12" cy="12" r="3"/><path d="M19.4 15a1.7 1.7 0 0 0 .3 1.8l.1.1a2 2 0 1 1-2.8 2.8l-.1-.1a1.7 1.7 0 0 0-1.8-.3 1.7 1.7 0 0 0-1 1.5V21a2 2 0 1 1-4 0v-.1a1.7 1.7 0 0 0-1.1-1.5 1.7 1.7 0 0 0-1.8.3l-.1.1a2 2 0 1 1-2.8-2.8l.1-.1a1.7 1.7 0 0 0 .3-1.8 1.7 1.7 0 0 0-1.5-1H3a2 2 0 1 1 0-4h.1a1.7 1.7 0 0 0 1.5-1.1 1.7 1.7 0 0 0-.3-1.8l-.1-.1a2 2 0 1 1 2.8-2.8l.1.1a1.7 1.7 0 0 0 1.8.3H9a1.7 1.7 0 0 0 1-1.5V3a2 2 0 1 1 4 0v.1a1.7 1.7 0 0 0 1 1.5 1.7 1.7 0 0 0 1.8-.3l.1-.1a2 2 0 1 1 2.8 2.8l-.1.1a1.7 1.7 0 0 0-.3 1.8V9a1.7 1.7 0 0 0 1.5 1H21a2 2 0 1 1 0 4h-.1a1.7 1.7 0 0 0-1.5 1z"/>',
  tv: '<rect x="3.5" y="8" width="17" height="12" rx="2"/><path d="M8.5 3.5L12 7l3.5-3.5"/>',
  plus: '<path d="M12 6v12M6 12h12"/>', minus: '<path d="M6 12h12"/>',
  rew: '<path class="f" d="M11 6.5L3.5 12l7.5 5.5zM20.5 6.5L13 12l7.5 5.5z"/>',
  ff: '<path class="f" d="M13 6.5l7.5 5.5-7.5 5.5zM3.5 6.5L11 12l-7.5 5.5z"/>',
  pp: '<path class="f" d="M4 6.5l7 5.5-7 5.5z"/><path d="M15 7v10M19 7v10"/>',
  moon: '<path d="M20 14.5A8 8 0 0 1 9.5 4a8 8 0 1 0 10.5 10.5z"/>',
  speaker: '<path d="M4 9.5v5h3.5L12 18.5v-13L7.5 9.5H4z"/><path d="M15.5 9a4 4 0 0 1 0 6M18 6.5a7.5 7.5 0 0 1 0 11"/>',
  camera: '<path d="M3.5 8.5h3.5l1.6-2.5h6.8l1.6 2.5h3.5v10.5h-17z"/><circle cx="12" cy="13.5" r="3.3"/>',
  grid: '<rect x="4" y="4" width="6.5" height="6.5" rx="1.6"/><rect x="13.5" y="4" width="6.5" height="6.5" rx="1.6"/><rect x="4" y="13.5" width="6.5" height="6.5" rx="1.6"/><rect x="13.5" y="13.5" width="6.5" height="6.5" rx="1.6"/>',
  close: '<path d="M6.5 6.5l11 11M17.5 6.5l-11 11"/>',
  sliders: '<path d="M4 7h9M17 7h3M4 17h3M11 17h9"/><circle cx="15" cy="7" r="2"/><circle cx="9" cy="17" r="2"/>',
  expand: '<path d="M4 9V4h5M15 4h5v5M20 15v5h-5M9 20H4v-5"/>',
  code: '<path d="M8.5 7L3.5 12l5 5M15.5 7l5 5-5 5"/>',
  search: '<circle cx="10.5" cy="10.5" r="6"/><path d="M15 15l5 5"/>',
  frame: '<rect x="3.5" y="5" width="17" height="14" rx="2"/><path d="M3.5 16l5-5 4.5 4.5 3-3 4.5 4.5"/>',
  recents: '<rect x="4" y="8" width="11.5" height="11.5" rx="2"/><path d="M8.5 4.5h9A2 2 0 0 1 19.5 6.5v9"/>',
  sun: '<circle cx="12" cy="12" r="4"/><path d="M12 2.5v2M12 19.5v2M2.5 12h2M19.5 12h2M5.3 5.3l1.4 1.4M17.3 17.3l1.4 1.4M5.3 18.7l1.4-1.4M17.3 6.7l1.4-1.4"/>',
};
document.querySelectorAll("i[data-i]").forEach(el => {
  el.outerHTML = `<svg class="i" viewBox="0 0 24 24" aria-hidden="true">${ICONS[el.dataset.i] || ""}</svg>`; });

// Scale the remote so all of it fits the window height (never below 60%).
// Then move it so the Sleep / More chips sit on the same line as the status bar.
function fitRemote() {
  const box = $("remote"), w = $("rwrap"), chips = w.querySelector(".chips");
  let z = 1;
  for (let pass = 0; pass < 2; pass++) {
    const cs = getComputedStyle(box);
    w.style.zoom = 1;
    const avail = box.clientHeight - parseFloat(cs.paddingTop) - parseFloat(cs.paddingBottom);
    z = Math.max(0.6, Math.min(1, avail / w.scrollHeight));
    w.style.zoom = z;
    const d = $("dot").getBoundingClientRect(), c = chips.getBoundingClientRect();
    const shift = (d.top + d.height / 2) - (c.top + c.height / 2);
    if (Math.abs(shift) < 0.5) break;
    box.style.paddingTop = Math.max(4, parseFloat(cs.paddingTop) + shift) + "px";
  }
  box.style.overflowY = z <= 0.6 ? "auto" : "hidden";
}

// ---- remote buttons (hold to repeat where marked)
// A held key repeats until it is released. Every way a hold can end stops it (release,
// leaving the button, a cancelled pointer, switching windows or tabs), so a missed
// "pointerup" can never leave the volume climbing.
const stopRepeats = new Set();
const stopAllRepeats = () => stopRepeats.forEach(f => f());
function bindKey(b) {
  let t1, t2;
  const fire = () => b.dataset.slot ? pressApp(+b.dataset.slot)
                   : b.dataset.act ? send({t:b.dataset.act}) : send({t:"key", c:+b.dataset.k});
  const stop = () => { clearTimeout(t1); clearInterval(t2); t1 = t2 = undefined; };
  stopRepeats.add(stop);
  b.addEventListener("pointerdown", e => { if (e.button) return; e.preventDefault(); stop(); fire();
    if (b.hasAttribute("data-rep")) t1 = setTimeout(() => t2 = setInterval(fire, 110), 420); });
  ["pointerup", "pointerleave", "pointercancel"].forEach(ev => b.addEventListener(ev, stop));
}

// ---- the remotes: rows of keys, drawn by drawRemote(). Which Fire TV has which remote, and which
// keys each has, comes from HA-Firemote (GPL-3.0); "full" is a TCL Fire TV's.
const KEY = {   // name: [key code, or a message, title, icon, repeats while held]
  power: [26, "Power (same as the remote's button)", "power"], mute: [164, "Mute", "mute"], input: [178, "Input", "input"],
  menu: [82, "Menu", "menu"], back: [4, "Back", "back"], home: [3, "Home", "home"], quick: [176, "Quick settings", "gear"],
  tv: [170, "Live TV", "tv"], recents: [187, "Recent apps", "recents"], rew: [89, "Rewind", "rew", 1], pp: [85, "Play / pause", "pp"],
  ff: [90, "Fast forward", "ff", 1], volup: [24, "Volume up", "plus", 1], voldn: [25, "Volume down", "minus", 1],
  chup: [166, "Channel up", "up", 1], chdn: [167, "Channel down", "down", 1],
  up: [19, "Up", "up", 1], down: [20, "Down", "down", 1], left: [21, "Left", "left", 1], right: [22, "Right", "right", 1],
  search: ["search", "Opens Fire TV search", "search"],
  mic: ["search", "Opens Fire TV search. (Alexa only listens to the real remote\u2019s mic, or say \u201cAlexa\u201d to the TV.)", "mic"],
};
const SMALL = [["ring"], ["back", "home", "menu"], ["rew", "pp", "ff"]], VOLUME = ["mute", "vol"];
const REMOTES = {   // name: [what it is called, its rows]; a number is an app button
  basic: ["Basic", [["", "search", ""], ...SMALL]],
  simple: ["Simple", [["power", "search"], ...SMALL, VOLUME]],
  apps: ["Simple with apps", [["power", "tv", "search"], ...SMALL, VOLUME, [0, 1], [2, 3]]],
  pro: ["Pro", [["power", "search"], ...SMALL, ["VOL", ["tv", "input"], "CH"], ["mute", "quick", "recents"], [0, 1], [2, 3]]],
  full: ["TCL TV", [["mute", "power"], ["input", "menu"], ["ring"], ["back", "", "home"], ["^mic"], ["^quick", "", "tv"],
    ["VOL", [4, 0], "CH"], ["rew", "pp", "ff"], [1, 2, 3]]],
};
const icon = n => `<svg class="i" viewBox="0 0 24 24" aria-hidden="true">${ICONS[n] || ""}</svg>`;
// The app buttons: {p: package, l: name, i: icon}, or null for an empty one. Their first apps can be changed.
const KNOWN_APPS = {   // with a label of their own; alt: the same app's other package
  "com.amazon.firebat": { l: "Prime Video", h: '<span class="pv">prime<small>video</small></span>', alt: "com.amazon.avod" },
  "com.netflix.ninja": { l: "Netflix", h: '<span class="nf">NETFLIX</span>' },
  "com.disney.disneyplus": { l: "Disney+", h: '<span class="ds">Disney+</span>' },
  "com.amazon.firetv.youtube": { l: "YouTube", h: '<span class="yt">YouTube</span>' },
};
let slots = Object.keys(KNOWN_APPS).map(p => ({ p, l: KNOWN_APPS[p].l })).concat(null), onTv = null, fits = localStorage.getItem("remoteFits") || "";
try { const x = JSON.parse(localStorage.getItem("appButtons")); if (Array.isArray(x) && x.length === slots.length) slots = x; } catch (e) {}
const slotPkg = a => onTv && !onTv.has(a.p) && KNOWN_APPS[a.p] && onTv.has(KNOWN_APPS[a.p].alt) ? KNOWN_APPS[a.p].alt : a.p;
const remoteName = () => { const r = localStorage.getItem("remote"); return r in REMOTES ? r : fits in REMOTES ? fits : "full"; };
function pressApp(n) {   // an empty button, or an app this TV doesn't have: choose one
  const a = slots[n];
  if (a && !(onTv && !onTv.has(slotPkg(a)))) send({t:"launch", p: slotPkg(a)}); else pickApp(n);
}
function remoteHtml(name, live = true) {
  const b = (n, cls = "k", face) => { const [k, title, ic, rep] = KEY[n];
    return `<button class="${cls}" title="${title}"${live ? (typeof k === "string" ? ` data-act="${k}"` : ` data-k="${k}"`) + (rep ? " data-rep" : "") : ' tabindex="-1"'}>${face || icon(ic)}</button>`; };
  const pill = (label, up, dn, dots) => `<div class="rocker"><span class="lbl">${label}</span><div class="pill">${b(up, "")}<span class="dots">${dots}</span>${b(dn, "")}</div></div>`;
  const app = (n, size) => { const a = slots[n], at = live ? ` data-slot="${n}"` : ' tabindex="-1"', gone = a && onTv && !onTv.has(slotPkg(a));
    if (!a) return `<button class="k app empty ${size}" title="Choose an app for this button"${at}>${icon("plus")}</button>`;
    const face = KNOWN_APPS[a.p] ? KNOWN_APPS[a.p].h : a.i && size !== "wide" ? `<img alt="" src="data:image/png;base64,${escHtml(a.i)}">` : `<b>${escHtml(a.l)}</b>`;
    return `<button class="k app ${size}${gone ? " none" : ""}" title="${escHtml(a.l)}${gone ? " (not on this TV: click to choose another app)" : ", right-click to change"}"${at}>${face}</button>`; };
  const key = (k, row) => typeof k === "number" ? app(k, row.length === 2 ? "wide" : row.length === 3 ? "big" : "")
    : Array.isArray(k) ? `<div class="mid" style="padding-top:15px">${k.map(x => typeof x === "number" ? app(x, "") : b(x)).join("")}</div>`
    : !k ? '<span class="gap"></span>' : k === "VOL" ? pill("VOL", "volup", "voldn", "&bull;<br>&bull; &bull;") : k === "CH" ? pill("CH", "chup", "chdn", "&bull; &bull;")
    : k === "vol" ? `<div class="vol">${b("voldn", "")}<span>VOL</span>${b("volup", "")}</div>`
    : k === "ring" ? `<div class="ring">${b("up", "u")}${b("down", "d")}${b("left", "l")}${b("right", "r")}<button class="ok" title="OK"${live ? ' data-k="23"' : ' tabindex="-1"'}>OK</button></div>`
    : b(k, k === "power" ? "k power" : k === "mic" || k === "search" ? "k mic" : "k");
  return `<div class="body">` + REMOTES[name][1].map(row => {
    const up = String(row[0]).startsWith("^");   // ^: this row reaches up into the one above
    const r = up ? [row[0].slice(1), ...row.slice(1)] : row;
    if (r[0] === "ring") return key("ring", r);
    return `<div class="row${r.length === 1 ? " c" : ""}"${up ? ' style="margin-top:-30px"' : ""}>${r.map(k => key(k, r)).join("")}</div>`; }).join("")
    + (live ? '<button class="swap" title="Another remote, or other app buttons">Change remote</button>' : "") + `</div>`;
}
let drawn = "";
function drawRemote() {
  const html = remoteHtml(remoteName());
  if (html === drawn) return;
  drawn = html; stopAllRepeats(); stopRepeats.clear();
  $("body").innerHTML = html;
  $("body").querySelectorAll("[data-k], [data-act], [data-slot]").forEach(bindKey);
  $("body").querySelector(".swap").onclick = () => openSetup("remotes");
  $("body").querySelectorAll("[data-slot]").forEach(b => b.oncontextmenu = e => { e.preventDefault(); pickApp(+b.dataset.slot); });
  fitRemote();
}
// Choosing an app for button n: in the Apps tab, where a click then sets it instead of opening it.
let picking = null;
function pickApp(n) { openMore(); showPane("apps"); picking = n; $("pickbar").hidden = false; $("pickno").textContent = slots[n] ? "Leave empty" : "Cancel"; renderApps(); }
function setApp(a) {
  slots[picking] = a && { p: a.p, l: a.l, i: a.i }; localStorage.setItem("appButtons", JSON.stringify(slots));
  closeMore(); drawRemote(); }
$("pickno").onclick = () => setApp(null);
bindKey($("sleepbtn")); drawRemote();
new ResizeObserver(fitRemote).observe($("remote"));
window.addEventListener("blur", stopAllRepeats);
document.addEventListener("visibilitychange", () => {
  if (document.hidden) stopAllRepeats();
  send({t:"visible", on: !document.hidden});   // hidden for a while: the server lets the TV rest
});

// ---- screenshot: the server asks the TV for a full-resolution PNG; the app saves it
$("shot").onclick = async () => {
  if ($("shot").disabled) return;
  const c = coverNow();
  if (cov.away || cov.asleep || c && c.what) {   // it would be black (the paused screensaver isn't)
    showNav("No screenshot: " + (c.what ? c.what + " only shows on the TV" : c.title.replace(/^The/, "the"))); return; }
  $("shot").disabled = true; showNav("Taking a screenshot...");
  try {
    const r = await fetch(`/shot?t=${encodeURIComponent(TOKEN)}`);
    if (!r.ok) throw new Error(await r.text());
    const name = ((r.headers.get("Content-Disposition") || "").match(/filename="([^"]+)"/) || [])[1] || "Fire TV.png";
    const url = URL.createObjectURL(await r.blob()), a = document.createElement("a");
    a.href = url; a.download = name; document.body.append(a); a.click(); a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 10000);
    showNav("Screenshot saved to Downloads");
  } catch (e) { showNav("Screenshot failed: " + (e.message || e)); }
  $("shot").disabled = false;
};

// ---- app name in the bar: a click switches between the name and the raw package name
// Frames per second measured with dev/measure while Home scrolls (specifications.md, section 9)
const QNOTE = {sharp: "Sharpest, about 5 fps", balanced: "Balanced, about 12 fps", smooth: "Smoothest, about 18 fps"};
const QNOTE_FAST = {sharp: "Sharpest, about 17 fps", balanced: "Balanced, about 35 fps", smooth: "Smoothest, about 45 fps"};   // with x264
let fgLabel = "-", fgRaw = "-", fgShowRaw = false;
function showFg() { $("fg").textContent = fgShowRaw ? fgRaw : fgLabel;
  $("fg").title = fgShowRaw ? "Click to show the app name" : "Click to show the package name"; }
$("fg").onclick = () => { fgShowRaw = !fgShowRaw; showFg(); };

// ---- settings popover under the sliders button
function closeSettings() { $("settings").classList.remove("open"); $("setbtn").classList.remove("on"); }
$("setbtn").onclick = () => { const open = !$("settings").classList.contains("open");
  $("settings").classList.toggle("open", open); $("setbtn").classList.toggle("on", open); };
// A click outside closes it; a click on the TV picture that closes it is not sent to the TV.
document.addEventListener("pointerdown", e => {
  if (!$("settings").classList.contains("open") || $("setwrap").contains(e.target)) return;
  closeSettings(); if (e.target === cv) e.stopPropagation();
}, true);

// ---- one Sleep / Wake chip: shows what a click will do
function showSleep(asleep) {
  cov.asleep = asleep;
  const b = $("sleepbtn");
  b.dataset.k = asleep ? 224 : 223;
  b.querySelector("span").textContent = asleep ? "Wake" : "Sleep";
  b.querySelector("svg").innerHTML = ICONS[asleep ? "sun" : "moon"];
  b.title = asleep ? "Wake the TV" : "Put the TV to sleep";
  showWaking(false);
}
// Waking takes a few seconds: say so, and offer Wake again if the TV hasn't woken by then.
let wakeTimer = 0;
function showWaking(on) {
  clearTimeout(wakeTimer);
  cov.waking = on; showCover();
  if (on) wakeTimer = setTimeout(() => showWaking(false), 8000);
}
$("sleepbtn").addEventListener("pointerdown", () => { if ($("sleepbtn").dataset.k === "224") showWaking(true); });

// ---- "More" panel over the remote: every app, inputs, TV status and actions
let allApps = null, fgPkg = "", fgPart = false, pane = "apps", healthTimer = 0, rebootTimer = 0;
function openMore() { $("more").classList.add("open"); showPane(pane); }
function closeMore() { picking = null; $("pickbar").hidden = true; closeAppMenu(); $("more").classList.remove("open"); document.body.classList.remove("widepanel");
  clearInterval(healthTimer); disarmReboot(); cv.focus(); }
function showPane(p) {
  pane = p; clearInterval(healthTimer); disarmReboot();
  picking = null; $("pickbar").hidden = true;
  document.querySelectorAll("#mtabs button").forEach(b => b.classList.toggle("on", b.dataset.p === p));
  document.querySelectorAll("#more .pane").forEach(el => el.classList.toggle("on", el.id === "p-" + p));
  document.body.classList.toggle("widepanel", p === "script" || p === "tv");
  if (p === "apps") { send({t:"allapps"}); send({t:"inputs"}); $("appq").focus(); }
  else if (p === "script") { send({t:"scripts"}); $("scr").focus(); }
  else { send({t:"health"}); send({t:"info"}); send({t:"raw"}); healthTimer = setInterval(() => { if (!document.hidden) send({t:"health"}); }, 5000); updateCloseLabel(); }
}
$("morebtn").onclick = () => $("more").classList.contains("open") ? closeMore() : openMore();
$("mclose").onclick = closeMore;
document.querySelectorAll("#mtabs button").forEach(b => b.onclick = () => showPane(b.dataset.p));

function renderApps() {
  if (!allApps) return;
  const q = $("appq").value.trim().toLowerCase(), shown = allApps.filter(a => !q || a.l.toLowerCase().includes(q));
  const pick = picking !== null;   // (only apps can be chosen)
  let sys = 0;
  renderRecent();
  document.querySelectorAll(".sysitem").forEach(b => {
    b.hidden = pick || !!q && !(b.textContent + " " + b.title).toLowerCase().includes(q); sys += !b.hidden; });
  $("syslist").classList.toggle("none", !sys);
  // While searching, the inputs (not searched) step aside and the headings show only what matched.
  $("h-inputs").hidden = $("sources").hidden = !!q || pick;
  $("h-system").hidden = !sys;
  $("h-apps").hidden = !shown.length;
  if (!shown.length) { $("applist").innerHTML = sys ? "" : '<div class="note">No app matches</div>'; return; }
  $("applist").replaceChildren(...shown.map(appTile));
}
// The last three apps that were in front, however they were opened (while this window was open).
let recent = [];
try { recent = JSON.parse(localStorage.getItem("ftvRecent")) || []; } catch (e) {}
function noteRecent(p) {
  if (!allApps || !allApps.some(a => a.p === p) || recent[0] === p) return;
  recent = [p, ...recent.filter(x => x !== p)].slice(0, 6);   // a few spare, should one be uninstalled
  localStorage.setItem("ftvRecent", JSON.stringify(recent)); renderRecent(); }
function renderRecent() {
  const list = recent.map(p => (allApps || []).find(a => a.p === p)).filter(Boolean).slice(0, 3);
  $("h-recent").hidden = $("recentlist").hidden = !list.length || picking !== null || !!$("appq").value.trim();
  $("recentlist").replaceChildren(...list.map(appTile)); }
function appTile(a) {
    const b = document.createElement("button"), name = document.createElement("span");
    let pic;
    if (a.i) { pic = document.createElement("img"); pic.src = "data:image/png;base64," + a.i; pic.alt = ""; }
    else { pic = document.createElement("div"); pic.className = "ph"; pic.textContent = a.l.slice(0, 1); }
    b.className = "appitem"; b.title = a.u ? a.l + " \u00b7 right-click to uninstall" : a.l;
    name.textContent = a.l; b.append(pic, name);
    b.onclick = () => { if (picking !== null) { setApp(a); return; } send({t:"launch", p:a.p}); closeMore(); };
    b.oncontextmenu = e => { e.preventDefault(); if (picking === null) appMenu(a, e); };
    return b; }
$("appq").addEventListener("input", renderApps);

// Right-click on an app: confirm uninstalling it. Only apps the user installed (a.u) can go.
function appMenu(a, e) {
  $("appmsg").textContent = a.k ? `${a.l} is protected: ${a.k}, so it can't be uninstalled here.`
    : !a.u ? `${a.l} is built into the TV and can't be uninstalled.`
    : `Uninstall ${a.l}? Its data on the TV is deleted too.`;
  $("appdo").style.display = a.u ? "" : "none";
  $("appno").textContent = a.u ? "Cancel" : "OK";
  $("appdo").onclick = () => { send({t:"uninstall", p:a.p}); closeAppMenu(); };
  const m = $("appmenu"); m.classList.add("open");
  const w = m.offsetWidth, h = m.offsetHeight;
  m.style.left = Math.max(8, Math.min(e.clientX, innerWidth - w - 8)) + "px";
  m.style.top = Math.max(8, Math.min(e.clientY, innerHeight - h - 8)) + "px";
  $("appno").focus();   // Enter cancels: removing takes a deliberate click
}
function closeAppMenu() { $("appmenu").classList.remove("open"); }
$("appno").onclick = closeAppMenu;
document.addEventListener("pointerdown", e => { if (!$("appmenu").contains(e.target)) closeAppMenu(); }, true);
$("appq").addEventListener("keydown", e => {   // Enter opens the first match
  if (e.key === "Enter") {
    const b = $("applist").querySelector(".appitem") || $("syslist").querySelector(".sysitem:not([hidden])");
    if (b) b.click(); } });
document.querySelectorAll(".sysitem").forEach(b => {
  b.onclick = () => { const a = b.dataset.sys; send(a === "search" ? {t:"search"} : {t:"system", a}); closeMore(); };
  b.oncontextmenu = e => e.preventDefault(); });

function showInputs(m) {   // HDMI inputs as chips next to Live TV: only those with something plugged in
  if (m.err) return;
  const on = m.list.filter(i => i.plugged);
  if (!on.length) { const n = document.createElement("span"); n.className = "none";
    n.textContent = "Nothing plugged into HDMI"; $("inlist").replaceChildren(n); return; }
  $("inlist").replaceChildren(...on.map(i => {
    const b = document.createElement("button");
    b.className = "srcbtn"; b.textContent = i.name; b.title = "Switch to " + i.name;
    b.onclick = () => { send({t:"input", id:i.id}); closeMore(); };
    return b; }));
}
$("livetv").onclick = () => { send({t:"key", c:170}); closeMore(); };

function size(n) { return n >= 1e9 ? (n / 1e9).toFixed(n >= 1e10 ? 0 : 1) + " GB" : Math.round(n / 1e6) + " MB"; }
function ago(s) { const d = Math.floor(s / 86400), h = Math.floor(s % 86400 / 3600), mi = Math.floor(s % 3600 / 60);
  return (d ? `${d} day${d > 1 ? "s" : ""} ${h} h` : h ? `${h} h ${mi} min` : `${mi} min`) + " ago"; }
// Names and numbers that identify this TV or home stay covered until clicked, so that a
// screenshot of the panel doesn't give them away.
const PRIVATE = new Set(["Name", "Serial number", "Network name", "Wi-Fi", "Address", "Tailscale address",
  "IPv6", "Hardware address", "Paired"]), uncovered = new Set();
function cover(b, k, v) {
  const draw = () => { const on = uncovered.has(k); b.textContent = on ? v : "\u2022".repeat(8);
    b.title = on ? "Click to hide" : "Click to show"; };
  b.className = "more"; b.onclick = () => { uncovered.has(k) ? uncovered.delete(k) : uncovered.add(k); draw(); }; draw(); }
function showHealth(m) {
  if (m.err) { $("stats").innerHTML = '<div class="note">The TV did not answer</div>'; return; }
  const rows = [];
  if (m.wifi) {
    const r = m.wifi.rssi, q = r >= -55 ? "Excellent" : r >= -67 ? "Good" : r >= -75 ? "Fair" : "Weak";
    rows.push(["Wi-Fi signal", `${q} (${r} dBm)`],
              ["Network name", m.wifi.ssid || "-"],
              ["Connection", [m.wifi.ghz && m.wifi.ghz + " GHz", m.wifi.mbps && m.wifi.mbps + " Mbps"].filter(Boolean).join(" \u00b7 ")]);
  } else rows.push(["Wi-Fi signal", "Not connected"]);
  if (m.storage) rows.push(["Storage", `${size(m.storage.free)} free of ${size(m.storage.total)}`, m.storage, .1]);
  if (m.memory) rows.push(["Memory", `${size(m.memory.free)} free of ${size(m.memory.total)}`, m.memory, .12]);
  if (m.uptime != null) rows.push(["Restarted", ago(m.uptime)]);
  if (m.route) rows.push(["Reached via", m.route.charAt(0).toUpperCase() + m.route.slice(1)]);
  $("stats").replaceChildren(...rows.map(([k, v, use, low]) => {
    const d = statRow(k, v);
    if (use && use.total) {   // a bar of what is used, amber once less than `low` of it is free
      const bar = document.createElement("i"), fill = document.createElement("b");
      bar.className = "use" + (use.free / use.total < low ? " low" : "");
      fill.style.width = Math.round(100 * (1 - use.free / use.total)) + "%"; bar.append(fill); d.append(bar); }
    return d; }));
}

// ---- Info tab: what the TV reports about itself, and a search over every property and setting
let infoRaw = [];
function statRow(k, v, full) {   // full: a longer form of v, shown by a click (and back)
  const d = document.createElement("div"), a = document.createElement("span"), b = document.createElement("span");
  d.className = "stat"; a.textContent = k; b.textContent = v; d.append(a, b);
  if (PRIVATE.has(k)) cover(b, k, v);
  else if (full && full !== v) { b.className = "more"; b.title = "Click to show it in full";
    b.onclick = () => { const long = b.textContent === v; b.textContent = long ? full : v;
      b.title = long ? "Click to shorten" : "Click to show it in full"; }; }
  return d; }
let infoAsked = 0;   // when Update was clicked (s): the button waits for details at least that new
function showInfo(m) {
  if (m.err || (m.saved || 0) >= infoAsked - 1) { $("infoupd").disabled = false; $("infoupd").textContent = "Update"; }
  if (m.err) { if (infoRaw.length) showNav(m.err); else $("infobox").innerHTML = '<div class="note">The TV did not answer</div>'; return; }
  // The model, software and hardware details are saved and read again only by Update.
  if (m.saved) { const d = new Date(m.saved * 1000);
    $("infosaved").textContent = "Read " + d.toLocaleDateString([], {month:"short", day:"numeric"}) + ", " +
      d.toLocaleTimeString([], {hour:"numeric", minute:"2-digit"});
    $("infohead").classList.add("on"); }
  // Each section is one line with a summary; a click opens it, and it stays open next time.
  $("infobox").replaceChildren(...m.sections.map(s => {
    const d = document.createElement("details"), h = document.createElement("summary"), t = document.createElement("span"), u = document.createElement("small");
    d.className = "isec"; d.open = openSecs.has(s.title); t.textContent = s.title; u.textContent = s.sum || ""; h.append(t, u);
    d.ontoggle = () => { d.open ? openSecs.add(s.title) : openSecs.delete(s.title); localStorage.setItem("ftvOpenSecs", JSON.stringify([...openSecs])); };
    d.append(h, ...s.rows.map(([k, v, full]) => k === "Language" ? statRow(k, languageName(v), v) : statRow(k, v, full))); return d; }));
  privateValues = m.sections.flatMap(x => x.rows).filter(([k, v]) => PRIVATE.has(k) && v.length > 3).map(r => r[1]);
  if (!liveRaw) setRaw(m.raw);   // a live reading is newer than the saved details
  else { markPrivate(); noteChanges(); }
}
let openSecs = new Set(), privateValues = [], liveRaw = false;
try { openSecs = new Set(JSON.parse(localStorage.getItem("ftvOpenSecs")) || []); } catch (e) {}
function languageName(tag) { try { return new Intl.DisplayNames(["en"], {type:"language", languageDisplay:"standard"}).of(tag); } catch (e) { return tag; } }
// Also covered: the same names and numbers as in the rows above, stored under another setting.
function markPrivate() { for (const x of infoRaw) if (privateValues.some(id => x.v.includes(id))) x.secret = true; }
function setRaw(raw) {
  infoRaw = raw.map(([src, k, v]) => {
    const name = propName(k), words = (name + " " + k.replace(/[._]/g, " ")).toLowerCase();
    return {k, v, name, src, words, find: words + " " + k.toLowerCase() + " " + v.toLowerCase(),
            inner: PROP_INNER.test(k), secret: v.length > 5 && ((PROP_SECRET.test(k) && !/^(true|false)$/.test(v)) || PROP_SECRET_VALUE.test(v))}; });
  // Shown first: settings, then what the TV can do, then the system's own workings.
  const rank = x => x.inner ? 2 : x.src === "property" ? 1 : 0;
  infoRaw.sort((a, b) => rank(a) - rank(b) || a.name.localeCompare(b.name));
  markPrivate();
  $("propq").placeholder = `Search all ${raw.length.toLocaleString()} settings`;
  if (topic !== "Changed") renderProps(true);
}
// ---- All settings: every property and setting of the TV, by topic or search
const TOPICS = {
  Picture: /\b(hdr|hdr10|dolby|vision|picture|display|panel|backlight|brightness|gamma|resolution|refresh|vrr|allm|memc|dimming|contrast|saturation|sharpness|colou?r)\b/,
  Sound: /\b(audio|sound|volume|speakers?|dts|atmos|arc|earc|mute|soundbar)\b/,
  HDMI: /\b(hdmi|hdmi\d|cec|edid|arc|earc|allm)\b/,
  Network: /\b(wi-?fi|wlan|dns|dhcp|ethernet|network|airplane|hotspot|captive)\b/,
  Bluetooth: /\b(bluetooth|bt|ble)\b/,
  Power: /\b(power|sleep|standby|wake|wakeup|screensaver|suspend|led|timeout)\b/,
  Accessibility: /\b(accessibility|captions?|captioning|talkback|magnification|font|inversion|daltonizer)\b/,
  Developer: /\b(adb|debug|developer|development|usb|oem unlock|mock)\b/};
// The system's own workings: left out of the topics, last in a search
const PROP_INNER = /^(dev\.mnt|cache_key|init\.svc|debug\.|log\.|pm\.dexopt|dalvik|ro\.crypto|ro\.vendor\.arm|ro\.lmk|partition|persist\.logd|vold|selinux|bluetooth\.profile)/;
const PROP_SECRET = /serial|ssid|mac_?addr|(^|[._])mac($|[._])|bssid|android_id|device_name|bluetooth_(name|address)|bdaddr|ecid|dsn|token|secret|passw|account|email|user_?name|uuid|[._]aid$|advertising_id|imei|lat(itude)?$|lon(gitude)?$/i;
const PROP_SECRET_VALUE = /([0-9a-f]{2}:){5}[0-9a-f]{2}|\b(192\.168|10\.\d+|100\.\d+|172\.(1[6-9]|2\d|3[01]))\.\d+\.\d+|[\w.]+@[\w-]+\.\w/i;
const PROP_WORDS = {wifi:"Wi-Fi", bt:"Bluetooth", hdmi:"HDMI", hdr:"HDR", cec:"CEC", arc:"ARC", earc:"eARC", dts:"DTS", usb:"USB",
  dns:"DNS", tv:"TV", ota:"OTA", tcl:"TCL", led:"LED", vrr:"VRR", allm:"ALLM", adb:"ADB", ui:"UI", id:"ID", memc:"MEMC", ai:"AI",
  edid:"EDID", ble:"BLE", ip:"IP", os:"OS", pq:"PQ", sdk:"SDK", cpu:"CPU", gpu:"GPU"};
function propName(k) {   // ro.feature.audio_arc -> Audio ARC (the real name is shown under it)
  const w = k.replace(/^(ro\.feature\.|persist\.(sys\.|odm\.|vendor\.)?(tcl\.)?(feature\.)?|ro\.|sys\.|vendor\.|tcl_(app_(settings_)?|sys_)?)/, "").replace(/^com\.amazon\.(tv\.)?/, "")
    .replace(/eARC/g, "earc").replace(/([a-z\d])([A-Z])/g, "$1 $2").split(/[._\s]+/).filter(Boolean)
    .map(x => PROP_WORDS[x.toLowerCase()] || (/^[A-Z\d]+$/.test(x) ? x : x.toLowerCase()));
  const t = w.join(" ") || k; return t.startsWith("eARC") ? t : t.charAt(0).toUpperCase() + t.slice(1); }
function propValue(x) {
  if (!x.v || x.v === "null") return "Not set";
  if (x.v === "true" || x.v === "false") return x.v === "true" ? "Yes" : "No";
  if (/^ro\.feature\./.test(x.k) && /^[01]$/.test(x.v)) return x.v === "1" ? "Yes" : "No";   // elsewhere 0 and 1 may be numbers
  return x.v; }
let topic = "";
// Changed: each live reading is compared with the one before (kept between visits), and what
// differs is listed, newest first (not accessibility_enabled: the remote's own screen reader
// switches it). Kept as [hash, value]; for a covered value the hash alone.
let known = null, changes = [];
try { known = JSON.parse(localStorage.getItem("ftvKnown")); changes = JSON.parse(localStorage.getItem("ftvChanges")) || []; } catch (e) {}
const propId = x => (x.src === "property" ? "" : x.src.slice(9) + "/") + x.k;
function hash(s) { let h = 5381; for (const c of s) h = (h * 33 ^ c.charCodeAt(0)) >>> 0; return "#" + h.toString(36); }
function noteChanges() {
  const now = {}, at = Date.now(), found = [], first = !known;
  for (const x of infoRaw) if (!x.inner && x.k !== "accessibility_enabled") now[propId(x)] = x.secret ? [hash(x.v)] : [hash(x.v), x.v];
  if (!first) for (const id of new Set([...Object.keys(known), ...Object.keys(now)]))
    if ((known[id] || [])[0] !== (now[id] || [])[0]) found.push({id, at, from: (known[id] || ["", ""])[1], to: (now[id] || ["", ""])[1]});
  if (first || found.length) {
    known = now; changes = [...found, ...changes.filter(c => !found.some(f => f.id === c.id))].slice(0, 200);
    localStorage.setItem("ftvKnown", JSON.stringify(known)); localStorage.setItem("ftvChanges", JSON.stringify(changes)); }
  if (found.length || first) renderProps(true);
}
setInterval(() => { if (topic === "Changed" && pane === "tv" && $("more").classList.contains("open") && !document.hidden) send({t:"raw"}); }, 2000);
function changeTime(at) { const d = new Date(at), t = d.toLocaleTimeString([], {hour:"numeric", minute:"2-digit"});
  return d.toDateString() === new Date().toDateString() ? "Today, " + t : d.toLocaleDateString([], {month:"short", day:"numeric"}) + ", " + t; }
function renderChanges(words) {
  const list = $("proplist"), head = document.createElement("div"), say = document.createElement("span"), out = [];
  head.id = "propcount"; say.textContent = "Watching: change something on the TV and it shows up here."; head.append(say);
  if (changes.length) { const b = document.createElement("button"); b.textContent = "Clear";
    b.onclick = () => { changes = []; localStorage.setItem("ftvChanges", "[]"); renderProps(); }; head.append(b); }
  let when = "";
  for (const c of changes) {
    const k = c.id.replace(/^(global|secure|system)\//, ""), src = c.id === k ? "property" : "settings";
    const x = infoRaw.find(y => propId(y) === c.id) || {k, v:"", name:propName(k), src, words:k, secret:false};
    if (!words.every(w => (x.name + " " + k).toLowerCase().includes(w))) continue;
    const t = changeTime(c.at);
    if (t !== when) { const h = document.createElement("div"); h.className = "sect"; h.textContent = when = t; out.push(h); }
    const row = propRow(x, words), v = row.lastChild;
    if (!x.secret && c.from != null && c.to != null) {
      const was = document.createElement("s"); was.textContent = propValue({...x, v:c.from});
      v.replaceChildren(was, " \u2192 " + propValue({...x, v:c.to})); }
    out.push(row); }
  list.replaceChildren(head, ...out);
}
$("topics").replaceChildren(...["Changed", ...Object.keys(TOPICS)].map(t => {
  const b = document.createElement("button"); b.className = "srcbtn"; b.textContent = t;
  if (t === "Changed") b.title = "What is different on the TV since the last time, and as you change it";
  b.onclick = () => { topic = topic === t ? "" : t; renderProps(); if (topic === "Changed") send({t:"raw"}); }; return b; }));
function marked(text, words) {   // text with the search words highlighted
  const span = document.createElement("span"), low = text.toLowerCase(); let at = 0;
  while (at < text.length) {
    let i = -1, n = 0;
    for (const w of words) { const j = low.indexOf(w, at); if (j >= 0 && (i < 0 || j < i || (j === i && w.length > n))) { i = j; n = w.length; } }
    if (i < 0) break;
    const mk = document.createElement("mark"); mk.textContent = text.slice(i, i + n);
    span.append(text.slice(at, i), mk); at = i + n; }
  span.append(text.slice(at)); return span; }
async function copyText(t) {
  try { await navigator.clipboard.writeText(t); }
  catch (e) { const a = document.createElement("textarea"); a.value = t; document.body.append(a); a.select(); document.execCommand("copy"); a.remove(); } }
let propsShown = 100;
function propRow(x, words) {
  const d = document.createElement("div"), n = document.createElement("div"), v = document.createElement("div"), raw = document.createElement("small");
  const covered = () => x.secret && x.v && x.v !== "null" && !uncovered.has(x.k);
  const draw = () => { v.textContent = ""; const t = propValue(x);
    v.append(covered() ? "\u2022".repeat(8) : marked(t, words)); d.title = covered() ? "Click to show" : `Click to copy\n${x.k} = ${x.v}`; };
  d.className = "prop"; n.className = "pname"; v.className = "pval" + (propValue(x) === "Not set" ? " unset" : "");
  raw.append(marked(x.k, words)); n.append(marked(x.name, words), raw); d.append(n, v); draw();
  d.onclick = () => {
    if (covered()) { uncovered.add(x.k); draw(); return; }
    if (String(getSelection())) return;   // selecting text by hand
    copyText(`${x.k} = ${x.v}`); showNav("Copied " + x.k); };
  return d; }
function renderProps(more) {
  if (more !== true) propsShown = 100;
  const words = $("propq").value.toLowerCase().split(/\s+/).filter(Boolean), list = $("proplist");
  document.querySelectorAll("#topics button").forEach(b => b.classList.toggle("on", b.textContent === topic));
  if (!words.length && !topic) { list.replaceChildren(); return; }
  if (topic === "Changed") { renderChanges(words); return; }
  // Every word has to be somewhere in the name or value, in any order. A covered value isn't searched.
  const hits = infoRaw.filter(x => (!topic || (!x.inner && TOPICS[topic].test(x.words)))
    && words.every(w => (x.secret ? x.words + " " + x.k.toLowerCase() : x.find).includes(w)));
  const count = document.createElement("div"); count.id = "propcount";
  count.textContent = hits.length ? `${hits.length.toLocaleString()} setting${hits.length > 1 ? "s" : ""}`
    : topic && words.length ? `Nothing in ${topic} matches` : "Nothing matches";
  list.replaceChildren(count, ...hits.slice(0, propsShown).map(x => propRow(x, words)));
  if (hits.length > propsShown) { const b = document.createElement("button"); b.className = "rowbtn"; b.style.marginTop = "8px";
    b.textContent = `Show ${Math.min(100, hits.length - propsShown)} more`;
    b.onclick = () => { propsShown += 100; renderProps(true); }; list.append(b); }
}
$("propq").addEventListener("input", () => renderProps());
$("infoupd").onclick = () => { infoAsked = Date.now() / 1000; $("infoupd").disabled = true; $("infoupd").textContent = "Updating\u2026";
  send({t:"info", update:true}); };

function updateCloseLabel() {
  const none = !fgPkg || ["com.amazon.tv.launcher", "com.amazon.screensaver"].includes(fgPkg), a = allApps && allApps.find(x => x.p === fgPkg);
  $("closeapp").hidden = none;
  $("closeapp").firstChild.textContent = fgPart ? "Go Home" : "Close app";   // (parts of the TV are left, not closed)
  $("closewhat").textContent = fgPart ? "Leaves " + fgLabel : a ? a.l : fgLabel;
}
$("closeapp").onclick = () => { send({t:"closeapp"}); };
// Restart asks for a second click within 4 seconds.
function disarmReboot() { clearTimeout(rebootTimer); const b = $("reboot");
  b.classList.remove("armed"); b.firstChild.textContent = "Restart TV"; }
$("reboot").onclick = () => {
  const b = $("reboot");
  if (!b.classList.contains("armed")) {
    b.classList.add("armed"); b.firstChild.textContent = "Click again to restart";
    rebootTimer = setTimeout(disarmReboot, 4000); return; }
  disarmReboot(); send({t:"reboot"}); closeMore();
};

// ---- Script tab: write commands, run them; progress (also from the ftv command) shows below
let scriptRunning = false;
// Saved scripts live on the Mac (scripts/NAME.ftv). What is typed and not saved yet is kept per
// script in drafts ("" is the new, unnamed one), so picking another script never loses anything.
let saved = null, curScript = localStorage.getItem("ftvCurrent") || "", drafts, saving = null, scrArm = 0;
try { drafts = JSON.parse(localStorage.getItem("ftvDrafts")); } catch (e) {}
if (!drafts) drafts = {"": localStorage.getItem("ftvScript") || ""};
const savedSrc = n => { const x = (saved || []).find(x => x.n === n); return x ? x.s : null; };
const scriptText = n => n in drafts ? drafts[n] : savedSrc(n) || "";
function keepDraft() { drafts[curScript] = $("scr").value; storeDrafts(); renderPick(); }
function storeDrafts() {
  if (saved) for (const n of Object.keys(drafts)) if (n && drafts[n] === savedSrc(n)) delete drafts[n];
  localStorage.setItem("ftvDrafts", JSON.stringify(drafts)); localStorage.setItem("ftvCurrent", curScript); }
function renderPick() {
  const names = [...new Set([...(saved || []).map(x => x.n), ...Object.keys(drafts).filter(n => n), ...(curScript ? [curScript] : [])])]
    .sort((a, b) => a.localeCompare(b));
  $("scrpick").replaceChildren(...["", ...names].map(n => {
    const o = document.createElement("option"); o.value = n;
    o.textContent = n ? n + (n in drafts && drafts[n] !== savedSrc(n) ? " (edited)" : "") : "New script"; return o; }));
  $("scrpick").value = curScript;
  $("scrpick").disabled = !!rec;
  $("scrsave").disabled = !!rec || !$("scr").value.trim() || (!!curScript && $("scr").value === savedSrc(curScript));
  $("scrdel").hidden = !curScript; $("scrdel").disabled = !!rec;
}
function showScript(n) {
  curScript = n; if ($("scr").value !== scriptText(n)) $("scr").value = scriptText(n);
  naming(false); storeDrafts(); renderPick(); }
function disarmScr() { clearTimeout(scrArm); for (const [id, t] of [["scrsave", "Save"], ["scrdel", "Delete"]]) {
  $(id).classList.remove("armed"); $(id).textContent = t; } }
function armScr(id, label) {   // the first click asks, a second within 4 seconds does it
  if ($(id).classList.contains("armed")) { disarmScr(); return true; }
  disarmScr(); $(id).classList.add("armed"); $(id).textContent = label; scrArm = setTimeout(disarmScr, 4000); return false; }
function naming(on) { disarmScr(); $("scrhead").classList.toggle("naming", on); if (on) { $("scrname").value = ""; $("scrname").focus(); } }
function saveScript() {
  let n = curScript;
  if (!n) {
    if (!$("scrhead").classList.contains("naming")) { naming(true); return; }
    n = $("scrname").value.trim().replace(/\s+/g, " ");
    if (!n) { $("scrname").focus(); return; }
    if ((saved || []).some(x => x.n.toLowerCase() === n.toLowerCase()) && !armScr("scrsave", "Replace?")) return;
  }
  saving = {from:curScript, src:$("scr").value};
  send({t:"savescript", n, src:saving.src});
}
function showScripts(m) {
  saved = m.list;
  if (saving && m.err) { saving = null; showNav(m.err); return; }
  if (saving && m.saved) {
    if (drafts[saving.from] === saving.src) delete drafts[saving.from];
    if (curScript === saving.from) curScript = m.saved;
    if (saving.from !== m.saved) delete drafts[m.saved];
    saving = null;
  }
  if (m.gone && curScript === m.gone && !(m.gone in drafts)) curScript = "";
  if (rec) { renderPick(); return; }
  if ($("scrhead").classList.contains("naming") && !m.saved) { storeDrafts(); renderPick(); }
  else showScript(curScript);
}
$("scr").addEventListener("input", keepDraft);
$("scrpick").onchange = () => { showScript($("scrpick").value); $("scr").focus(); };
$("scrsave").onclick = saveScript;
$("scrdel").onclick = () => {
  if (!armScr("scrdel", "Delete?")) return;
  const n = curScript; delete drafts[n]; curScript = ""; showScript(""); send({t:"delscript", n}); };
$("scrname").addEventListener("input", disarmScr);
$("scrname").addEventListener("keydown", e => {
  e.stopPropagation();
  if (e.key === "Enter") { e.preventDefault(); saveScript(); }
  if (e.key === "Escape") { e.preventDefault(); naming(false); } });

// Record: what is done with the remote is added to the end of the script in the box.
let rec = null;
function recUi() { document.body.classList.toggle("recording", !!rec); $("scr").readOnly = !!rec;
  $("recbtn").textContent = rec ? "Stop recording" : "Record"; renderPick(); }
function toggleRec() {
  if (rec) { send({t:"record", on:false}); pane = "script"; openMore(); if (!ws || ws.readyState !== 1) recMsg({off:true}); return; }
  if (scriptRunning) { showNav("Stop the script first"); return; }
  if (!ws || ws.readyState !== 1) return;
  const base = $("scr").value;
  rec = {base: base && !base.endsWith("\n") ? base + "\n" : base, lines: []};
  send({t:"record", on:true}); naming(false); recUi(); closeMore();
}
function recMsg(m) {
  if (!rec) return;
  if (m.off) { rec = null; recUi(); $("scr").scrollTop = $("scr").scrollHeight; return; }
  if (m.again) rec.lines.pop();
  rec.lines.push(m.line);
  $("scr").value = rec.base + rec.lines.join("\n") + "\n";
  keepDraft();
}
$("recbtn").onclick = toggleRec;
$("recpill").onclick = toggleRec;
showScript(curScript);
function runOrStop() {
  if (scriptRunning) { send({t:"stopscript"}); return; }
  if (rec || !$("scr").value.trim()) return;
  send({t:"run", src:$("scr").value});
}
$("scrrun").onclick = runOrStop;
$("guidebtn").onclick = () => { $("p-script").classList.add("guide"); $("guide").scrollTop = 0; };
$("guideback").onclick = () => { $("p-script").classList.remove("guide"); $("scr").focus(); };
$("scr").addEventListener("keydown", e => {
  if (e.key === "Enter" && (e.metaKey || e.ctrlKey)) { e.preventDefault(); runOrStop(); }
  if (e.key !== "Escape") e.stopPropagation(); });   // Esc still closes the panel
function scriptMsg(m) {
  const out = $("scrout");
  if (m.state) {
    scriptRunning = m.state === "running";
    $("scrrun").classList.toggle("running", scriptRunning);
    $("scrrun").firstChild.textContent = scriptRunning ? "Stop" : "Run";
    if (scriptRunning) out.textContent = "";
    return;
  }
  const line = document.createElement("div");
  line.textContent = m.m;
  if (/^error/.test(m.m)) line.className = "err"; else if (m.m === "done") line.className = "ok";
  out.append(line);
  while (out.childNodes.length > 400) out.firstChild.remove();
  out.scrollTop = out.scrollHeight;
}

connect();
</script>
</body></html>
"""


# ------------------------------------------------------------------------- main

async def main():
    ap = argparse.ArgumentParser(description="The server of the Couch Remote app.")
    ap.add_argument("--via", choices=("auto", "home", "tailscale"), default="auto",
                    help="how to reach the TV (default: home network if reachable, else Tailscale)")
    tv = load_tv()
    ap.add_argument("--home", default=tv["home"], help="TV address on the home network (default: from the setup)")
    ap.add_argument("--tailscale", default=tv["tailscale"], help="TV address on the tailnet (default: from the setup)")
    ap.add_argument("--serial", help="use exactly this adb address instead")
    ap.add_argument("--adb", default=find_adb(), help="adb to use (default: this Mac's, or the one the setup gets)")
    ap.add_argument("--port", type=int, default=8766, help="local web port")
    ap.add_argument("--quality", choices=sorted(QUALITY), help="start at this quality (default: last used, else smooth)")
    ap.add_argument("--bitrate", type=float, default=0, help="override the quality's bit rate (Mbit/s)")
    ap.add_argument("--fps", type=int, default=60)
    ap.add_argument("--no-open", action="store_true", help=argparse.SUPPRESS)   # does nothing; the
    # LaunchAgent and installed copies of the app still pass it
    args = ap.parse_args()

    if not os.path.exists(SERVER_JAR):
        sys.exit(f"missing {SERVER_JAR}")

    journal.open(JOURNAL_FILE)

    def version():
        if os.path.exists(os.path.join(HERE, ".version")):   # (written by install)
            with open(os.path.join(HERE, ".version")) as f:
                return f.read().strip()[:60]
        r = subprocess.run(["git", "-C", HERE, "describe", "--always", "--dirty"], capture_output=True, text=True, timeout=5)
        return r.stdout.strip()
    try:
        code = await asyncio.to_thread(version)
    except Exception:  # noqa: BLE001
        code = ""
    note("start", code=code, pid=os.getpid())

    # Keep the token between runs so an open window reconnects by itself.
    token_file = os.path.join(HERE, ".token")
    try:
        with open(token_file) as f:
            token = f.read().strip()
    except OSError:
        token = ""
    if not re.fullmatch(r"[A-Za-z0-9_-]{20,}", token):
        token = secrets.token_urlsafe(18)
        fd = os.open(token_file, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write(token)
    hub = Hub()
    hub.device = Device(Adb(args.adb, args.serial or (args.tailscale if args.via == "tailscale" else args.home)), args, hub)
    hub.setup = Setup(hub)
    web = Web(hub, args.port, token)
    server = await asyncio.start_server(web.handle, "127.0.0.1", args.port)
    log(f"Couch Remote is running on port {args.port}")
    log("Press Ctrl+C to stop.")
    device_task = supervise(hub.device.run_forever, "connection loop")
    # Ctrl+C / kill set this; handled here so shutdown is quick and always tidy
    # (also when the process was started with Ctrl+C ignored, e.g. from a script).
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        try:
            loop.add_signal_handler(sig, stop.set)
        except (NotImplementedError, RuntimeError):
            pass
    try:
        await stop.wait()
    finally:
        log("stopping...")
        device_task.cancel()
        for c in list(hub.clients):  # open pages would otherwise hold shutdown
            c.writer.close()
        server.close()
        try:
            await asyncio.wait_for(hub.device.cleanup(), 5)
        except Exception:  # noqa: BLE001
            pass
        rest = [t for t in asyncio.all_tasks() if t is not asyncio.current_task()]
        for t in rest:
            t.cancel()
        if rest:
            await asyncio.wait(rest, timeout=2)
        print("Stopped.", flush=True)


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("\nStopped.")
