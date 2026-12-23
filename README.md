# Couch Remote

A Mac remote with live picture for Fire TV. You see the TV in a window, click on it, type with the Mac's keyboard, and use a remote drawn next to it. Nothing has to be installed on the TV.

- **Live picture**, about 17 frames a second at 1080p, 35 at 720p and 45 at 540p (measured on a TCL Fire TV while scrolling)
- **Click what you see**, also on Fire TV's own screens, which don't take touches
- **Type and paste** from the Mac, even on the Home screen's search
- **Five remotes** to choose from, from a stick's to a TV's, with app buttons you can change
- **Sound** on the TV, on the Mac, or on both
- **Apps and inputs**: open, close and uninstall apps, switch HDMI inputs
- **System X-Ray**: what the picture, processor, memory and network are doing
- **Scripts** such as `home; open "Netflix"`, from the app or from Terminal, with a recorder
- **Away from home** through [Tailscale](https://tailscale.com), if you want it

![Couch Remote with the demo's drawn TV](docs/demo.png)

**Try it without a TV:** download [docs/demo.html](docs/demo.html) and open it in a browser. It is the app's real page with a drawn TV inside, and it connects to nothing. **Try the setup** in it shows how connecting a TV goes.

## What you need

- A Mac with macOS 14 or newer
- A Fire TV with Fire OS. **Fire TV sticks with Vega OS (such as the 4K Select) don't work**: they don't run Android.

It was made for and tested with one TV, a TCL Fire TV with Fire OS 14. The setup and the picture were also tested on Google's Android TV 14 emulator. Other Fire TVs should work, but nobody has tried them yet. If you do, please open an issue and say how it went.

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

The remote that suits your Fire TV is picked for you. **Change remote**, at the bottom of the remote, switches to another, and a right-click on an app button puts another app there:

![The five remotes](docs/remotes.png)

To use it away from home, click **Tailscale** in the settings. That downloads Tailscale for the Mac, installs it on the TV, and connects the two. You sign in to Tailscale yourself.

To update, run `git pull` and `./install` again. To remove everything, run `./uninstall`.

## Good to know

- **Copy-protected video stays black** in the window, for example Prime Video, live TV and AirPlay. The remote's buttons still work.
- **ADB debugging** lets any computer you allow control the TV. Only choose Allow for your own, and turn it off if you stop using this.
- **The TV does some work** to send its picture. That stops when the window is hidden, and the connection ends 30 seconds after you close it.
- **Channel, input and Live TV buttons** are for TVs. On a stick some do nothing.
- A small server runs in the background from login. It only listens on your Mac, and only answers the app.

## Scripts from Terminal

```
"$HOME/Library/Application Support/Couch Remote/ftv" 'home; down 2; ok'
```

`ftv help` lists the commands. To type just `ftv`, link that file into a folder on your PATH.

## Working on it

`./install --here` runs the server from this folder. `dev/check` runs all tests (no TV needed), and `dev/restart` loads your changes. How everything works, and what was measured, is in [specifications.md](specifications.md). [tv-map.md](tv-map.md) describes the TV's own menus.

## License

[GPL-3.0](LICENSE). It includes [scrcpy](https://github.com/Genymobile/scrcpy)'s server and an encoder built with [x264](https://www.videolan.org/developers/x264.html), and what it knows about Amazon's remotes comes from [HA-Firemote](https://github.com/PRProd/HA-Firemote); see [NOTICE.md](NOTICE.md).

This is an independent project. It isn't made or endorsed by Amazon, TCL or Tailscale. Fire TV is a trademark of Amazon.
