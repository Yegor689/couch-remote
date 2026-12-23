"""Offline tests for the guided setup (no TV and no internet needed).

Run:  python3 tests/test_setup.py

A made-up adb plays the TV: it says "unauthorized" until its file says the question was answered.
Checks addresses and the networks searched, that a new Mac waits for the setup, finding and allowing
a TV, what is said when that fails, that unsigned downloads are never used, installing Tailscale on
the TV, and that its address is saved by itself. The page's steps run in node.
"""
import asyncio
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import types

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
import firetv_remote as fr  # noqa: E402

TMP = tempfile.mkdtemp()
fr.TV_FILE = os.path.join(TMP, ".tv.json")      # not the real ones
fr.ADB_DIR = os.path.join(TMP, ".adb")
fr.HERE = TMP
fr.log = lambda *a, **k: None
STATE = os.path.join(TMP, "state")              # what the made-up TV answers to get-state
CALLS = os.path.join(TMP, "calls")
FAKE_ADB = os.path.join(TMP, "adb")
with open(FAKE_ADB, "w") as f:
    f.write(f"""#!/bin/bash
echo "$*" >> {CALLS}
[ "$1" = -s ] && shift 2
case "$1" in
  get-state) s=$(cat {STATE}); [ "$s" = device ] && echo device || {{ echo "error: device $s"; exit 1; }} ;;
  shell) echo Amazon; echo AFTEST ;;
  install) cat {TMP}/install; grep -q Success {TMP}/install ;;
esac
""")
os.chmod(FAKE_ADB, 0o755)
failures = 0


def check(name, cond, detail=""):
    global failures
    print(("PASS " if cond else "FAIL ") + name + (f"  ({detail})" if detail and not cond else ""))
    if not cond:
        failures += 1


def put(path, text):
    with open(path, "w") as f:
        f.write(text)


def make(home="", tailscale="", adb=FAKE_ADB):
    args = types.SimpleNamespace(serial=None, via="auto", home=home, tailscale=tailscale, quality="smooth", bitrate=0, fps=60)
    hub = fr.Hub()
    hub.sent = []
    hub.broadcast_json = hub.sent.append
    hub.device = fr.Device(fr.Adb(adb, home), args, hub)
    hub.setup = fr.Setup(hub)
    return hub, hub.device, hub.setup


async def until(cond, secs=8):
    end = asyncio.get_running_loop().time() + secs
    while not cond() and asyncio.get_running_loop().time() < end:
        await asyncio.sleep(0.02)
    return cond()


async def test_addresses():
    for typed, want in (("192.168.1.20", "192.168.1.20:5555"), (" 10.0.0.5:5556 ", "10.0.0.5:5556"), ("tv.local", "tv.local:5555"),
                        ("", ""), ("-s evil", ""), ("--help", ""), ("1.2.3.4; reboot", ""), ("1.2.3.4:99999", ""), ("a b", ""), (None, "")):
        check(f"address {typed!r}", fr.tv_address(typed) == want, fr.tv_address(typed))
    check("Tailscale addresses are told apart", fr.on_tailnet("100.64.0.10:5555") and not fr.on_tailnet("192.0.2.10:5555")
          and not fr.on_tailnet("100.12.0.1:5555") and not fr.on_tailnet("tv.local:5555"))
    nets = fr.home_networks("""lo0: flags=8049
	inet 127.0.0.1 netmask 0xff000000
en0: flags=8863
	inet 192.168.7.30 netmask 0xffffff00 broadcast 192.168.7.255
en5: flags=8863
	inet 10.1.2.3 netmask 0xffff0000 broadcast 10.1.255.255
en6: flags=8863
	inet 169.254.9.9 netmask 0xffff0000 broadcast 169.254.255.255
utun4: flags=8051
	inet 100.64.0.7 --> 100.64.0.7 netmask 0xffffffff
""")
    check("searches the home networks, not itself", len(nets) == 2 * 253 and "192.168.7.1" in nets and "192.168.7.30" not in nets, len(nets))
    check("a large network only around this Mac", all(a.startswith(("192.168.7.", "10.1.2.")) for a in nets))
    put(fr.TV_FILE, json.dumps({"home": "-x", "tailscale": "100.64.0.10:5555", "more": 1}))
    check("a broken saved address is left out", fr.load_tv() == {"home": "", "tailscale": "100.64.0.10:5555"}, fr.load_tv())
    os.remove(fr.TV_FILE)
    check("nothing saved: no addresses", fr.load_tv() == {"home": "", "tailscale": ""})


