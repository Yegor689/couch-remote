# Couch Remote

[![Tests](https://github.com/Yegor689/couch-remote/actions/workflows/tests.yml/badge.svg)](https://github.com/Yegor689/couch-remote/actions/workflows/tests.yml)

Control a Fire TV from your Mac, and see its screen while you do. Click on what you see, type with the Mac's keyboard, or use the remote drawn next to the picture. No app to install on the TV, and no account.

![The TV's picture in a window, with the remote next to it](docs/demo.png)

**Try it without a TV:** open [the demo](https://yegor689.github.io/couch-remote/demo.html). It is the app's real page with a drawn TV inside, and it connects to nothing.

## What it does

- **Live picture**, about 17 frames a second at 1080p, 35 at 720p and 45 at 540p (measured on a TCL Fire TV while scrolling)
- **Click what you see**, also on Fire TV's own screens, which don't take touches
- **Type and paste** from the Mac, even on the Home screen's search
- **Five remotes** to choose from, from a stick's to a TV's, with app buttons you can change
- **Sound** on the TV, on the Mac, or on both
- **Apps and inputs**: open, close and uninstall apps, switch HDMI inputs
- **System X-Ray**: what the picture, processor, memory and network are doing
- **Scripts** such as `home; open "Netflix"`, from the app or from Terminal, with a recorder
- **Away from home** through [Tailscale](https://tailscale.com), if you want it

## What you need

- A Mac with macOS 14 or newer, on the same network as the TV
- A Fire TV with Fire OS. **Fire TV sticks with Vega OS (such as the 4K Select) don't work**: they don't run Android.

### What has been tested

| On | What |
|---|---|
| **TCL Fire TV, Fire OS 14** | The TV it was made on. The version this one grew out of is in daily use there, with nearly the same code. The setup, the picture, the remotes, the app buttons and clicking in Fire TV's Settings were also checked with this version. |
| **Google's Android TV 14 emulator** | The setup from the start, with the TV's Allow question; the picture, the remotes and opening apps |
| **Other Fire TVs, sticks and Cubes** | Nobody has tried them yet. They should work. |
| **Other Android TVs** | Not what this is for. The picture, the keys and apps may work, but the parts made for Fire TV's own screens won't. |

If you try it on another Fire TV, please [open an issue](../../issues) and say how it went, also when it just works.

## Install

In Terminal:

```
git clone https://github.com/Yegor689/couch-remote.git
cd couch-remote
./install
```

If Apple's Command Line Tools are missing, macOS offers to install them; run `./install` again afterwards. The app is built on your Mac, needs no administrator password, and opens at the end.

The app then guides you through the rest:

![The guided setup](docs/setup.png)

1. **ADB**, Google's tool for talking to the TV. If your Mac doesn't have it, one click downloads it.
2. **ADB debugging** on the TV. The app shows where to turn it on.
3. **Finding the TV** on your network.
4. **Allowing this Mac**. The TV asks once.

To update, run `git pull` and `./install` again in the `couch-remote` folder. To remove everything, run `./uninstall` there.

## Using it

| On the Mac | On the TV |
|---|---|
| Click | Selects what you clicked |
| Right-click, or Esc | Back |
| Arrow keys, Enter | Move, OK |
| Two-finger scroll, or drag | Scrolls or swipes |
| Letters, ⌘V | Types or pastes |
| ⌃H, ⌃M | Home, Menu |

**The remote** that suits your Fire TV is picked for you. **Change remote**, at the bottom of it, switches to another. Right-click an app button to put another app there.

![The five remotes](docs/remotes.png)

**More**, above the remote, has all apps and inputs, the TV's details, and scripts.

**Away from home:** click the sliders icon above the picture, then **Tailscale**. That downloads Tailscale for the Mac, installs it on the TV, and connects the two. You sign in to Tailscale yourself.

## If something doesn't work

- **The TV isn't found:** check that ADB debugging is on, and that the Mac and the TV are on the same network. macOS may also ask to let Couch Remote use the local network; the switch is in System Settings, Privacy & Security, Local Network.
- **The TV doesn't ask, or you chose Cancel:** click **Ask again** in the setup.
- **"Can't reach the TV" after it worked before:** the router probably gave the TV a new address. Click **Find it again**.
- **The picture is black:** the app says why if it knows. Copy-protected video always is; see below.
- **Anything else:** run `dev/log 1h` in the `couch-remote` folder right after it happens, and put the result in an [issue](../../issues). It never contains what you typed, only how long it was, but it does name the apps you opened, so read it first.

## Good to know

- **Copy-protected video stays black** in the window, for example Prime Video, live TV and AirPlay. The remote's buttons still work.
- **Nothing is sent to anyone.** The app talks to your TV, and only goes online when you click to download ADB or Tailscale. A small server runs in the background from login; it only listens on your Mac, and only answers the app.
- **On the TV** it leaves a few small files (under 2 MB) in the folder for temporary files. `./uninstall` removes them if the TV is reachable.
- **ADB debugging** lets any computer you allow control the TV. Only choose Allow for your own, and turn it off if you stop using this.
- **The TV does some work** to send its picture. That stops when the window is hidden, and the connection ends 30 seconds after you close it.
- **Channel, input and Live TV buttons** are for TVs. On a stick some do nothing.

## Scripts from Terminal

```
"$HOME/Library/Application Support/Couch Remote/ftv" 'home; down 2; ok'
```

`ftv help` lists the commands. To type just `ftv`, link that file into a folder on your PATH.

## How it works

```mermaid
flowchart LR
    A[Mac app] <-->|local connection with a token| S[Server on the Mac]
    C[ftv in Terminal] --> S
    S <-->|ADB, home network or Tailscale| T[Fire TV]
    T --> V[Picture and sound]
    T --> H[Helper that reads the screen]
```

- **The server** is one Python file that uses only the standard library, so there is nothing to install with pip.
- **The picture** is encoded on the TV by a small x264 program, which was faster on the test TV than the TV's own encoder.
- **Clicking** works on screens that ignore touches: a helper on the TV reads what is on the screen, and the server moves the selection there with the arrow keys.

## Working on it

`./install --here` runs the server from this folder. `dev/check` runs all tests (no TV needed), and `dev/restart` loads your changes. How everything works, and what was measured, is in [specifications.md](specifications.md). [tv-map.md](tv-map.md) describes the TV's own menus.

## How it was made

The idea and the project are Yegor's. The code was developed with Claude Code as an AI coding assistant, and the commits name it as co-author. Parts by others are listed under License.

## License

[GPL-3.0](LICENSE). It includes [scrcpy](https://github.com/Genymobile/scrcpy)'s server and an encoder built with [x264](https://www.videolan.org/developers/x264.html), and what it knows about Amazon's remotes comes from [HA-Firemote](https://github.com/PRProd/HA-Firemote); see [NOTICE.md](NOTICE.md).

This is an independent project. It isn't made or endorsed by Amazon, TCL or Tailscale. Fire TV is a trademark of Amazon.
