# Couch Remote: reference specification

The working reference for changing this project. Read this before you start; update it when behaviour changes.

## 1. What it is

A Mac-side remote for Fire TV, made and measured on one TCL Fire TV (model AFTCHE92D8, Fire OS 14, Android 14). Where this says "the TV", that one is meant. It provides:

- live video of the TV screen, with optional sound on the Mac
- clicks, typing and an on-screen remote
- an app drawer, an input switcher and TV status
- a script language
- a guided setup, for the TV and for Tailscale

Everything runs over ADB, home network or Tailscale. Nothing is installed on the TV except two jars in `/data/local/tmp`, copied when a session starts if the TV's differ (`file_md5`, `copy_tests`).

```
 Mac app (WKWebView) ─┐
 dev/uishot (tests) ──┼─ ws/http 127.0.0.1:8766 ─ firetv_remote.py ─ adb ─ TV
 ftv (command line) ──┘        (token required)       │                  ├ scrcpy-server 5.1 (video, sound, input)
                                                     │                  ├ FtvrHelper (accessibility reader)
                                                     │                  └ FtvrApps (app list, one-shot)
```

## 2. Files

| Path | What |
|---|---|
| `firetv_remote.py` | The whole server and the page (`PAGE`, inline HTML/CSS/JS), ~6000 lines. **Standard library only, single file**: the LaunchAgent runs `python3 -I`, which leaves the script's folder off `sys.path`, so a second module would not import. |
| `ftv` | Command-line client for scripts. Installed next to the server; link it into a folder on the PATH to type just `ftv`. |
| `helper/FtvrHelper.java` | Long-running screen reader on the TV (UiAutomation through reflection). |
| `helper/FtvrApps.java` | One-shot app lister: label plus a 96 px icon as base64 PNG. |
| `helper/Xray.java` | The `xray` reading (display, processor, memory, network) for the page's System X-Ray; `app_process / Xray N` prints N readings on its own, without UiAutomation. |
| `helper/FtvrVideo.java` | The picture: mirrors the screen and passes it to `ftvr-x264`. Speaks scrcpy's socket protocol, so the server reads it like scrcpy's video. |
| `helper/encoder/` | `ftvr-x264.c`, the x264 encoder program (**GPL**, as x264 is: `COPYING`), and its `build.sh`. |
| `ftvr-x264`, `ftvr-x264-64` | That program, built (static): for 32-bit and for 64-bit ARM. The one that fits the TV is pushed to `/data/local/tmp/ftvr-x264`. |
| `helper/stubs/` | Names of the Android classes FtvrVideo uses, only for compiling. |
| `ftvr-helper.jar` | The helper classes, dexed. Pushed to `/data/local/tmp/ftvr-helper.jar` each session. |
| `scrcpy-server-v5.1` | Upstream scrcpy server, pushed to `/data/local/tmp/firetv-remote-server.jar`. |
| `macapp/` | Native Mac app: `main.swift` (WKWebView window), `Info.plist`, `build.sh`, `make_icon.swift`, `AppIcon.icns`. |
| `tests/` | Unit tests, one file per topic: clicks and keys, clicking with the arrows, typing on Search, apps and inputs, the screen's state, the picture, the connection to the TV, the web server, the page, scripts, the TV tab, the journal, the guided setup (with a made-up adb), the demo. `common.py`: what they share (`check`, a pretend TV connection, `run`); it points everything the server saves at a temporary folder, and the addresses in it are made up. `page_checks.js` runs the page's whole script on the stand-in browser `fake_page.js` (node). Run them all with `dev/check` after any change to the server. |
| `dev/` | The test loop: `check`, `restart`, `tvshot`, `uishot` (+ `uishot.swift`), `log` (reads the journal), `measure` (smoothness and delay). See section 8. |
| `.token` | Per-install secret; every HTTP/WS request needs `?t=<token>`. |
| `install`, `uninstall` | See Runtime. `uninstall` also removes our files from the TV. |
| `licenses/`, `NOTICE.md`, `LICENSE` | GPL-3.0 for the project, and the parts by others. |
| `.tv.json` | The TV's addresses (0600). |
| `.adb/` | The adb the setup downloaded, if the Mac had none (`find_adb`). |
| `.quality` `.stills` `.audio` | Saved settings (`smooth` / `on` / `off` and so on). |

`install` copies the program (not the dev tools) to `~/Library/Application Support/Couch Remote`, builds the app and starts the server; the saved settings, `.token` and `scripts/` live there. `install --here` runs the server from the repository instead, which the `dev/` tools need. `.gitignore` keeps out `.token`, `.tv.json`, the saved settings and downloads.