async def test_waits():
    hub, dev, _ = make()
    tried = []

    async def session():
        tried.append(list(dev.routes()))
        await asyncio.sleep(60)
    dev.session, dev.helpers_started = session, True
    hub.viewer_event.set()
    hub.clients.add(1)
    loop = asyncio.ensure_future(dev.run_forever())
    await until(lambda: dev.away)
    check("no TV yet: says so and doesn't try to connect", dev.away == "setup" and not tried, (dev.away, tried))
    check("routes say what isn't set up", dev.routes_msg()["unset"] == ["home", "tailscale"], dev.routes_msg())
    dev.set_addr("home", "192.0.2.10:5555")
    await until(lambda: tried)
    check("the setup isn't asked for any more", dev.away == "", dev.away)
    check("connects as soon as the setup has an address", tried == [[("home", "192.0.2.10:5555")]], tried)
    check("the address is saved, only for this user", fr.load_tv()["home"] == "192.0.2.10:5555"
          and os.stat(fr.TV_FILE).st_mode & 0o777 == 0o600)
    check("Tailscale stays out until it is set up", dev.routes_msg()["unset"] == ["tailscale"])
    loop.cancel()


async def test_use():
    server = await asyncio.start_server(lambda r, w: w.close(), "127.0.0.1", 0)
    addr = f"127.0.0.1:{server.sockets[0].getsockname()[1]}"
    hub, dev, su = make()
    put(STATE, "unauthorized")
    put(CALLS, "")
    su.act({"a": "use", "addr": addr})
    check("the page hears that the TV is asking", await until(lambda: su.asking) and any(m.get("asking") for m in hub.sent))
    check("no address is saved before Allow", dev.addrs["home"] == "")
    put(STATE, "device")
    await until(lambda: not su.busy)
    check("allowed: the TV is saved, with its name", dev.addrs["home"] == addr and su.tv == "Amazon AFTEST" and not su.err, (su.tv, su.err))
    check("it was asked anew (disconnect before connect)", open(CALLS).read().splitlines()[:2] == [f"disconnect {addr}", f"connect {addr}"])

    hub, dev, su = make()
    put(STATE, "unauthorized")
    su.act({"a": "use", "addr": addr})
    await until(lambda: su.asking)
    su.act({"a": "stop"})
    check("Cancel ends it without an error", await until(lambda: not su.busy) and not su.err and not su.asking and not dev.addrs["home"])

    put(STATE, "offline")
    su.act({"a": "use", "addr": addr})
    await until(lambda: su.err, 12)
    check("answers, but not to ADB: says what to do", "off and on again" in su.err, su.err)
    server.close()
    su.act({"a": "use", "addr": addr})
    await asyncio.sleep(0.05)
    await until(lambda: not su.busy)
    check("nothing answers: says so", "Nothing answers" in su.err, su.err)
    su.act({"a": "use", "addr": "-s x"})
    await asyncio.sleep(0.05)
    check("not an address: never given to adb", "isn't an address" in su.err, su.err)


