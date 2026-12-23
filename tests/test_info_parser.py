# Info tab parser: made-up sample output (no real device details) -> readable rows.
import importlib.util
import os

spec = importlib.util.spec_from_file_location(
    "fr", os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "firetv_remote.py"))
fr = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fr)

SAMPLE = """@@props
[ro.product.model]: [AFTEXAMPLE]
[ro.product.manufacturer]: [Amazon]
[ro.build.fingerprint]: [TCL/X/Y:14/ABC/1:user/release-keys]
[ro.build.version.release]: [14]
[ro.build.version.sdk]: [34]
[ro.soc.manufacturer]: [Mediatek]
[ro.soc.model]: [t50]
[ro.hardware]: [mt5896]
[ro.product.cpu.abi]: [armeabi-v7a]
[ro.software.version_id]: [V8-TEST]
@@kernel
5.15.0-test
@@cores
4
@@mem
MemTotal:        2451288 kB
@@wm
Physical size: 3840x2160
Override size: 1920x1080
Physical density: 320
@@name
Test TV
@@dns
hostname
dns.example.com
@@gles
GLES: ARM, Mali-G52, OpenGL ES 3.2 v1.r44
@@hdr
HdrCapabilities{mSupportedHdrTypes=[1, 2, 3, 4], mMaxLuminance=100.0}
@@mode
width=3840, height=2160, fps=60.000004
@@ip
16: wlan0    inet 10.0.0.5/24 brd 10.0.0.255 scope global wlan0
20: tun1    inet 100.64.1.2/32 scope global tun1
16: wlan0    inet6 2001:db8::1/64 scope global temporary deprecated dynamic
16: wlan0    inet6 2001:db8::2/64 scope global dynamic
@@mac
00:11:22:33:44:55
@@bt
  Bonded devices:
    AA:BB:CC:DD:EE:FF [  LE  ] Remote

@@temp
Current temperatures from HAL:
	Temperature{mValue=58.5, mType=0, mName=CPU, mStatus=0}
@@wifi
mWifiInfo SSID: "TestNet", BSSID: x, RSSI: -60, Link speed: 866Mbps, Frequency: 5745MHz
@@pkgs
200
10
3
@@global
device_name=Test TV
@@secure
@@system
screen_brightness=100
@@date
Sun Dec 20 12:00:00 PST 2026
"""

r = fr.parse_info(SAMPLE)
rows = {(s["title"], k): v for s in r["sections"] for k, v, *_ in s["rows"]}
expect = {
    ("TV", "Name"): "Test TV",
    ("TV", "Made by"): "TCL, for Amazon",
    ("Software", "Android"): "14 (API 34)",
    ("Software", "Firmware"): "V8-TEST",
    ("Hardware", "Chip"): "Mediatek T50 (mt5896)",
    ("Hardware", "Graphics"): "ARM Mali-G52, OpenGL ES 3.2",
    ("Screen", "Resolution"): "3840 × 2160 at 60 Hz",
    ("Screen", "Menus drawn at"): "1920 × 1080, density 320",
    ("Screen", "HDR"): "Dolby Vision, HDR10, HLG, HDR10+",
    ("Hardware", "Temperature"): "58 °C",
    ("Network", "Address"): "10.0.0.5",
    ("Network", "Tailscale address"): "100.64.1.2",
    ("Network", "IPv6"): "2001:db8::2",
    ("Network", "Private DNS"): "dns.example.com",
    ("Bluetooth", "Paired"): "Remote (LE, AA:BB:CC:DD:EE:FF)",
    ("Apps", "You installed"): "10",
    ("Apps", "Built in"): "190",
    ("Region", "TV clock"): "Sun Dec 20, 12:00 PM",
}
fails = 0
for key, want in expect.items():
    got = rows.get(key)
    if got != want:
        print("FAIL", key, repr(got), "!=", repr(want))
        fails += 1
sums = {s["title"]: s["sum"] for s in r["sections"]}
for key, want in {"TV": "AFTEXAMPLE", "Screen": "4K, Dolby Vision", "Software": "Android 14", "Hardware": "Mediatek T50, 58 °C",
                  "Network": "Connected, Tailscale on", "Bluetooth": "1 paired", "Apps": "10 you installed"}.items():
    if sums.get(key) != want:
        print("FAIL summary", key, sums.get(key), "!=", want)
        fails += 1
if any(x in " ".join(sums.values()) for x in ("Test TV", "TestNet", "10.0.0.5", "AA:BB", "00:11")):
    print("FAIL a summary shows something private", sums)
    fails += 1
if fr.date_words("2025-12-05") != "Dec 5, 2025" or fr.date_words("") != "" or fr.clock_words("x") != "x":
    print("FAIL date_words / clock_words")
    fails += 1
