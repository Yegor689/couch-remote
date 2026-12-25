"""Apps, System buttons and inputs: listing, opening (also on a sleeping TV), closing, uninstalling (no TV needed)."""
import asyncio
import os
import types

from common import bare_device, check, fr, make_device, run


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


def apps_device(uninstall_out="Success\n"):
    d = bare_device()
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


async def uninstall_tests():
    """Only apps the user installed can be removed, and never Tailscale, Aurora or the Appstore."""
    d = apps_device()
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

    d = apps_device("Failure [DELETE_FAILED_DEVICE_POLICY_MANAGER]\n")
    await d.load_apps()
    await d.uninstall("app.lawnchair")
    check("failure: reason shown", "DELETE_FAILED_DEVICE_POLICY_MANAGER" in d.said[-1], d.said[-1:])
    check("failure: still listed", "app.lawnchair" in {a["p"] for a in d.all_apps})


async def app_list_tests():
    """The list is kept on the Mac: icons are drawn again only when the installed apps change."""
    calls, check_out = [], ["package:app.lawnchair\n@@all\npackage:app.lawnchair versionCode:1\n@@off\n"]

    async def shell(cmd, timeout=30):
        calls.append("check" if cmd == fr.APPS_CHECK_CMD else "draw")
        return 0, check_out[0] if cmd == fr.APPS_CHECK_CMD else LIST_OUT
    if os.path.exists(fr.APPS_CACHE_FILE):
        os.remove(fr.APPS_CACHE_FILE)
    d = apps_device()
    d.adb.shell = shell
    await d.load_apps()
    check("no saved list: check, then draw the icons", calls == ["check", "draw"], calls)
    calls.clear()
    d = apps_device()
    d.adb.shell = shell
    await d.load_apps()
    check("saved list, nothing changed: only the check", calls == ["check"] and d.all_apps, calls)
    check("...and the page is told", [m["apps"] for m in d.hub.sent if m["t"] == "allapps"] == [d.all_apps], d.hub.sent)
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


async def system_tests():
    """The More panel's System buttons: each opens its screen the right way; unknown names do nothing."""
    d = make_device(fr.LAUNCHER_PKG)
    started, shells, said = [], [], []
    d.start_app = started.append
    d.say = said.append

    async def shell(cmd, timeout=30):
        shells.append(cmd)
        return 0, "Starting: Intent { cmp=com.amazon.tv.launcher/.ui.MainSettingsActivity }"
    d.adb = types.SimpleNamespace(shell=shell)
    for name in ("settings", "quick", "ambient", "devtools"):
        await d.open_system(name)
    check("Settings and Dev tools are started by their activities",
          shells == ["am start -n com.amazon.tv.launcher/.ui.MainSettingsActivity", "am start -n com.amazon.ssm/.ControlPanel"], shells)
    check("Quick settings is the TV's Settings key", d.keys == [176], d.keys)
    check("Ambient starts as an app", started == ["com.amazon.screensaver"], started)

    async def failing(cmd, timeout=30):
        return 0, "Error: Activity class does not exist."
    d.adb.shell = failing
    await d.open_system("settings")
    check("a failed start says so", said == ["Couldn't open Settings"], said)

    hub = types.SimpleNamespace(device=d)
    web = types.SimpleNamespace(hub=hub)
    d.note_input = lambda: None
    ran = []
    d.more = lambda kind, fn: ran.append(kind)
    fr.Web.on_message(web, {"t": "system", "a": "settings"})
    fr.Web.on_message(web, {"t": "system", "a": "rm -rf"})
    check("only known System buttons run", ran == ["system"], ran)


async def wake_tests():
    """Opening something on a sleeping TV wakes it first, then opens it once it is awake."""
    fr.WAKE_SETTLE = 0
    d = make_device(fr.LAUNCHER_PKG)
    order = []
    d.key = lambda code, repeat=0: order.append(("key", code))
    d.start_app = lambda pkg: order.append(("start", pkg))
    reads = []

    async def read_foreground():
        reads.append(1)
        if len(reads) >= 2:
            d.tv_asleep = False   # awake on the second look
    d.read_foreground = read_foreground
    d.tv_asleep = True
    await d.open_app("com.netflix.ninja")
    check("asleep: wake key, wait until awake, then open", order == [("key", fr.KC_WAKEUP), ("start", "com.netflix.ninja")]
          and len(reads) == 2, (order, reads))
    order.clear()
    await d.open_app("com.netflix.ninja")
    check("awake: opens at once, no wake key", order == [("start", "com.netflix.ninja")], order)