async def test_find():
    _, dev, su = make()
    asked = []

    async def port_open(addr, timeout=2.0):
        asked.append(addr)
        return addr.endswith(".44:5555")
    dev.port_open = port_open
    fr.home_networks = lambda out: [f"192.0.2.{i}" for i in range(1, 255)]
    su.act({"a": "find"})
    await asyncio.sleep(0.05)
    await until(lambda: not su.busy)
    check("finds the TV", su.found == ["192.0.2.44:5555"] and len(asked) == 254, su.found)
    fr.home_networks = lambda out: []
    su.act({"a": "find"})
    await asyncio.sleep(0.05)
    await until(lambda: not su.busy)
    check("no network: says so", "isn't on a home network" in su.err, su.err)


async def test_downloads():
    _, dev, su = make(adb="")

    async def fetch(url, path, what):
        check(f"{what} comes over https from its maker", url.startswith(("https://dl.google.com/", "https://pkgs.tailscale.com/")), url)
        d = tempfile.mkdtemp()
        os.makedirs(os.path.join(d, "platform-tools"))
        shutil.copy(FAKE_ADB, os.path.join(d, "platform-tools", "adb"))
        subprocess.run(["/usr/bin/ditto", "-c", "-k", d, path], check=True)
    su.fetch = fetch
    opened, real = [], su.command

    async def command(*cmd, timeout=60):
        if cmd[0] == "/usr/bin/open":
            opened.append(cmd)
            return 0, ""
        return await real(*cmd, timeout=timeout)
    su.command = command
    find_adb, fr.find_adb = fr.find_adb, lambda: ""
    su.act({"a": "adb"})
    await asyncio.sleep(0.05)
    await until(lambda: not su.busy)
    check("an adb that Google didn't sign is refused", "isn't signed by Google" in su.err and not os.path.exists(fr.ADB_DIR), su.err)
    su.act({"a": "tsmac"})
    await asyncio.sleep(0.05)
    await until(lambda: not su.busy)
    check("a Tailscale installer that Tailscale didn't sign is never opened", "isn't signed by Tailscale" in su.err and not opened
          and not os.listdir(os.path.join(TMP, ".downloads")), su.err)
    fr.find_adb = find_adb


async def test_tailscale():
    hub, dev, su = make(home="192.0.2.10:5555")

    async def fetch(url, path, what):
        put(path, "apk")
    su.fetch = fetch
    su.act({"a": "tstv"})
    await asyncio.sleep(0.05)
    await until(lambda: not su.busy)
    check("no TV connected: says so", bool(su.err), su.err)
    dev.ctrl_writer = types.SimpleNamespace(close=lambda: None)
    sdk, started, loads = ["22"], [], []

    async def shell(cmd, timeout=30):
        return 0, sdk[0] if "version.sdk" in cmd else "package:/data/app/x\n@@\n    inet 192.0.2.10/24\n    inet 100.64.0.10/32 scope global tun0\n"
    dev.adb.shell = shell

    async def open_app(pkg):
        started.append(pkg)

    async def load_apps():
        loads.append(1)
    dev.open_app, dev.load_apps = open_app, load_apps
    for level, answer, say in (("22", "Success", "Fire OS 7 or newer"), ("34", "Failure [INSTALL_FAILED_INSUFFICIENT_STORAGE]", "too little free storage"),
                               ("34", "Failure [INSTALL_FAILED_SOMETHING]", "INSTALL_FAILED_SOMETHING")):
        sdk[0] = level
        put(os.path.join(TMP, "install"), answer)
        su.act({"a": "tstv"})
        await asyncio.sleep(0.05)
        await until(lambda: not su.busy)
        check(f"install fails, in words: {say}", say in su.err and not started, su.err)
    put(os.path.join(TMP, "install"), "Performing Streamed Install\nSuccess")
    su.act({"a": "tstv"})
    await asyncio.sleep(0.05)
    await until(lambda: started)
    check("installed: Tailscale opens on the TV", started == [fr.TAILSCALE_PKG] and not su.err and loads, (started, su.err))

    reach = [False]

    async def port_open(addr, timeout=2.0):
        return reach[0]

    async def command(*cmd, timeout=60):
        return 0, 'Some warning\n{"BackendState": "Running"}'
    dev.port_open, su.command, su.mac_app = port_open, command, lambda: "/Applications/Tailscale.app"
    await su.look()
    check("on both, but not reachable: not saved", su.ts == {"mac": "on", "tv": True, "addr": "100.64.0.10", "reach": False}
          and not dev.addrs["tailscale"], su.ts)
    reach[0] = True
    await su.look()
    check("reachable: the address is saved by itself", dev.addrs["tailscale"] == "100.64.0.10:5555" and fr.load_tv()["tailscale"])
    su.act({"a": "forget"})
    check("Stop using Tailscale removes it", dev.addrs["tailscale"] == "" and dev.routes_msg()["unset"] == ["tailscale"])
    check("a private address never reaches the journal", "addr" not in fr.note_message.__code__.co_consts)