LIVE = "@@props\n[a.b]: [1]\n@@global\nx=1\n@@secure\ny=a=b\n@@system\nz=null\n"
if fr.parse_raw(LIVE + "@@end\n") != [["property", "a.b", "1"], ["settings global", "x", "1"], ["settings secure", "y", "a=b"],
                                      ["settings system", "z", "null"]] or fr.parse_raw(LIVE) != []:
    print("FAIL parse_raw (and nothing from an incomplete answer)", fr.parse_raw(LIVE + "@@end\n"))
    fails += 1
raw = {(s, k): v for s, k, v in r["raw"]}
for key, want in {("property", "ro.hardware"): "mt5896", ("settings global", "device_name"): "Test TV",
                  ("settings system", "screen_brightness"): "100"}.items():
    if raw.get(key) != want:
        print("FAIL raw", key, raw.get(key))
        fails += 1
for given, want in {"Sun Sep 6 19:27:13 CST 2026": "Sep 6, 2026", "Mon Dec 21 01:02:03 2026": "Dec 21, 2026",
                    "2026-09-06": "2026-09-06"}.items():
    if fr.short_date(given) != want:
        print("FAIL short_date", given, fr.short_date(given))
        fails += 1

# The saved details: read once, then only the changing part, unless another TV answers or Update.
import asyncio, json, tempfile, types
fr.INFO_CACHE_FILE = os.path.join(tempfile.mkdtemp(), ".tvinfo.json")   # not the real one


def check(name, ok, got=None):
    global fails
    if not ok:
        print("FAIL", name, got)
        fails += 1


async def cache_tests():
    calls, serial = [], ["SN1"]

    async def shell(cmd, timeout=0):
        calls.append(cmd)
        out = SAMPLE if cmd.startswith(fr.INFO_FIXED_CMD) else ""
        if fr.INFO_LIVE_CMD in cmd:
            out += "\n@@serial\n" + serial[0] + "\n"
        return 0, out
    args = types.SimpleNamespace(serial=None, via="auto", home="h:5555", tailscale="t:5555",
                                 quality="smooth", bitrate=0, fps=60)
    hub = types.SimpleNamespace(clients=set(), sent=[], resting=False)
    hub.broadcast_json = hub.sent.append
    d = fr.Device(fr.Adb("/bin/false", args.home), args, hub)
    d.adb = types.SimpleNamespace(shell=shell)
    d.info_fixed = None
    await d.load_info()
    check("first: everything in one call", calls == [fr.INFO_FIXED_CMD + "; " + fr.INFO_LIVE_CMD], calls)
    saved = json.load(open(fr.INFO_CACHE_FILE))
    check("first: the fixed part is saved with the TV's serial", saved["serial"] == "SN1" and "@@props" in saved["out"]
          and "@@serial" not in saved["out"], saved.get("serial"))
    rows = {(s["title"], r[0]): r[1] for s in hub.sent[-1]["sections"] for r in s["rows"]}
    check("first: model shown", rows.get(("TV", "Model")) == "AFTEXAMPLE", rows)
    calls.clear()
    d.info = None
    d.info_fixed = fr.load_info_cache()          # as after a server restart
    await d.load_info()
    check("again: only the changing part", calls == [fr.INFO_LIVE_CMD], calls)
    rows = {(s["title"], r[0]): r[1] for s in hub.sent[-1]["sections"] for r in s["rows"]}
    check("again: model from the saved part", rows.get(("TV", "Model")) == "AFTEXAMPLE" and hub.sent[-1]["saved"] == saved["at"], rows)
    calls.clear(); serial[0] = "SN2"
    await d.load_info()
    check("another TV: its details are read", calls == [fr.INFO_LIVE_CMD, fr.INFO_FIXED_CMD], calls)
    check("another TV: saved under its serial", json.load(open(fr.INFO_CACHE_FILE))["serial"] == "SN2")
    calls.clear()
    await d.load_info(update=True)
    check("Update: everything again", calls == [fr.INFO_FIXED_CMD + "; " + fr.INFO_LIVE_CMD], calls)
    # Update clicked while the tab's opening read runs: it waits, then runs (not dropped).
    calls.clear()
    d.more("info", d.load_info)
    d.more("info", lambda: d.load_info(update=True), after=True)
    await d.more_tasks["info"]
    check("Update during a read runs after it", calls == [fr.INFO_LIVE_CMD, fr.INFO_FIXED_CMD + "; " + fr.INFO_LIVE_CMD], calls)
    # The TV drops off during Update: the saved details stay.
    good = open(fr.INFO_CACHE_FILE).read()

    async def offline(cmd, timeout=0):
        return 1, "error: device offline"
    d.adb.shell = offline
    try:
        await d.load_info(update=True)
        check("offline Update is an error", False)
    except RuntimeError:
        pass
    check("offline Update keeps the saved details", open(fr.INFO_CACHE_FILE).read() == good)
asyncio.run(cache_tests())
print("ALL PASS" if not fails else f"{fails} FAILED")