**Runtime:**
- LaunchAgent: `~/Library/LaunchAgents/local.couch-remote.plist`. Written by `install`: it runs the newest `python3` found (3.9 or newer, so macOS's own will do) with `-I firetv_remote.py --no-open` and KeepAlive, and names the app in `AssociatedBundleIdentifiers`, so macOS asks for access to the local network in the app's name (`--no-open` does nothing any more).
- The page works only in the Mac app and `dev/uishot`, which mark themselves with the `ftvr` message handler. A browser gets one line saying to open the app, and no connection is made.
- Restart: `launchctl kickstart -k gui/$(id -u)/local.couch-remote`.
- Log, for reading: `~/Library/Logs/couch-remote.log`. Lines carry the date; routine encoder lines go only to the journal (`log(..., quiet=True)`). Over 1 MB the older half is dropped (`trim_log`).
- Journal, for diagnosing: `~/Library/Logs/couch-remote-events.jsonl`, read with `dev/log`. One JSON line for each event (`note(kind, …)`, class `Journal`): server starts with the code version, connections, inputs, the app in front, pages in view, the message over the picture, page errors, the picture's frames and delay every 30 s, encoder restarts and why, commands to the TV that took over `SLOW`=2 s or got no answer, and errors with where they were raised. When the picture is over 2 s behind or a command gets no answer, it also notes which processes keep the TV busy (`look_why`, at most every `STALL_GAP`=120 s). Only this user can read it (0600); typed text and script text go in only as a length, the access token and the Wi-Fi's name never. It keeps at most two files of 4 MB (`test_journal.py`).
- Mac app: `~/Applications/Couch Remote.app`. Rebuild with `macapp/build.sh`; this is only needed when `main.swift` changes, not for page changes. Open windows reload by themselves after a server restart.

## 3. The TV

- **First read while asleep:** now and then the helper's first screen read after connecting to a sleeping TV takes over 6 s (seen before and after `watch` was added); the reader restarts by itself.

The TV's own menus (side menu, Settings tiles, items not to press, `click` quirks) are mapped in `tv-map.md`.

- **Addresses:** `.tv.json`, `{home, tailscale}`, written by the setup (`Device.set_addr`); empty means not set up, and that route is left out. `--home` / `--tailscale` override them.
- **Routes:** `--via auto` tries home first, then Tailscale. The page's settings popover changes the preference.
- **Tailscale** on the TV is the always-on VPN and is whitelisted from Doze. Node keys expire; the user has to disable expiry in the Tailscale admin console.
- **Screen:** 1920×1080 UI. Script coordinates are always in 1920×1080. Video is smaller (`smooth` 960×540, `balanced` 720p, `sharp` 1080p); `Device.w/h` is the current video size.
- **Encoding, x264 (`Device.fast`):** `FtvrVideo` mirrors the screen into an `ImageReader` and copies each frame into one of two shared buffers; `ftvr-x264` converts the colours on one thread and encodes on four (`ultrafast`, `zerolatency`, even quality 23 up to the size's bit rate). While both buffers are busy a new frame replaces the waiting one, so nothing queues and no frame cap is needed. The shared memory is handed over through a socket: SELinux forbids opening it by path, and a file would wear the TV's flash. A key frame is made on request (`reset_video`), from the last picture if the screen is still. The Mac's decoder shows a picture only once the next one has come, so when the screen stops moving the last one is sent twice more (after 100 ms each). `b_vfr_input` must stay off: with it x264 itself holds each picture back, and a still screen never appears. If x264 can't start, the session goes on with Android's encoder (`set_fast(False)`); the next session tries x264 again.
- **Encoding, Android's encoder (the fallback):** the TV encodes video in software. Measured while moving: 1080p about 10 fps, 720p about 21, 540p about 33. Each quality has a frame cap (`max_fps`: 1080p 5, 720p 15, 540p 25; see `QUALITY`, `Device.frame_cap`). At 1080p it always applies; at 720p and 540p only with the Shorten delay setting on (default on; `.shortdelay`; message `shortdelay {on}` both ways, a change restarts the stream there), because there it costs 2–3 fps. Without it the TV captures faster than the encoder compresses, the extra frames queue on the TV, and the picture runs behind the TV (up to 1.8 s at 1080p on a busy Home screen; ~0.1 s with the cap, at the same 8–9 fps). To measure: compare each frame's arrival time in the page with its capture time (`pts`); the growth of the difference is time spent waiting on the TV. "Sharp when still" swaps in a full-resolution JPEG once the picture is still for 0.45 s.
- **Input:** Fire OS screens ignore touch. Clicks there become accessibility focus+click, with a fallback of planned D-pad moves and OK. Ordinary Android apps get touch taps. `mode()` decides, using `DPAD_PREFIXES` on the foreground package.
- **Home screen text:** the launcher has no text field. Typing there drives the on-screen Search letter grid (`grid_typer`), so it is slower and asynchronous.
  - With the highlight's key known, letters are arrows + OK sent at once (milliseconds).
  - `open_search(nodes)`: no Home press when `fg_label()` is already Home (Home is pressed if Search isn't in view after all); `grid_typer` passes its own screen read so it isn't read twice. It logs `opened Search in N s`.
  - `enter_grid` after OK on the Search tab: with key positions known (`grid_keys`, kept across app changes, valid while the video width is the same) `enter_known_grid` watches the picture only (`grid_sample` → `grid_lit` / `grid_dark`): two "letters up, none lit" samples in a row (every letter key the same dark background, < `GRID_BG`, within `GRID_BG_SPREAD`), then Down (once more if no key lights within 1 s). Without positions, or if that fails, it reads the screen until the sliding page stops (`read_grid(expect=True)`), which takes seconds because reads are slow while the page loads; that read saves the positions.
  - Measured from Home: `type "hello"` 5.4–6.0 s before, about 1.5–1.7 s now (the first time after a server start still about 5 s); from Settings about 3.5 s.
- **DRM:** protected layers (Live TV, Prime Video, AirPlay video and others) show black in video, stills and screenshots. Do not try to get around this.
- **Sleep:** Power/Sleep (keys 26/223) only sleeps the TV; Wake is key 224. Sleep is detected with `IPowerManager.isInteractive`.
- **Animations:** do not set the animator scale to 0.5. It breaks the Fire OS hamburger menu; 1.0 and off are fine.
- **Sound:**
  - "TV only" is off.
  - "TV + Mac" uses `audio_source=playback` with `audio_dup=true`.
  - "Mac only" uses playback without dup; the TV goes silent through the LOOP_BACK route.
  - Never use `audio_source=output`: it plays at the TV's own per-device volume, stuck at 20/100.
- **HDMI inputs:** found with `dumpsys tv_input`. Switch with the keys 243–246 (`KEYCODE_TV_INPUT_HDMI_1`–`4`), which open Fire OS's input player. Checked 2026-12-24: opening `content://android.media.tv/passthrough/<id>` ends in Live TV's settings, and the player itself (`PassthroughPlayerActivity`) needs Amazon's `TUNE_INPUT` permission. Seen with nothing plugged in; not yet tried with a device on the input.

## 4. Server structure (`firetv_remote.py`)

| Piece | Role |
|---|---|
| `Adb` | `run()` / `shell()` with timeouts. |
| `ScreenReader` | Owns the FtvrHelper process. Android allows only one UiAutomation client. `ask(cmd, expect, background=)` queues requests: urgent ones (clicks, reads) go ahead of background ones (stills, foreground poll). |
| `Device` | One TV connection: the `session()` connect loop and helper loops (`poll_foreground`, `still_loop`, `probe_routes`, `idle_watch`). Also inputs (`key`, `text`, `touch`, `wheel` → `wheel_drag`, `click` → `dpad_click`, `start_app`, `hold_key`), the grid typer, and the More-panel jobs (`load_apps`, `load_inputs`, `switch_input`, `load_health`, `close_app`, `reboot`, `screenshot`). |
| `Program` | One scrcpy server on the TV. A session runs two: control and sound (`video=false`, for the whole session) and the picture (`video_loop`, `show_video`, only while a page is in view). When the picture stops, the next program is loaded at once and waits unconnected. `reset_video` goes to the picture's own control socket. Touches go to the control program, which has no picture and so takes positions on the 1920×1080 screen itself (`touch` converts them; scrcpy's `getEventPointAndDisplayId`). |
| `Setup` | The guided setup: one job at a time (`JOBS`), its state sent as `setup`. See section 9. |
| `Hub` | Open page connections and broadcasts. `viewer_event` keeps the TV connected; it disconnects `IDLE_DISCONNECT`=30 s after the last page closes. Running scripts count as viewers (`hub.scripts`). `video_wanted` is set while at least one page is in view (each page sends `visible {on}` when it opens and when `document.visibilitychange` fires; `WsClient.visible`). With every page minimised, hidden or covered the picture's program on the TV is stopped (see `Program`); sound, control, scripts and the helper go on. `still_loop` sends no stills meanwhile. `update_viewers()` keeps both events in step. `start_script()` runs one script at a time; a new one stops the old. |
| `Web` | HTTP and WebSocket. `on_message()` is **the single entry point for every input**. The page buttons, the keyboard and the script language all go through it. Add new actions there first. |
| Script section | `SCRIPT_HELP`, `parse_script()`, `Script` and `run_script()`, just above `class Hub`. |
| `PAGE` | The UI, inline HTML, CSS and JavaScript. |

Helpers worth reusing:
- `spawn()`: keeps a reference and logs failures.
- `supervise()`: restarts a loop that crashes.
- `Device.more(kind, coro)`: one job per kind; on failure it broadcasts `{"t": kind, "err": ...}`.
- `Device.say(msg)`: a short notice over the picture.
- `fg_msg()`: the name of the app in front.
- `SYSTEM_LABELS`: names for system screens.
- `remote_of(out)`: which of the page's remotes a TV came with (`REMOTE_CMD`, `MODEL_REMOTES`). `MODEL_KEYS`: devices with key codes of their own for Live TV and Recent apps.
- `HIDDEN_APPS`: apps left out of the app drawer.

## 5. Protocols

### HTTP (127.0.0.1 only; Host must be 127.0.0.1 or localhost; `?t=` token)

| Request | Answer |
|---|---|
| `GET /` | The page. |
| `GET /ws` | WebSocket. The Origin must be the page's own address. |
| `GET /shot` | A full-resolution PNG (`screencap -p`), up to 60 s over Tailscale; a detailed picture takes about 10 s at home. `&fast=1[&w=N]`: a JPEG from the screen reader instead (well under a second, N px wide, default 960); screens that refuse it (the Ambient screensaver) get the PNG. |
| `POST /run` | Body: script text, up to 64 KB. The reply streams one line per step; the last line is `done`, `error: …` or `stopped`. Hanging up stops the script. |

### WebSocket, page → server (JSON `t`)

| Message | Effect |
|---|---|
| `key {c}` | Android keycode. `KC_DEL` on the launcher goes to the grid typer. |
| `text {s}` | ≤`TEXT_LIMIT`=5000 characters (a key press, or a ⌘V paste). On the launcher this is grid typing (≤300). Elsewhere `inject_text`: Latin letters are typed by scrcpy in parts of ≤300 bytes; text with anything scrcpy has no key for (`has_key`: Cyrillic, emoji) is put into the focused box by the helper (`put`, `Device.put_text`: accessibility's set-text action at the cursor; a password box that already holds something refuses). Not through the TV's clipboard: tried in Aurora Store, the TV's on-screen keyboard ignores Paste and Ctrl+V. |
| `touch {a: 0 down / 1 up / 2 move, x, y}` | Coordinates in video pixels. The page sends it for a mouse drag (after 8 px), and in touch apps also for a press held still for 0.25 s (`HOLD_MS`), so long presses and moving icons work. The page learns the mode from `fg.mode`. |
| `click {x, y}` | Smart click: touch, or accessibility/D-pad. |
| `wheel {x, y, dx, dy, k}` | Two-finger scrolling (page px; `k` turns them into TV px). In touch apps it moves a virtual finger (`wheel_drag`: down at the pointer, follows, lifts 0.12 s after the last event), so gestures like a launcher's swipe up work. On Fire OS screens it presses arrow keys. |
| `launch {p}` | Opens a package, which must be installed. Also what the remote's app buttons send. |
| `search` | Opens Fire TV search. |
| `system {a: settings\|quick\|ambient\|devtools}` | The Apps tab's System buttons (`SYSTEM_SCREENS`, `Device.open_system`): Settings by `am start -n …/.ui.MainSettingsActivity` (it is a screen of the Home app), Quick settings by keycode 176 (the TV's Settings key opens Quick settings), Ambient by starting `com.amazon.screensaver`, Dev tools by `am start -n com.amazon.ssm/.ControlPanel` (Amazon's Developer Tools Menu, "System Status Monitor" in the app list; see `tv-map.md`). Unknown names are ignored. Profiles can't be offered: the picker activity is permission-protected (`checkStartAnyActivityPermission`). |
| `xray` | One System X-Ray reading (`Device.read_xray`, a background `more` job). The page asks every 1.5 s while its X-Ray is on. Answer: `{t:"xray", w, h, hz, app, appk, totalk, availk, rssi, ch, bps, cpu, temp, hot, vh, fps, behind}` (`app` is the front app's name; `ch` from `wifi_channel(freq)`; `bps` the download speed from the rx bytes since the last reading, `null` on the first), or `{t:"xray", err}`. |
| `blank` | Why is the picture black (`Device.read_blank`, `blank_reason`)? The page asks only while its picture is: after 2 s and 6 s, then once a minute when there is a reason (every 4 s for HDMI, where the question is quick), every 20 s when there is none, and again when another app is in front. Answer: `{t:"blank", why, app}`, `why` being `hdmi`, `airplay`, `protected`, `direct` or empty; `plugged`: what the TV says of the HDMI input. |
| `showsaver` | Show the paused screensaver's picture until it ends. |
| `rv` | Asks for a key frame. |
| `visible {on}` | This page is in view or not (handled in the WebSocket loop, before `on_message`). Video is read only while some page is in view. |
| `via {v}` | Route preference. |
| `setup {a, addr}` | The guided setup (`Setup.act`): `adb` download it, `find` search the network, `use` connect to `addr`, `stop`, `tsmac` / `tstv` get Tailscale for the Mac / the TV, `tsopen` / `tstvopen` open it there, `look` see how far Tailscale is, `forget` drop its address. The journal notes the step, never the address. |
| `audio {mode: off\|both\|mac}` | Sound mode. |
| `stills {on}` | Sharp still on or off. |
| `quality {q: sharp\|balanced\|smooth}` | Picture size. |
| `allapps`, `inputs`, `health`, `info` | Requests for the More panel's data. `allapps` sends the known list to every page at once, then refreshes it (a refresh already running starts no second one, and an unchanged list is not sent again). The refresh runs `APPS_CHECK_CMD` (~0.4 s: user packages, all packages with versions, turned-off packages) and redraws icons with `FtvrApps` (~3.6 s on the TV) only when that output's hash differs from the one saved with the list in `.apps.json`; the Apps tab opens in ~0.3 s after a server restart. `health` goes through the helper's `health` command (~50 ms on the TV) while it runs, else a shell command (~0.8 s). |
| `input {id}` | Switch HDMI input. |
| `enter` | The Mac's Enter key (`Device.enter`). With the TV's keyboard up it taps the keyboard's action key (from the helper's `ime`); otherwise it presses OK. Fire TV's keyboard treats every Enter keycode (66, 160) like OK and types the highlighted letter, so a tap on Next is the only way. |
| `closeapp` | Close the app in front (`am force-stop`). A part of the TV (`Device.tv_part`: `SYSTEM_LABELS`, or a system package that is neither in the app list nor installed by the user) is never stopped: Home is pressed instead. `fg.part` tells the page, whose button then says Go Home. |
| `uninstall {p}` | `Device.uninstall`: `adb uninstall` for apps in `user_pkgs` only (from `pm list packages -3`, read with the app list). Built-in apps and `KEEP_APPS` (Tailscale, Aurora Store, Amazon Appstore `com.amazon.venezia`; each with a reason) are refused with a message. On success the new app list is broadcast. |
| `reboot` | Restart the TV. |
| `run {src}`, `stopscript` | Start or stop a script. |
| `raw` | Read every property and setting live; answered with `raw {raw: [[source, name, value]]}` or `{err}`. |
| `scripts`, `savescript {n, src}`, `delscript {n}` | List, save or delete saved scripts. All answer `scripts {list: [{n, s}], saved, gone, err}`. |
| `record {on}` | Start or stop recording this page's input as script lines. |

### WebSocket, server → page

JSON messages:

| Message | Contents |
|---|---|
| `cfg {codec, w, h}` | Video decoder setup. |
| `size {w, h}` | Video size. |
| `status {s: live\|connecting\|reconnecting, m}` | Connection status. |
| `routes {home, tailscale, active, via, unset}` | Route status; `unset` lists the routes without an address. |
| `setup {adb, busy, text, err, found, asking, tv, home, tailscale, live, ts}` | The setup's state; the page works out the open step from it. |
| `fg {pkg, label, mode}` | App in front. |
| `sleep {on}` | TV asleep or awake. |
| `saver {on}` | The screensaver is on and its picture is paused. |
| `away {why}` | Why the TV can't be reached: `gone`, `unready` (it answers, adb doesn't) or empty. |
| `nav {m}` | Short notice over the picture. |
| `xray {…}` or `xray {err}` | A System X-Ray reading for the overlay (fields under `xray` above). |
| `apps {installed, remote}` | Every installed package, and the remote that suits this TV (`""` until it is known). |
| `allapps {apps:[{p, l, i, u}]}` | App list with icons; `u:1` marks apps that may be uninstalled; `k` carries a protected app's reason. |
| `inputs {list:[{id, name, plugged}]}` | HDMI inputs. |
| `health {wifi, storage, memory, uptime, route}` | TV status. |
| `info {sections:[{title, rows}], raw:[[source, key, value]], saved}` | Info tab: about 1,900 raw entries, ~110 KB. The server keeps the last answer and sends it first. `saved`: when the unchanging details were read (Unix seconds). A request `info {update:true}` reads them again. |
| `quality`, `stills`, `shortdelay`, `audio` | Current settings. |
| `live` | Stop showing the still. |
| `script {state: running\|idle}` or `script {m: line}` | Script progress. |
| `rec {line, again}` or `rec {off}` | Record: a new script line (`again`: it replaces the last one), or the end of the recording. |

Any of them can arrive as `{t, err}` instead.

Binary frames: byte 0 is the kind, bytes 1–8 a big-endian u64 pts, then the payload:
- 0: video delta
- 1: video key frame (H.264 Annex B)
- 2: still JPEG
- 3: PCM, s16le stereo 48 kHz

### FtvrHelper (stdin/stdout, one JSON line each)

| In | Out |
|---|---|
| `dump` | `{pkg, w, n:[[l, t, r, b, focused, label, class]]}`: focusable items; the label comes from the item or its text children. |
| `texts` | `{pkg, w, t:[[l, t, r, b, inFocused, text]]}`: every visible text or description. |
| `click X Y VW` | `{found, label, focus, click}` for the item at (X, Y) in a picture VW wide. It moves the highlight there and checks it landed; then `focus:1, click:0` and the server presses OK, as the remote would (Fire OS lists ignore accessibility clicks while reporting them done). Only items that can't take the highlight get an accessibility click (`click:1`). |
| `focus X Y VW` | The same without any click: it only moves the highlight (`focus:1` if it landed). Used by the script's `highlight`. |
| `ime` | `{up:0}` with no on-screen keyboard; `{up:1, x, y, w}` with the centre of its action key (Next, Go, Search, Done, Send) in screen pixels of a screen `w` wide; `{up:1}` if none is found. Reads the keyboard's window, so the helper asks for `FLAG_RETRIEVE_INTERACTIVE_WINDOWS`. |
| `pkg` | `{pkg, act, awake}`: `act` is the front activity's class (from `ActivityTaskManager.getFocusedRootTaskInfo`), needed because Fire TV's Settings screens share the launcher's package. The app in front is asked for its window on a thread of its own and given 0.4 s; busy or frozen, `pkg` is the activity's package (`ap`). *TV*, 2026-12-24, with an app frozen in front (`am freeze`): was 5.1 s with every other question waiting, now nothing slow. |
| `lit VW X Y …` | `{lit:[luma…]}` |
| `shot [MAXW] [Q]` | `{img: base64 jpeg, w, h}` |
| `xray` | `{w, h, hz, total, avail, pkg, app, rx, rssi, freq, ssid, cpu, idle, temp, hot, ms}` (`cpu`, `idle`: /proc/stat ticks; `temp`, `hot`: `IThermalService`, the CPU's °C and the thermal status), read the way Amazon's System X-Ray reads them: the display mode (`DisplayManagerGlobal` display 0), `ActivityManager.getMemoryInfo` (`total`, `avail` in kB), the front app's TotalPss (`app`, kB; `pkg` from the focused root task), rx bytes summed over `/proc/net/dev` without `lo`, and the WifiInfo line of `cmd wifi status`. Missing parts are left out; `rssi`/`freq`/`ssid` are absent on a wired link. X-Ray's per-app traffic ("Visible") and HDCP can't be read as the shell user (`getUidStats` returns −1; MediaDrm needs a package), so they are not offered. ~50–80 ms a reading. |
| `health` | `{ssid, rssi, freq, mbps, memtotal, memavail, disktotal, diskfree, up, ms}`: the TV tab's Status (memory in kB from `/proc/meminfo`, storage in bytes for `/data` as `df` shows it, uptime in s). `health_from_helper()` turns it into `parse_health()`'s form. ~30–50 ms. |
| `quit` | The helper exits. |

Notes:
- The helper connects with `FLAG_DONT_SUPPRESS_ACCESSIBILITY_SERVICES` (`connect`): without it Android turns every other accessibility service off while it runs (TalkBack, or one that belongs to another launcher). The platform's `UiAutomationShellWrapper` can't pass the flag on this Android, so its `connect()` is done by hand; if that fails, the plain one is used. (`uiautomator dump`, the fallback, still turns them off for its second or two.)
- The accessibility cache is cleared before every read, because Fire OS's launcher leaves it stale.
- `FtvrApps` usage: `CLASSPATH=/data/local/tmp/ftvr-helper.jar app_process / FtvrApps 96` prints `{"p","l","i"}` lines.

### scrcpy control (`send_ctrl`)

| Message | Packing |
|---|---|
| Key | `>BBiii`: type 0, action, keycode, repeat, meta |
| Text | `>BI` + UTF-8 |
| Touch | `>BBqiiHHHii` |
| Scroll | `>BiiHHhhi` (not used since two-finger scrolls became drags) |
| Start app | 16 |
| Reset video | 17 |

See scrcpy's `ControlMessageReader`.

## 6. Script language

The parser is `parse_script()`. There are two descriptions to keep in step: `SCRIPT_HELP` (compact, shown by `ftv help` and the `help` command) and the page's syntax guide (`#guide` in the Script tab: a fuller version with sections, tables and examples).

- **Layout:** one command per line, or `;` between commands. `#` starts a comment. Quotes keep spaces and `;`. `script_words` returns quoted words as `ScriptText` (a `str` subclass): they are always text, never keywords (`if "keyboard"` looks for that word); `script_kw()` checks for an unquoted keyword.
- **Checked first:** the whole script is parsed before anything runs; errors read `line N: …`.
- **Keys:** `up down left right ok back home menu play rewind forward mute vol+ vol- ch+ ch- settings livetv power sleep wake delete enter space input`. Other names, all listed in the help: `select pause backspace rew ff volup voldown chup chdown`. A count may follow: `down 3` or `down x3`. `press KEY` works too. `enter` sends the page's `enter` message, not keycode 66, so it taps Next while the TV's keyboard is up and presses OK otherwise; each press waits for the one before it.
- **Long press:** `hold KEY [TIME]`, default 1 s; more than 10 s is an error. This is key down, repeats every 50 ms, then key up.
- **Typing:** `type "TEXT"`. It waits until grid typing has finished.
- **Matching text** (`script_rank`, used by `click`, `highlight`, conditions and `open`): 0 the same text, 1 starts with it, 2 a later word starts with it (the character before is not a letter or digit), else no match. So `"on"` finds "Turn on" but not "Controllers". On screen, ties go to the smallest item; in `open`, to the first app in the list. Case and repeated spaces don't matter.
- **Opening apps:** `open NAME`. Ranks app names with `script_rank`; an exact package name wins. It loads the app list if needed.
  The System screens (`SYSTEM_SCREENS`: Settings, Quick settings, Ambient, Developer tools) open too, when no app has the name (`script_app`).
- **Clicking text:** `click "TEXT" [TIME]` waits for the text (`Script.find_wait`, default `SCRIPT_FIND_WAIT` = 5 s, saying "waiting for …" once), then clicks its centre through the `click` message and waits for the move to finish. A last word is the time if it has a unit (`5s`, `300ms`), or if the text before it was quoted (`click "Sign in" 15`), so `click Option 2` clicks "Option 2".
- **Several texts:** `click`, `highlight` and `scroll to` take `"A" or "B"`: the first listed that is on screen (a tuple in the tree). `or` is a keyword only when something in the list is quoted (`click Trick or Treat` is one text).
- **Scrolling:** `scroll [up|down|left|right] to "TEXT"` (default down; `Script.scroll`) presses the arrow until the text is on screen. The end of the list is 2 presses in a row that change nothing within `SCRIPT_SCROLL_WAIT`=0.6 s (12 when no highlight is reported, since it may move unseen); at most `SCRIPT_SCROLL_MAX`=100 presses.
- **Try:** `try COMMAND` → `("try", line, node)`, before click, highlight, scroll to, wait until, open, input and run: a `ScriptError` is reported as "skipped: …" and the script goes on. The step limit (`ScriptLimit`) is never skipped.
- **Saved scripts:** `scripts/NAME.ftv` (git-ignored, folder 0700, files 0600; names ignore case). `run NAME` → `("run", line, name, body)`, read and checked before anything runs, loops included. `stop` in it ends only that script. `ftv NAME` works through `script_shorthand` (`/run` only): real commands come first.
- **Error hints:** a near command, app, saved script or text on screen (`script_mean`, `script_closest`, difflib, 0.6–0.7 similar) is added to the error (`ScriptError.hint`).
- **Record:** while a page records (`record {on}`), its input goes through a `Recorder` queue, which writes each message as script lines (`rec {line, again}`; `again` replaces the last line) and then carries it out. One at a time, because a click's text has to be read before the click changes the screen. A click becomes `click "TEXT"` only if a script would find that same item, else `click X Y`. A pause of 1 s or more after something that loads becomes a `wait` (at most 5 s). Typed text is checked with the helper's `pw` first: in a password box, or if the helper can't say, only a comment is written. On-screen PINs are not recognised.
- **Highlight:** `highlight "TEXT" [TIME]` finds it the same way, then runs `Device.dpad_click(x, y, press=False)`: the helper's `focus` command, or the arrow-key route, without OK. It then checks (for up to 1.5 s) that the text is inside the highlight, and is an error if not.
- **Points:** `click X Y` (smart click), `tap X Y` (touch), `swipe X1 Y1 X2 Y2 [TIME]` (default 0.3 s). All in 1920×1080. Quoted numbers are text, not a point.
- **Conditions:** `[not] "TEXT"` (on screen), `[not] focused "TEXT"` (alias `highlighted`; only text inside the highlighted item), `[not] keyboard` (optional `up`; from the helper's `ime`), `[not] screen "NAME"` (matches `fg_label()` from its start only, `script_rank` 0 or 1, so "Settings" is not "Quick settings"; or the exact package; reads the foreground first). Parsed by `parse_script.condition()` to `(negate, kind, text, focused)`, kind `text`/`keyboard`/`screen`; `Script.check()` evaluates one, `Script.unmet()` words the error, `script_cond_src()` prints it back.
  Conditions join with `and` / `or` (`and` first): `("and"|"or", [conds])`. A plain text after `or` following `focused`, `screen` or `not "TEXT"` is an error, because it reads as if it shared that word.
- **Waiting:** `wait TIME` (`2`, `1.5s`, `300ms`, at most 10 min). `wait until COND [TIME]` (default `SCRIPT_COND_WAIT` = 10 s, an error on timeout) → `("do", line, "waituntil", (cond, limit))`. `wait for COND` is the same; `wait gone "TEXT"` is `wait until not "TEXT"`.
- **Blocks:** `if COND … [else if COND …] [else …] end` → `("if", line, cond, body, else_body)`; `repeat N … end` (N ≤ 1000) → `("repeat", line, n, body)`; `repeat until COND … end` → `("until", line, cond, body)`, checked before each round, an error after `SCRIPT_UNTIL_MAX` = 100 rounds. A run stops after 5000 steps.
- **Stop:** `stop ["TEXT"]` raises `ScriptStop`; `run_script` ends normally ("done", exit 0). With a text it is also shown over the picture.
- **Other commands:**
  - `search`
  - `look`: prints the screen's texts with centres; `>` marks the highlighted item. The header is `on screen (SCREEN):`, or `on screen (SCREEN, keyboard up):` when the helper's `ime` says the TV's keyboard is up (`Device.keyboard_up`)
  - `screenshot [NAME]`: saves `~/Downloads/NAME.png` without overwriting
  - `sound tv|mac|both`
  - `input hdmi N`
  - `close`
  - `say "TEXT"`: shown over the picture
  - `help`
- **Pacing:** 0.15 s between presses of one key command, 0.1 s after most steps (`Script.settle`), 0.3 s after clicks, 0.2 s after taps and swipes, 1 s after `input`, 0.8 s after `close`. `open` waits until the app is in front (`read_foreground`), then 0.3 s; after `SCRIPT_OPEN_WAIT`=10 s it is an error. Something else than Home that came up instead (a profile picker, a question) counts as open after 6 s. Conditions are polled every 0.35 s.
- **Running:**
  - `ftv '…'`, `ftv file.ftv`, or `… | ftv -`. Exit codes: 0 done, 1 error, 2 no server, 130 stopped, 141 output closed (for example `| head`; the script stops too).
  - In the page: More → Script, then Run or ⌘↩. The script is saved in localStorage, and progress from `ftv` runs shows there too. The **Syntax guide** button swaps the editor for the guide (`#p-script.guide`).
  - A script connects to the TV if no page is open, then reads the foreground once before its first step.
- **Adding a command:** parse it in `parse_script.command()` to a `("do", line, name, args)` tuple (use `script_kw()` for keywords, `condition()` for anything that takes a condition), carry it out in `Script.do()` (preferably by sending an `on_message` dict), add a line to `SCRIPT_HELP` and a row to the page's `#guide`, and add good and bad cases to `tests/test_script.py` (`EVERY_COMMAND`, `language_tests`).

## 7. The page

- **Layout:** `#stage`, which holds `#bar` and `#view > #pic > canvas#screen, #nav, #sleep`, and `#remote`, which holds `#rwrap`: the chips (Sleep/Wake, Sound with its `#soundmenu`, More) and the remote body. Keyboard and mouse help lives in the settings popover (`#help`).
- **Remotes:** `REMOTES` holds five, as rows of names from `KEY`, `vol`, `VOL`, `CH`, `ring`, and numbers for app buttons; `drawRemote()` draws the one in use into `#body`. Names: `basic`, `simple`, `apps`, `pro`, `full` (a TCL Fire TV's). `remoteName()`: the user's choice (localStorage `remote`), else the one that suits the TV (`remoteFits`), else `full`. The choice is a view of the setup (`setupRemotes`), opened with **Change remote** at the bottom of the remote (it was in the settings popover, where nobody found it) or from the setup's last step.
- **App buttons:** `slots` (localStorage `appButtons`), five of `{p, l, i}` or null, shared by all remotes. A right-click, or a click on an empty one or on an app this TV doesn't have, opens the Apps tab to choose (`pickApp`, `picking`); there a click then sets the button and opens nothing. `KNOWN_APPS` have a label of their own.
- **More panel:** `#more` covers the remote, with tabs Apps / TV / Script.
  - **Apps:** the search box first (`#appq`, it filters System and Apps), then three headed sections. Inputs: Live TV and the HDMI inputs that have something plugged in as chips (`#sources`; "Nothing plugged into HDMI" when none; hidden while searching, as it isn't searched). System: the System buttons (`#syslist`: Settings, Quick settings, Search, Ambient, Dev tools; line icons on blue tiles, `.sysitem`, two rows a third wide like the app columns, the second row centred). Apps: the app grid. A heading hides when its section has no match. The search matches a System button's name and hover text; Enter opens the first app match, else the first System match. Right-clicking a tile opens `#appmenu`: a confirm to uninstall (Cancel has focus), or why it can't be (built in, or protected, with `a.k` as the reason).
  - **Apps:** a Recent row first: the last three apps that were in front while this window was open (localStorage `ftvRecent`), hidden while searching.
  - **All settings** (TV tab, `#propq`, `#topics`): every property and setting (`infoRaw`), browsed by topic (`TOPICS`, matched on whole words of the name) or searched. All search words must occur in the name or value, in any order; a topic and a search combine. Each row has a readable name (`propName`), the real one under it, and the value: true/false, and 0/1 of `ro.feature.*` only, read No/Yes; others are shown as they are. A click copies `name = value`. The system's own workings (`PROP_INNER`) are left out of the topics and come last in a search. Values that identify the TV, home or an account (`PROP_SECRET`, `PROP_SECRET_VALUE`, or containing a `PRIVATE` value) are covered until clicked, and a search doesn't look inside them. 100 rows at a time.
  - **Changed** (the first topic): opening the TV tab reads every setting live (`raw`, `RAW_CMD`, 0.35 s), compared with the reading before (`noteChanges`; localStorage `ftvKnown`, a hash and, unless covered, the value). What differs is listed newest first, old and new value, one row for each setting (`ftvChanges`, at most 200, until Clear). While the list is open it reads again every 2 s, so a setting flipped on the TV shows at once. Left out: `PROP_INNER` and `accessibility_enabled`, which the remote's own helper switches. An incomplete reading is never compared.
  - **Details** (`parse_info`): each section is one line with a summary (`sum`, never anything private); a click opens it, and the page remembers which are open (`ftvOpenSecs`). What Status shows (Wi-Fi, memory, storage) is not repeated.
  - **TV:** Close app (only while an app is open), Status with bars of the storage and memory used (amber under 10% / 12% free), and Restart TV at the very bottom, which asks for a second click. What identifies the TV or home (`PRIVATE`: name, serial number, network name, addresses, paired Bluetooth devices) is covered with dots until clicked. Status (refreshed every 5 s), the `parse_info()` details (the model, software and hardware parts, `INFO_FIXED`, are read once and saved in `.tvinfo.json` with the TV's serial; each opening reads only the changing parts, `INFO_LIVE_CMD`, ~1.3 s instead of ~5.5 s; `#infohead` says when the details were saved, and its Update button sends `info {update:true}` to read everything again; another TV answering also reads them again; a row may carry a third, longer value: the short one is dotted-underlined and a click swaps them, used for Built: `short_date()` gives "Sep 6, 2026"), and a search over every property and setting (`#propq`, at most 300 results shown).
  - While TV or Script is open, `body.widepanel` widens `#remote` to 440 px.
- **Bar:** status with route, app name (a click shows the package id), and one rate indicator (`N fps` or `Sharp`). On the right are the settings popover (`#setbtn` → `#settings`, Route first (each route's dot shows whether it reaches the TV: green online, red offline, a ring while checking, from `probe_routes` every 5 s; the highlighted one is in use; hovering says it in words, e.g. "Online, in use"), then under headings: Picture (Size; then Shorten delay and When nothing moves indented as its options, `.srow.sub`; at 1080p both are hidden: Shorten delay always applies there, and there are no stills; then System X-Ray), and Keyboard and mouse, a key list in two column pairs (`#help`; keys filled, mouse actions outlined)), the screenshot button and fullscreen. At 1080p `showStillsAllowed(false)` hides When nothing moves and Shorten delay, because `still_loop` sends no stills when the video is already full width and the frame cap always applies; the saved choices count again at 720p and 540p.
- **System X-Ray** (`#xray`, setting saved as `localStorage.xray`): a translucent panel at the top left of the picture, clicks pass through. DISPLAY: `2160p` and `3840 × 2160 · 60.00 Hz`. MEMORY: the front app's PSS, a bar of app / other / free, Other = total − free − app and Free = available, in decimal units like X-Ray (MB, GB from 1000 MB). NETWORK: RSSI with four bars (−55/−67/−78/−89 dBm), Wi-Fi name and channel, download speed (`…` until the second reading). Off by default; it reads nothing while off.
- **Full screen:** in the Mac app the ⛶ button only toggles `body.picfs` through `pictureOnly(on)` in the page: the remote is hidden and the picture fills the window. The window itself is not touched, and Esc brings the remote back. The green button or ⌃⌘F is the native full screen. The app registers the `ftvr` message handler only so the page can tell it runs in the app; nothing is sent to it. Web fullscreen is off in the app (`isElementFullscreenEnabled = false`) because WKWebView left the page at its old size in a corner. In a browser the button uses element fullscreen on `#stage`.
- **Scaling:** `fitRemote()` zooms the remote to the window height, never below 60%. It also lines up the chips with the bar's status dot.
- **Icons:** inline SVG in `ICONS`; markup uses `<i data-i="name">`.
- **Keyboard:** arrows, Enter and Esc go to the TV as D-pad, OK and Back; ⌃H is Home and ⌃M Menu (by the key's place on layouts that aren't Latin); other typing is sent as text, and ⌘V sends the Mac's clipboard as one line. Text fields inside `#more` keep their keys. Esc closes the popover or panel first.
- **User preferences:**
  - Keep the UI uncluttered; put rarely used things in the settings popover or the More panel.
  - Don't add features nobody asked for.
  - Ask before visible actions on the TV: other people may be using it.

## 8. Building and testing

- **Helper jar:** `helper/build.sh`.
  It needs `r8-9.6.3.jar` from Google's maven (check its .sha1) in the git-ignored `dev/.bin/r8/`. A new jar is pushed on the next session (a server restart).
- **Encoder:** `helper/encoder/build.sh` (the first time it downloads zig and x264's source, ~55 MB, into `dev/.bin/`).
- **Mac app:** `macapp/build.sh [server folder] [python] [output.app]`; the first two are written into its `Info.plist`. It is ad-hoc signed and installs to `~/Applications` by default.
  - `--selftest` prints WebCodecs/H.264 support, status, app name and canvas size, then quits. `--shot` also clicks the screenshot button.
  - The `FTVR_EVAL='js…'` environment variable runs JavaScript after load, for driving the UI in tests.
- **The test loop (`dev/`):** use these instead of fixed pauses.
  - `dev/check`: every test file at once plus syntax checks of the server and the page JS; prints failures and one line (`ok: … in 6.6s`). `-v` lists each file's time. Exit 1 on any failure.
  - `dev/log [15m | 2h | 10:45] [--problems | --all | --follow | --load]`: what went wrong lately, then the timeline, from the journal. Look here first when something misbehaved. `--load` shows what the TV is busy with now. `dev/log 7d --days`: a line for each day, version and picture size (fps, delay, the TV's load, our share), and how much went wrong: use it to see whether a change made the picture better or worse.
  - `dev/measure [all | 720p 540p+ …]`: how smooth and how far behind the picture is on the TV: fps, delay, longest gap, encoder restarts, and the change since the last run (about 12 s for each setting; kept in `dev/.measurements.jsonl`). Exit 1 if the picture froze. It scrolls Home and reads `GET /frames`, the server's record of the last 3000 frames sent.
  - `dev/restart`: restarts the LaunchAgent and returns once the new server answers (about 0.6 s), then once a script can run on the TV (about 3 s). `--no-tv` skips the TV.
  - `dev/tvshot OUT [--crop X Y W H] [--width N] [--png]`: a TV screenshot in about 1 s, cropped (TV pixels, as `look` prints) and scaled. It uses `/shot?fast=1`; `--png` takes the slow exact PNG.
  - `dev/uishot OUT [--js CODE] [--until EXPR] [--el SELECTOR] [--size WxH]`: a picture of part of the page in about 0.6 s, with no window on screen. It loads the page in an off-screen WKWebView (occlusion detection off, so it keeps painting), waits for the page's WebSocket, runs `--js`, waits for `--until`, and saves `--el`. Built once from `dev/uishot.swift` into `dev/.bin/` (git-ignored). Example: `dev/uishot apps.png --js 'openMore(); showPane("apps")' --until allApps --el '#more'`.
  - `dev/uishot x --print EXPR` prints the value of a page expression (it may be a promise) instead of a picture: for measurements in the page. The picture-delay probe wraps `ws.onmessage`, records each video frame's arrival time and `pts`, presses Down/Up with `send({t:'key', c})`, and reports arrival minus capture time, less its minimum.
  - Tests keep pauses out: the script tests set `SCRIPT_KEY_GAP`, `SCRIPT_HIGHLIGHT_WAIT` and `SCRIPT_UNTIL_MAX` low and replace `Script.settle`. What remains slow tests real timing (scroll rate limit, long press in node, Search opening).
- **Window screenshots of the Mac app itself** (only for the app's own behaviour; the page is `dev/uishot`'s job): start a second app copy, find its window id with `CGWindowListCopyWindowInfo` filtered by pid, capture it with `screencapture -l <id>`, then kill that copy (only that pid). If the window is on another Space the capture comes out blank.
- **Without a TV:** Google's emulator with the `system-images;android-34;android-tv;arm64-v8a` image stands in for one. Give the server a `HOME` and an `ANDROID_ADB_SERVER_PORT` of its own to see the TV's "Allow" question, because the emulator already trusts this Mac's key.
- **Read-only checks against the TV:** `ftv look`, `ftv 'wait for "X" 2s'`, `/shot`. Prefer these to key presses unless the user is watching.

## 9. Expected behaviour

What the remote must do, as rules. Each rule names the test that checks it (`dev/check` runs them all, ~7 s); figures marked *TV* were measured on the TV and are re-checked as described at the end. A change that breaks a rule needs the rule changed here first.

### Pointer, wheel and keys (`test_clicks.py`, `test_arrows.py`, `test_page.py`)

- A click is a touch tap in apps and arrow presses plus OK on Fire OS's own screens (`DPAD_PREFIXES`). There is no setting for it.
- A quick click stays a click. A held press is a long press in a touch app, and stays a click on Fire OS. A long press followed by a move drags. A plain drag is a swipe.
- Two-finger scrolling in a touch app puts one finger down at the pointer, on its own pointer id, moves it with the scroll (scaled by `k`, TV pixels per page pixel), and lifts it once the scroll stops; the next scroll is a new finger. At the screen's edge the finger lifts and goes down again, so it never leaves the screen and always ends lifted. On Fire OS screens scrolling presses arrows and sends no touches.
- The helper tells by itself (`{"ev":1}`, `FtvrHelper.watch`) when another screen comes up or the TV sleeps or wakes; the server then asks `pkg` at once, again every `FG_SETTLE`=0.12 s until the window belongs to the activity in front (at most `FG_TRIES`=5: a panel has no activity of its own), and once more a second later. Otherwise it asks only every 3 s (`FG_EVERY_TOLD`), or every 1 s when the helper isn't running (`news_tests`). *TV*: noticed 0.2–0.45 s after Android's own switch (0.4–1.2 s, once 2 s, when asked every second); the helper uses under 1% of one core.
- A picture that can't be seen takes no blind input, and says so (`blindPicture`). With the TV asleep, waking or out of reach, the screensaver paused, or the last picture hidden: nothing. AirPlay and HDMI: nothing while black, and a swipe or drag never (they ended AirPlay). Protected or direct video: only a click or a long press, no swipe, right-click or middle-click. The message's own buttons, the remote and the keyboard always work. `blind_tests` tries every input with every message, both read from the page's code: a new one fails until `MAY_SEND` says what it should do.
- Inputs reach the TV in the order they were made (`Device.in_turn`): while Enter asks about the keyboard, or the helper puts text into a box, later inputs wait, and text that waits is joined into one (`order_tests`).
- A screen that can't be read: a click presses nothing and says so; in a script it is an error (`unreadable_tests`).
- Close never force-stops a part of the TV (`close_tests`).
- A size, delay, sound or route picked while connecting is applied as soon as the connection is up (`stream_options`, `options_tests`).
- Enter asks the helper for the on-screen keyboard: with it up, Enter taps its action key (Next, Go, Search…; scaled to the video); without a keyboard, without an action key, or without the helper, Enter is OK.
- Without the helper a click works out the way and walks it with the arrows (`arrow_tests`): it follows the item if the list scrolls, presses OK only once the highlight is on it, and gives up with a message after six tries. Not solved: if the item itself is no longer on screen, the one now under the click is taken.

### The server's front door and the page (`test_web.py`, `test_page.py`)
- The server listens on 127.0.0.1 only. Every address of it needs the token and this Mac's own host name; the live connection also needs the page's own origin. Anything else gets 403, runs nothing and is told nothing (`stranger_tests` fails if an address is added without being tried there).
- Broken requests and messages end or are skipped without harm to the next one; a message over 1 MB ends that connection. A page that falls behind gets no frames until the next key frame.
- `ftv`: hanging up (Ctrl-C) stops the script.
- The page and the server know the same messages, both ways (`contract_tests`).
- Restart takes two clicks, and closing the panel forgets the first. Uninstall asks, with Cancel ready for Enter; protected and built-in apps have no Uninstall button.
- Names, numbers and addresses that identify the TV or the home are covered until clicked, can't be found by searching for them, and are never stored by the page (only a hash).
- App names and script output are shown as text, never as part of the page.
- What is typed in the script box is kept when another script is picked, the page closes or saving fails.
- A held remote button stops when the window loses the focus.

### The connection (`test_connection.py`)
- The first way that answers and that adb reports as exactly `device` is used, the preferred one first; the other is disconnected. A lost connection is tried again after 2 s, a changed setting at once, and with nobody watching not until a page opens.
- Tidying up after a session never fails, also when every adb step times out.

### Typing on Fire TV Search (`test_grid_typing.py`)

- Every pair of letter-grid keys is reached by the planned route; fast typing types the right text without reading the screen, and Backspace removes letters in order.
- After a pause the highlighted key is found from pixels (one white key, the others dark), without reading the whole screen. Everything bright, or grey everywhere, means "not the Search grid".
- The grid's key positions are remembered, but not across video sizes. The first typing reads the screen once.
- Typing elsewhere opens Search once (and says so if no keyboard shows); a focused text box gets the text directly. From Home, Search opens without a Home press or screen reads (one Down onto the letters); from elsewhere Home is pressed first.
- A character the grid lacks is skipped with a message; the rest is typed. Backspace off the Search page is a plain Delete key. An arrow key or a click forgets the known highlight; Backspace keeps it.

### Script language (`test_script.py`)

- Typed text goes to the TV in parts of 300 characters; `tap` and `swipe` are one finger, down, along and up; `screenshot` never overwrites a file; a stopped or failed script lets the TV go again (`command_tests`).
- In the Script tab nothing typed is lost: unsaved edits are kept per script (localStorage `ftvDrafts`), marked "(edited)". Replacing another script and deleting ask for a second click. Record adds to the end of the script and closes the More panel; "Recording: stop" in the bar ends it.

- Every command in the reference parses; each mistake (unknown command, `down 0`, a missing `end`, `hold ok 11s`, removed words like `center` or `see`, …) is an error with a line number.
- Conditions have one form everywhere (`if`, `wait until`, `repeat until`): `[not] "TEXT"`, `focused "TEXT"`, `keyboard`, `screen "NAME"`. Quoted words are always text, never keywords. `wait for` = `wait until`; `wait gone` = `wait until not`.
- Text matches the whole text, then its start, then the start of a later word (`script_rank` 0/1/2); never the middle of a word. `screen "Settings"` does not match Quick settings.
- `click "TEXT"` waits up to 5 s for the text (or the time given); `highlight` moves without OK and says when the highlight did not move. `if focused` looks only at the highlighted item. `repeat until` stops as soon as its condition holds and gives up after 100 rounds with an error. `stop` ends the script as done. Script `enter` acts like the Mac's Enter. `look`'s first line tells whether the keyboard is up.

### Apps, System buttons and uninstalling (`test_apps.py`)

- The app list marks apps the user installed; only those can be uninstalled. Built-in apps are refused, and Tailscale, Aurora Store and the Appstore are protected over either route. A failed uninstall shows the reason and keeps the app listed; a successful one removes it from every page's list.
- A second page asking for the list gets the known one at once.
- The list is kept on the Mac (`.apps.json`): icons are drawn again only when installed apps, their versions, or which are turned off change.
- Opening anything (an app key, an app in the Apps tab, a System button, an HDMI input, a script's `open`) on a sleeping TV wakes it first (`wake_first`: KEYCODE_WAKEUP, then up to `WAKE_WAIT`=4 s until the helper says it is awake, then `WAKE_SETTLE`=1 s for Home to come up), then opens it; on an awake TV it opens at once (`wake_tests`).
- One message at a time stands over the picture (`coverNow`), the first that applies: this Mac is offline, the TV can't be reached, waking, sleeping, the screensaver, a black picture. The picture under it is hidden while it is only the last one there was (`cov.stale`), until a new frame comes.
- Can't reach the TV: shown once neither route answers (`gone`), or one answers but adb doesn't (`unready`, e.g. waiting for Allow). The same failure is logged once, not at every try (`away_tests`).
- The screensaver's picture is paused (`Device.check_rest`, `saver_tests`), as mirroring it kept the TV about 90% busy (43% without). Only `com.amazon.screensaver`'s `MainActivity`, not Ambient's settings. It is paused as soon as it comes up, also when opened from here (Ambient). Show brings it back until it ends; an input during it, for `SAVER_HOLD`=10 s. Wake sends Back, which returns to what was there before. Checked on the TV: noticed within about 1 s, picture back 1.4 s after Show.
- An app that isn't in the app list gets its name from the TV, asked once (`FtvrApps name PACKAGE`, `name_tests`).
- HDMI: the bar and the message name the input (`hdmi_now`, from `dumpsys tv_input`, ~70 ms) and say when the TV reports nothing plugged in.
- The camera button takes no screenshot that would be black (asleep, unreachable, AirPlay, HDMI, protected video); the paused screensaver can be taken.
- A black picture explains itself. The page samples its picture once a second (32×18; black = at least 80% of it) and after 2 s, then every 4 s while black, asks the server, which reads SurfaceFlinger's layers (~70 ms on the TV). AirPlay: its app in front and a sideband stream. Protected: a layer with `hasProtectedContent=true` (seen with Live TV) or a secure window. HDMI: known from the app in front alone (`HDMI_PKG`), as the TV can take over 10 s to answer while it switches inputs. Any other sideband stream: "Only visible on the TV". A picture that is just dark gets no message; the message goes when the picture returns. Clicks pass through it. Checked with the layer lines from real AirPlay and Live TV (`blank_tests`).
- While the TV sleeps the page hides the picture (only the last one before it slept) and offers Wake. Clicked, it says "Waking the TV..." until the TV is awake, or offers Wake again after 8 s.
- Search and Live TV wake a sleeping TV too. Apps clicked while something is still opening: the last one is opened after it (`wake_key_tests`). A script's `open` waits for the wake-up.
- Only the known System buttons run: Settings and Dev tools by their activities, Quick settings by the TV's Settings key, Ambient as an app. A failed start says so.

### TV tab (`test_info_parser.py`, `health_tests`)

- The details that don't change are read once and saved with the TV's serial (`.tvinfo.json`); later openings read only the changing part. Another TV answering, or Update, reads everything again. An Update clicked during a read runs after it.
- An incomplete answer (the TV dropped off) is an error and never replaces the saved details.
- Status comes from the helper's `health` reading in the same form as the shell parser's.
- The build date shows short (`Sep 6, 2026`); a click shows it in full.

### Video, X-Ray and the bar (`test_picture.py`, `test_screen.py`)

- x264 sends the picture whenever it can: no frame cap at any size, Shorten delay hidden (it does nothing then), and the captions are `QNOTE_FAST`. When it ends before its first frame, the picture comes from Android's encoder in the same session; when it ends later, the app reconnects; when that happens within `FAST_SOON`=10 s, `FAST_ENDS`=3 times in a row, Android's encoder is used until the server restarts. `LagGuard` only measures it and never asks for a key frame: there is no queue on the TV to drop, and a key frame is the largest one for a slow network (`pause_tests`). A missing or changed `ftvr-x264` is copied like the other files (`copy_tests`).
- Frame caps (Android's encoder only): 1080p 5, 720p 15, 540p 25 with Shorten delay on; off, 720p and 540p are uncapped. 1080p keeps its cap either way, so switching there does not restart the stream; elsewhere it does. The choice is saved and sent to every page.
- When the picture falls more than `LAG_LIMIT`=0.4 s behind its best (arrival time minus capture time, `LagGuard`), the TV's encoder is restarted (`reset_video`), dropping its queue; at most once every `LAG_RESET_GAP`=3 s, doubling up to `LAG_GAP_MAX`=24 s while the encoder doesn't act on them (a stalled TV; it once fell 34 s behind with a restart asked for every few seconds) (`lag_tests`), as each restart leaves a gap of ~0.6 s. Uncapped (720p and 540p with Shorten delay off) the limit is `LAG_LIMIT_UNCAPPED`=1 s. The frame caps prevent queueing in ordinary use; the guard covers a busy TV (a live TV preview on Home, little free memory), when 1080p measured 0.3 s typical, 0.86 s worst with the cap alone.
- The TV stays connected while a page is open (in view or not) or a script runs. The picture runs only while a page is in view: `PAUSE_AFTER`=3 s after the last one is hidden its program on the TV is stopped (a shorter look away changes nothing); in view again, the waiting one starts. Control and sound are not interrupted. A script alone needs no picture. With nothing open the idle clock runs (disconnect after 30 s).
- Stopping it is needed: an unread video socket does not rest the encoder, which went on at 85–155% of a core with nothing sent, and scrcpy gave up after 10 s ("Video socket send timeout") and dropped the connection. Stopped, on the moving screensaver: encoder 0%, video decoder 9% (40–100% while mirroring), whole TV about 43% busy (about 90% before). The picture is back after about 0.45 s (dark screen) to 1.3 s (screensaver), against 2.4 s without a waiting program, which costs about 40 MB and no processor time.
- With the picture stopped, the session still ends (and reconnects or disconnects as usual) when the control socket closes or the control program exits. A waiting program that ended is replaced. Clicks work without a picture, as its size is known from the quality. All in `pause_tests`.
- **The picture in the journal** (`note_picture`, `test_journal.py`, `pause_tests`): summed up every `PIC_EVERY`=30 s and whenever it ends, also after a short look. The rate counts only time in motion (`PicSum`: frames less than 0.4 s apart), as a still screen sends none. With x264 the sender on the TV adds (asked with control message 18, answered as a `STATS {json}` line, only the keys in `TV_STATS` are kept): the TV's load and our two programs' share of all four cores (the system's own work to mirror the screen is not in that share), temperature, free memory, and for a frame the ms it waited, was copied, encoded and sent, and the share skipped. Nothing is asked while no picture is shown.
- No first frame `NO_PICTURE`=3 s after the picture was started: `nopicture`, with what the TV says. Frames that reach a page which shows none of them for 3 s: `page stuck`. The encoder ending is named with its signal or code instead of a Python error.
- One encoder restart serves every page that needs a key frame: `reset_video` does nothing while one is due (`KEY_WAIT`=3 s), and a new picture starts with one. Pages keep the frames that arrive while their decoder is being made. (Opening a window used to restart the encoder 3–5 times.)
- The picture never freezes while the TV moves. A busy encoder acts on a restart only once no new frames are waiting, possibly not until the movement stops, so the old encoder's frames are always shown meanwhile (skipping them froze the picture for as long as things moved). Checked by `dev/measure` (FROZEN), not by a unit test.
- Hidden pages ask for no X-Ray or Status readings. An X-Ray error shows in the overlay, never as a popup.
- X-Ray (every 1.5 s while on): Picture (frames sent in the last 2 s, and how far behind the last one was, from `LagGuard`), Processor (load, temperature, a one-minute graph), Memory (free, and the app in front) and Network (speed with a graph, signal in the TV tab's words). The first reading has no load or speed: both are differences between two readings (125 kB in 1 s = 1 Mbps). Amber marks only what explains trouble: 0.6 s or more behind, load from 90%, Android slowing the TV down for heat, under 12% memory free, a weak signal. The Wi-Fi's name is never shown. The panel sits under the picture when 96 px are free there, else over its top left corner. A failed reading tells the page.
- The bar names the screen in front: the launcher's home is Home, its settings screen is Settings, an unknown activity is Home.

### Measured on the TV

Picture while Home scrolls with x264, `dev/measure 1080p 720p 540p`, 2026-12-23, three runs (captions `QNOTE_FAST`):

| Setting | fps | Typically behind | Worst 10% |
|---|---|---|---|
| 1080p | 15-19 | 0.10-0.13 s | 0.18-0.31 s |
| 720p | 34-36 | 0.05-0.06 s | 0.12 s |
| 540p | 42-50 | 0.02-0.04 s | 0.09-0.10 s |

After sleep and wake, and on a still screen, the page's picture matches a TV screenshot (0.1% of points differ clearly). Checked with `dev/uishot --print`, not by a unit test.

The same with Android's encoder (the fallback), `dev/measure all`, 2026-12-22, three runs. The settings' captions (`QNOTE`) use these; update them together.

| Setting | fps | Typically behind |
|---|---|---|
| 1080p | 5 | 0.2-0.35 s |
| 720p, Shorten delay off / on | 11-13 / 10-13 | 1.2-1.5 s / 0.4 s |
| 540p, Shorten delay off / on | 16-19 / 17-18 | 0.7-0.9 s / 0.3-0.9 s |

| What | Expected | How it was measured |
|---|---|---|
| Delay of the picture behind the TV, 1080p | ~0.1 s, worst ~0.3 s (1.3 s without the cap) | frame arrival in the page minus capture time (`pts`), Home screen, pressing Down/Up: `dev/uishot x --print` with the probe in section 8 |
| Same at 720p / 540p, Shorten delay on | 90% of frames within 0.2 s / 0.11 s | as above, after `send({t:'quality', q:…})` |
| Picture back after a page comes into view | ~0.6 s | `dev/uishot x --ready true --until 'frames > 0' --print` timing |
| Encoder while every page is hidden | not among the TV's busy processes (141% CPU while streaming) | `adb shell top -b -n 2 -d 3 -o %CPU,NAME -s 1` |
| Apps tab after a server restart | ~0.3 s (3.6 s when icons are drawn) | `dev/uishot x --js 'openMore(); showPane("apps")' --until allApps --print` timing |
| TV tab after a server restart | ~2.4 s (7.4 s reading everything) | the same with `showPane("tv")` |
| Status reading / X-Ray reading on the TV | ~30–50 ms / ~50–80 ms | the helper's `ms` field |
| Connecting | ~2 s | server log, from start to "connected" |
| Typing `hello` from Home | ~1.5 s | `ftv 'type "hello"'` timing |

The two encoders on this TV, 2026-12-23, two runs each (a program that feeds them the same drawn, scrolling screen; a kernel that is 64-bit runs both). The video is the same, byte for byte:

| | 1080p | 720p | 540p |
|---|---|---|---|
| 32-bit: time, processor time a picture | 22.2, 47.1 ms | 9.8, 20.4 ms | 6.2, 13.2 ms |
| 64-bit | 21.0, 45.4 ms | 9.6, 19.6 ms | 6.2, 12.7 ms |

So nothing is gained by giving the 64-bit one to a TV with 32-bit programs, and `getprop ro.product.cpu.abilist` decides: `arm64` gets it, everything else the 32-bit one (`copy_tests`).

### Guided setup (`test_setup.py`)

- With no address saved, or no adb on the Mac, the server doesn't try to connect: the page opens the setup by itself (`away: setup`), and a script says that no TV is set up. While the setup is open no key reaches the TV; Esc and the cross close it only once a TV is saved.
- **ADB:** the Mac's own is used if there is one. A downloaded one is used only when Google's signature on it is right (`ADB_SIGNED`).
- **Finding the TV:** asks port 5555 of the Mac's home networks (at most the 253 addresses around its own on each, never Tailscale's), 64 at a time, within about 4 s. It only connects to what the user clicks.
- **Allow:** connecting starts with a disconnect, so the TV asks again. The page says so while the TV asks; it gives up after `ALLOW_WAIT`=180 s. The address is saved only once the TV has accepted. An address in 100.64.0.0/10 is saved as the Tailscale one, any other as home.
- What a user types as an address is never handed to adb unless it looks like one (`tv_address`): no options, no spaces.
- "Can't reach the TV" offers **Find it again**, because routers give out new addresses.
- **Tailscale** has no address at first; its route button has no dot then, and opens its setup. The Mac's installer is opened only when Tailscale's signature on it is right. On the TV, Tailscale's own APK is installed over ADB (it isn't in Amazon's store any more; Fire OS 5 and 6 are refused before the download). Signing in on both is the user's part. While the page shows this, it looks every 3 s; once both are on and the TV answers over Tailscale, its address is saved by itself.
- While the TV asks, **Ask again** starts over: a declined question doesn't come back by itself, and ADB says "unauthorized" either way.
- Checked on Google's Android TV 14 emulator (a locked `user` build, with a new ADB key): the ADB download, the TV's real "Allow" question, connecting within 3 s of Allow, and Tailscale's APK installed and opened from the setup (12 s). Also the signature of Tailscale's real Mac installer, and a search on a real network. Not yet: signing in to Tailscale on both and the address that follows, and all of it on a Fire TV that never saw this app.
- That emulator only runs 64-bit programs. With `ftvr-x264-64` all three sizes came from x264 there, without a fallback. When x264 can't start at all, the session goes on with Android's encoder, and the picture comes about a second later (seen there with the 32-bit one).
- The helper's output is read line by line, and lines that aren't JSON answers are skipped (noted in the journal as `helper`): some graphics drivers print there too, which used to turn sharp stills off.

- On the TCL TV, 2026-12-23 (the Mac was already allowed there, so the TV didn't ask): found in 4.0 s, connected in 0.6 s, `full` picked, 29 apps listed, picture from x264, an app button set and its app opened, a click in Settings by script.

### The remotes (`test_setup.py`, `wake_key_tests`)

- Known sticks and Cubes go by model code. Anything else with an HDMI input is a TV: TCL's gets `full`, another maker's `pro`. An unknown stick gets `simple`. A remote the user has chosen always stays.
- Every remote has the arrows, OK, Back, Home and Menu, and no key twice. The small ones in the choice are drawings: their keys send nothing.
- The Appstore on Fire OS 14 opens inside the Home app: the app in front stays Home, also when it is opened with `am start`.
- An app button starts only what is installed. Installing or uninstalling an app updates the buttons at once (`set_installed`), without connecting again. Prime Video is `com.amazon.firebat` or `com.amazon.avod`, whichever the TV has.
- The 4K sticks of 2023 use 300 for Live TV and 307 for Recent apps, the third Cube 297 and 304 (from HA-Firemote; not tried on one).
- Read from the TCL TV: four HDMI entries, listed twice, and TCL in the fingerprint, so it gets `full`. The Android TV 14 emulator has none and gets `simple`; there an app button was set and opened its app.

### The demo (`test_demo.py`)

- `dev/demo` makes `docs/demo.html` from `PAGE` as it is, with `dev/demo.js` in place of the WebSocket: a drawn TV, made-up details, and the setup with nothing behind it. Run it after every change to the page; the test fails when it is old.
- Its Content-Security-Policy forbids every connection. `demo.html#setup` starts with the setup.

## 10. Known gotchas

- The server log leaves out the page's link when it isn't a terminal: the link carries the access token.
- Only one UiAutomation client is allowed: never start a second FtvrHelper or `uiautomator dump` while the reader runs. The server falls back to `uiautomator dump` only when the reader fails, and not when it says "no active window". The old dump file is removed first (`UI_DUMP_CMD`): it was once read as the current screen, days later.
- A detailed picture makes a 5 MB PNG; screenshots can take about 30 s over Tailscale.
- `adb connect` over Tailscale occasionally hangs once; later connections are instant.
- Pages reload themselves after a server restart: the hello message carries `SERVER_RUN`, and a page that sees a new value reloads. (Pages loaded before this was added need one ⌘R.)
- In the Mac app, a `title` attribute tooltip appears late or not at all; use visible affordances (click to toggle) instead.
- Class names in the page share one namespace: `.k` is a remote key, `.app` a remote app key (Netflix and so on), `.pv` the Prime Video label. New elements need distinct names: the drawer's tiles are `.appitem`, the property rows use `.pname`/`.pval`. A clash once turned the round app keys into rounded squares.
- TV details are read read-only in one adb call: the changing part (`INFO_LIVE_CMD`) about 1.3 s, everything about 5.5 s, longer while video streams over Tailscale.
- Never ask for, type or store the user's passwords; the user signs in on the TV themselves.