async def test_chatty_tv():
    """A TV whose graphics driver prints between the screen reader's answers (seen on Android TV)."""
    helper = os.path.join(TMP, "helper")
    put(helper, """#!/bin/bash
case "$*" in *pkill*) exit ;; esac
echo READY
while read -r line; do echo "s_glBindAttribLocation: bind attrib 0 name position"; echo '{"img":"x"}'; done
""")
    os.chmod(helper, 0o755)
    reader = fr.ScreenReader(fr.Adb(helper, "x"))
    reader.on_change = lambda: None
    try:
        d = await reader.ask("shot 960 85", "img")
    except Exception as e:  # noqa: BLE001
        d = e
    check("other output between the answers is skipped", d == {"img": "x"}, repr(d))
    await reader.stop()
    await asyncio.sleep(0.1)   # (lets its pipes close before the loop does)


def test_remotes():
    """The remote a TV came with, from what it says about itself."""
    for name, out, want in (("a TCL TV", "AFTX1\nTCL/a/b:14/c\n4", "full"), ("another TV", "AFTX2\nHisense/a\n3", "pro"),
                            ("a 2023 4K stick", "AFTKM\nAmazon/a\n0", "apps"), ("the first Cube", "AFTA\nAmazon/a\n0", "basic"),
                            ("a known stick is never taken for a TV", "AFTMM\nTCL/a\n1", "simple"),
                            ("an unknown stick", "AFTX3\nAmazon/a\n0", "simple"), ("no answer", "", "simple"),
                            ("no count", "AFTX4\nTCL/a\nCan't find service", "simple")):
        check("remote of " + name, fr.remote_of(out)[0] == want, fr.remote_of(out))
    page = fr.PAGE
    names = set(re.findall(r"^  (\w+): \[\"[^\"]+\", \[", page[page.index("const REMOTES = {"):page.index("const icon = ")], re.M))
    check("the server only names remotes the page has", names >= set(fr.MODEL_REMOTES.values()) | {"full", "pro", "simple"}, names)