async def wake_key_tests():
    """Live TV on a sleeping TV wakes it first; the last app clicked meanwhile is the one opened."""
    d = make_device(fr.LAUNCHER_PKG)
    order = []

    async def wake_first():
        order.append("wake")
        await asyncio.sleep(0.01)
        d.tv_asleep = False
    d.wake_first, d.tv_asleep = wake_first, True
    d.start_app = order.append
    web = types.SimpleNamespace(hub=types.SimpleNamespace(device=d))
    fr.Web.on_message(web, {"t": "key", "c": fr.KC_LIVE_TV})
    await d.more_tasks["launch"]
    check("Live TV asleep: wake, then the key", order == ["wake"] and d.keys == [fr.KC_LIVE_TV], (order, d.keys))
    d.keys.clear()
    d.tv_asleep, d.model_keys = False, fr.MODEL_KEYS["AFTKM"]
    for code in (fr.KC_LIVE_TV, fr.KC_RECENTS, 3):
        fr.Web.on_message(web, {"t": "key", "c": code})
    check("a stick's own codes for Live TV and Recent apps", d.keys == [300, 307, 3], d.keys)
    d.tv_asleep = True
    order.clear()
    d.all_apps, d.installed = [{"p": p, "l": p} for p in ("a.a", "c.c")], {"b.b"}   # (b: on the TV, not listed yet)
    d.launch("not.there")
    check("an app that isn't on the TV is never started", not order and "launch" not in {k for k, t in d.more_tasks.items() if not t.done()})
    for p in ("a.a", "b.b", "c.c"):
        d.launch(p)
    await d.more_tasks["launch"]
    check("clicks during the wake-up: the last one wins", order == ["wake", "a.a", "wake", "c.c"], order)


async def close_tests():
    """Close app never force-stops a part of the TV."""
    async def close(pkg, user=()):
        d = make_device(pkg)
        d.all_apps, d.user_pkgs, ran = [{"p": "com.amazon.firebat", "l": "Prime Video"}], set(user), []

        async def shell(command, timeout=0):
            ran.append(command)
            return 0, ""
        d.adb.shell = shell
        await d.close_app()
        return ran, d.keys
    for pkg in (fr.HDMI_PKG, "com.android.systemui", "com.amazon.tv.quicksettings.ui", "com.amazon.tv.livetv", "com.android.permissioncontroller"):
        got = await close(pkg)
        check(f"close with {pkg} in front goes Home", got == ([], [3]), got)
    for pkg, user in (("com.amazon.firebat", ()), ("com.netflix.ninja", ()), ("com.android.chrome", ("com.android.chrome",)), ("com.mediatek.AirplayAPK", ())):
        got = await close(pkg, user)
        check(f"close with {pkg} in front stops it", got == ([f"am force-stop {pkg}"], []), got)


async def input_tests():
    """HDMI inputs: listed from the TV's own lines, switched to with the key a universal remote sends."""
    out = "\n".join(f"TvInputInfo{{id=com.tcl.tvinput/.TvPassThroughService/HW{i}, pkg=x}}" for i in (15, 16, 17)) + "\n" + "\n".join(
        f"    TvInputHardwareInfo {{id={i}, type=9, audio_type=0, audio_addr=null, hdmi_port={n}, cable_connection_status={c}}}"
        for i, n, c in ((17, 3, 0), (15, 1, 2), (16, 2, 1), (99, 4, 1)))
    d = make_device(fr.LAUNCHER_PKG)

    async def shell(cmd, timeout=0):
        return 0, out
    d.adb.shell = shell
    await d.load_inputs()
    check("in order, with what is plugged in; one the TV has no input for is left out",
          [(i["name"], i["plugged"]) for i in d.inputs] == [("HDMI 1", False), ("HDMI 2", True), ("HDMI 3", True)], d.inputs)
    check("...and the page is told", d.hub.sent == [{"t": "inputs", "list": d.inputs}], d.hub.sent)
    await d.switch_input(d.inputs[1]["id"])
    check("HDMI 2 is its key", d.keys == [fr.KC_HDMI_1 + 1], d.keys)
    d.inputs = [*d.inputs, {"id": "x/5", "name": "HDMI 5", "plugged": True}]
    await d.switch_input("x/5")   # (the key after HDMI 4's is something else)
    check("an input without a key of its own: none is pressed", d.keys == [fr.KC_HDMI_1 + 1], d.keys)
    await d.switch_input("something/else")
    check("an input that isn't in the list: nothing", len(d.keys) == 1, d.keys)


async def reboot_tests():
    d = make_device(fr.LAUNCHER_PKG)
    ran = []

    async def run(*a, **k):
        ran.append(a)
        raise asyncio.TimeoutError
    d.adb.run = run
    await d.reboot()
    check("Restart: said, and no error when the TV is gone before it answers", ran == [("reboot",)] and "Restarting" in d.hub.sent[-1]["m"], (ran, d.hub.sent))


run(uninstall_tests, app_list_tests, system_tests, wake_tests, wake_key_tests, close_tests, input_tests, reboot_tests)
