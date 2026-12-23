"""Offline tests for uninstalling apps from the Apps tab (no TV needed).

Run:  python3 tests/test_uninstall.py

Checks that the app list marks apps the user installed, that only those can be removed,
that protected apps (Tailscale, Aurora, the Appstore) can never be removed, and what the page is told.
"""
import asyncio
import os
import sys
import types

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import firetv_remote as fr  # noqa: E402

failures = 0


def check(name, cond, detail=""):
    global failures
    print(("PASS " if cond else "FAIL ") + name + (f"  ({detail})" if detail and not cond else ""))
    if not cond:
        failures += 1


LIST_OUT = "\n".join([
    "package:app.lawnchair",
    "package:com.tailscale.ipn",
    "package:com.aurora.store",
    '{"p":"app.lawnchair","l":"Lawnchair","i":""}',
    '{"p":"com.tailscale.ipn","l":"Tailscale","i":""}',
    '{"p":"com.aurora.store","l":"Aurora Store","i":""}',
    '{"p":"com.amazon.venezia","l":"Appstore","i":""}',
    '{"p":"com.amazon.avod","l":"Prime Video","i":""}',
])


import tempfile
fr.APPS_CACHE_FILE = os.path.join(tempfile.mkdtemp(), ".apps.json")   # not the real one


def make_device(uninstall_out="Success\n"):
    args = types.SimpleNamespace(serial=None, via="auto", home="192.0.2.10:5555",
                                 tailscale="100.64.0.10:5555", quality="smooth", bitrate=0, fps=60)
    hub = types.SimpleNamespace(clients=set(), sent=[], resting=False)
    hub.broadcast_json = hub.sent.append
    d = fr.Device(fr.Adb("/bin/false", args.home), args, hub)
    d.said, d.ran = [], []
    d.say = d.said.append

    async def shell(cmd, timeout=30):
        return 0, LIST_OUT
    d.adb = types.SimpleNamespace(shell=shell)

    async def run(*a, timeout=30, serial=True):
        d.ran.append(a)
        return 0, uninstall_out
    d.adb.run = run
    return d


async def main():
    d = make_device()
    await d.load_apps()
    apps = {a["p"]: a for a in d.all_apps}
    check("user apps are marked", apps["app.lawnchair"].get("u") == 1)
    for p in ("com.tailscale.ipn", "com.aurora.store", "com.amazon.venezia"):
        check(f"{p}: protected, with a reason", "u" not in apps[p] and apps[p].get("k"), apps[p])
    check("built-in apps are not", "u" not in apps["com.amazon.avod"])

    await d.uninstall("com.amazon.avod")
    check("built-in: refused", not d.ran and "built into the TV" in d.said[-1], d.said[-1:])

    for route in ("tailscale", "home"):
        d.route_key = route
        await d.uninstall("com.tailscale.ipn")
        check(f"Tailscale ({route}): refused", not d.ran and "Tailscale is protected" in d.said[-1], d.said[-1:])
    for p, name in (("com.aurora.store", "Aurora Store"), ("com.amazon.venezia", "Appstore")):
        await d.uninstall(p)
        check(f"{name}: refused", not d.ran and d.said[-1].startswith(name + " is protected"), d.said[-1:])

    d.hub.sent.clear()
    await d.uninstall("app.lawnchair")
    check("user app: adb uninstall", d.ran == [("uninstall", "app.lawnchair")], d.ran)
    check("user app: gone from the list", "app.lawnchair" not in {a["p"] for a in d.all_apps})
    check("user app: page gets the new list",
          any(m.get("t") == "allapps" and all(a["p"] != "app.lawnchair" for a in m["apps"]) for m in d.hub.sent))
    check("user app: says so", d.said[-1] == "Uninstalled Lawnchair", d.said[-1:])

    d = make_device("Failure [DELETE_FAILED_DEVICE_POLICY_MANAGER]\n")
    await d.load_apps()
    await d.uninstall("app.lawnchair")
    check("failure: reason shown", "DELETE_FAILED_DEVICE_POLICY_MANAGER" in d.said[-1], d.said[-1:])
    check("failure: still listed", "app.lawnchair" in {a["p"] for a in d.all_apps})

    # The list is kept on the Mac: icons are drawn again only when the installed apps change.
    calls, check_out = [], ["package:app.lawnchair\n@@all\npackage:app.lawnchair versionCode:1\n@@off\n"]

    async def shell(cmd, timeout=30):
        calls.append("check" if cmd == fr.APPS_CHECK_CMD else "draw")
        return 0, check_out[0] if cmd == fr.APPS_CHECK_CMD else LIST_OUT
    os.remove(fr.APPS_CACHE_FILE)
    d = make_device()
    d.adb.shell = shell
    await d.load_apps()
    check("no saved list: check, then draw the icons", calls == ["check", "draw"], calls)
    calls.clear()
    d = make_device()
    d.adb.shell = shell
    await d.load_apps()
    check("saved list, nothing changed: only the check", calls == ["check"] and d.all_apps, calls)
    check("...user apps from the check", d.user_pkgs == {"app.lawnchair"}, d.user_pkgs)
    calls.clear()
    check_out[0] = check_out[0].replace("versionCode:1", "versionCode:2")   # an app was updated
    await d.load_apps()
    check("an app updated: icons drawn again", calls == ["check", "draw"], calls)

    # The remote's app buttons follow what is installed, without connecting again.
    last = lambda: [m["installed"] for m in d.hub.sent if m.get("t") == "apps"][-1:]  # noqa: E731
    d.hub.sent.clear()
    await d.load_apps()
    check("nothing came or went: the buttons aren't told again", last() == [], last())
    check_out[0] = check_out[0].replace("@@off", "package:new.app versionCode:7\n@@off")
    await d.load_apps()
    check("a new app: the buttons know", last() == [["app.lawnchair", "new.app"]], last())

    async def gone(*a, **k):
        return 0, "Success\n"
    d.adb.run = gone
    await d.uninstall("app.lawnchair")
    check("uninstalled: the buttons know, and it can't be started", last() == [["new.app"]]
          and "app.lawnchair" not in d.installed, last())

    # Asking for the list while a refresh runs (a second page): the known list comes at once.
    d.hub.sent.clear()
    d.more = lambda kind, fn: None      # as if the refresh were already running (this one starts none)
    fr.Web.on_message(types.SimpleNamespace(hub=types.SimpleNamespace(device=d, broadcast_json=d.hub.sent.append)),
                      {"t": "allapps"})
    check("a second asker gets the known list at once", any(m.get("t") == "allapps" for m in d.hub.sent), d.hub.sent)


asyncio.run(main())
print("all passed" if not failures else f"{failures} failed")
sys.exit(1 if failures else 0)