def test_page():
    node = shutil.which("node")
    if not node:
        print("SKIP the page's steps: node not found")
        return
    src = open(os.path.join(HERE, "..", "firetv_remote.py"), encoding="utf-8").read()
    js = (src[src.index("const KEY = {"):src.index('let drawn = "";')]
          + src[src.index("let su = null, suView"):src.index("function showSetup()")])
    r = subprocess.run([node, "-e", "const escHtml = s => String(s).replace(/</g, '&lt;'), ICONS = {}, sent = [], picked = [], store = {};"
                        "const localStorage = {getItem: k => k in store ? store[k] : null}, send = m => sent.push(m.p), pickApp = n => picked.push(n);" + js + r"""
      const base = {adb:true, busy:"", text:"", err:"", found:null, asking:false, tv:"", home:"", tailscale:"", live:false, ts:{}};
      const open = h => (h.match(/class="st now"[^]*?<b>(.*?)<\/b>/) || [])[1];
      const say = (n, ok, d) => console.log((ok ? "PASS " : "FAIL ") + n + (ok ? "" : "  (" + d + ")"));
      const tv = (o, on, done) => { su = {...base, ...o}; suOn = !!on; suDone = !!done; return setupTv(); };
      const away = o => { su = {...base, home:"h", live:true, ...o}; return setupAway(); };
      say("first step: ADB", open(tv({adb:false})) === "Get ADB", open(tv({adb:false})));
      say("then debugging", open(tv({})) === "Turn on ADB debugging on the TV", open(tv({})));
      say("then finding", open(tv({found:["192.0.2.44:5555"]}, 1)) === "Find the TV" && tv({found:["192.0.2.44:5555"]}, 1).includes('data-addr="192.0.2.44:5555"'));
      say("nothing found: what to check", tv({found:[]}, 1).includes("No TV answered"));
      say("the question on the TV", open(tv({busy:"use", asking:true}, 1)) === "Allow this Mac on the TV" && tv({busy:"use", asking:true}, 1).includes('data-a="again"'));
      say("connected, with the name made safe", open(tv({tv:"<b>x"}, 1, 1)) === "Connected to &lt;b>x", open(tv({tv:"<b>x"}, 1, 1)));
      say("Mac without Tailscale: download", away({ts:{mac:"none"}}).includes('data-a="tsmac"'));
      say("Mac signed out: open it", away({ts:{mac:"login"}}).includes('data-a="tsopen"') && away({ts:{mac:"login"}}).includes("Sign in"));
      say("TV without it: install", away({ts:{mac:"on", tv:false}}).includes('data-a="tstv"'));
      say("TV has it: open it there", away({ts:{mac:"on", tv:true, addr:""}}).includes('data-a="tstvopen"'));
      say("other account: says so", away({ts:{mac:"on", tv:true, addr:"100.64.0.10", reach:false}}).includes("same account"));
      say("done", away({tailscale:"100.64.0.10:5555", ts:{mac:"on", tv:true, addr:"100.64.0.10", reach:true}}).includes("<b>Ready</b>"));

      // the remotes
      const all = Object.keys(REMOTES), keys = h => (h.match(/data-(k|act|slot)=/g) || []).length;
      say("every remote has arrows, OK, Back, Home and Menu", all.every(r => [19, 20, 21, 22, 23, 4, 3, 82].every(k => remoteHtml(r).includes(`data-k="${k}"`))));
      say("only keys that exist", all.every(r => !remoteHtml(r).includes("undefined")));
      say("no key is on a remote twice", all.every(r => { const k = remoteHtml(r).match(/data-(k|act|slot)="[^"]+"/g); return new Set(k).size === k.length; }));
      say("a preview's keys do nothing", all.every(r => keys(remoteHtml(r)) > 11 && keys(remoteHtml(r, false)) === 0));
      say("the TV's own remote, until another is chosen", (fits = "pro", remoteName()) === "pro" && (store.remote = "basic", remoteName()) === "basic" && (store.remote = "gone", remoteName()) === "pro");
      onTv = new Set(["com.amazon.avod", "com.netflix.ninja"]);
      [0, 1, 2, 4].forEach(pressApp);
      say("app buttons: Prime Video's other package, and choosing for a missing or empty one",
          sent.join() === "com.amazon.avod,com.netflix.ninja" && picked.join() === "2,4", sent + " / " + picked);
      say("last step names the remote", (store.remote = "simple", tv({tv:"x"}, 1, 1)).includes("Your remote: <b>Simple</b>"));
    """], capture_output=True, text=True, timeout=30)
    print(r.stdout, end="")
    check("the page's steps", r.returncode == 0 and "FAIL" not in r.stdout and r.stdout.count("PASS") == 19, r.stderr[-400:])


async def main():
    await test_addresses()
    await asyncio.gather(test_waits())
    await test_use()
    await test_find()
    await test_downloads()
    await test_tailscale()
    await test_chatty_tv()

asyncio.run(main())
test_remotes()
test_page()
shutil.rmtree(TMP, ignore_errors=True)
print("all passed" if not failures else f"{failures} FAILED")
sys.exit(1 if failures else 0)
