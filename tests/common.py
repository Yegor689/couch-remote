"""What the test files share: the server under test, check(), a pretend TV connection, and run().

Each tests/test_*.py also works by itself: python3 tests/test_apps.py
"""
import asyncio
import inspect
import os
import sys
import tempfile
import traceback
import types

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.dont_write_bytecode = True
import firetv_remote as fr  # noqa: E402

SERVER = os.path.join(ROOT, "firetv_remote.py")
with open(SERVER, encoding="utf-8") as _f:
    SERVER_SRC = _f.read()

# Made-up addresses, from the range kept for examples.
HOME, TAILSCALE = "192.0.2.1:5555", "192.0.2.2:5555"

# Whatever a test saves goes to a folder of its own that is deleted afterwards, never to the real
# settings, lists and scripts beside the server.
_folder = tempfile.TemporaryDirectory(prefix="ftv-test-")
for _name in ("QUALITY_FILE", "AUDIO_FILE", "STILLS_FILE", "SHORT_DELAY_FILE", "APPS_CACHE_FILE", "INFO_CACHE_FILE", "SCRIPTS_DIR",
              "TV_FILE", "ADB_DIR"):
    setattr(fr, _name, os.path.join(_folder.name, os.path.basename(getattr(fr, _name))))

failures = 0


def check(name, cond, detail=""):
    global failures
    print(("PASS " if cond else "FAIL ") + name + (f"  ({detail})" if detail != "" and not cond else ""))
    if not cond:
        failures += 1


def bare_device(pkg=""):
    """A Device that isn't connected to anything. d.hub.sent: what the pages were told."""
    args = types.SimpleNamespace(serial=None, via="auto", home=HOME, tailscale=TAILSCALE, quality="smooth", bitrate=0, fps=60)
    hub = types.SimpleNamespace(clients=set(), sent=[], resting=False)
    hub.broadcast_json = hub.sent.append
    try:
        asyncio.get_running_loop()
    except RuntimeError:   # (Python 3.9: a Device made outside a loop needs one to be set)
        asyncio.set_event_loop(asyncio.new_event_loop())
    d = fr.Device(fr.Adb("/bin/false", args.home), args, hub)
    d.w, d.h = 960, 540
    d.fg_pkg = pkg
    return d


def make_device(pkg):
    """...and one that writes its touches and keys down (d.touches, d.keys) instead of sending them."""
    d = bare_device(pkg)
    d.touches, d.keys = [], []
    d.touch = lambda a, x, y, pointer=fr.POINTER_FINGER: d.touches.append((a, int(x), int(y), pointer))
    d.key = lambda code, repeat=0: d.keys.append(code)
    return d


def web_of(d):
    """What Web.on_message needs to carry out a page's messages on this device."""
    return types.SimpleNamespace(hub=types.SimpleNamespace(device=d, broadcast_json=d.hub.sent.append))


def run(*tests):
    """Runs the tests in this order and ends the program. One that breaks doesn't hide the others."""
    for t in tests:
        try:
            if inspect.iscoroutinefunction(t):
                asyncio.run(t())
            else:
                t()
        except Exception as e:  # noqa: BLE001
            where = traceback.extract_tb(e.__traceback__)
            here = next((f for f in reversed(where) if os.sep + "tests" + os.sep in f.filename), where[-1])
            check(f"{t.__name__} broke off at line {here.lineno}", False, repr(e))
    print("all passed" if not failures else f"{failures} failed")
    sys.exit(1 if failures else 0)
