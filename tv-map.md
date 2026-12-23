# Fire TV UI map (basics)

How to get around the TV's own menus with scripts. Mapped 2026-12-20 on Fire OS 14, build AU105, with `look` and the D-pad. Home rows change daily; the menus below are stable. Coordinates are in 1920×1080.

## Getting around

- **Home top bar** (y≈67, left to right): `≡` menu, Search, Home, Movies, TV Shows, Live, Sports, News, plus a seasonal tab (for example "Season's Streaming"). `≡` and Search are icons with no text, so `look` doesn't list them.
- **Side menu (`≡`):** opens when you press `left` from Search. It is the way into Settings.
  - Items, top to bottom: profile, Inputs, Movies and TV, Games, Art & Photos, Appstore, My Stuff, Settings, Ambient, Smart Home.
  - When it opens, the highlight starts on Movies and TV, so Settings is `down 5`.
- **The `settings` key** opens the **Quick settings** panel, not full Settings. The panel lists Picture, Screen, Sound, Audio Output, Smart Home, Sleep Timer and Inputs Settings.
- **Full Settings straight away:** `adb shell am start -n com.amazon.tv.launcher/.ui.MainSettingsActivity`. Go `home` first; otherwise an overlay can stay on top of it.
- **Basic route:**
  ```
  home; wait 1.5; up 6; left 9; wait 1; down 5; ok
  ```
  - `up 6` reaches the top bar.
  - `left 9` passes Search, which opens the side menu.
  - `down 5` moves from Movies and TV to Settings.

## Settings grid

At the top is "Search Your Settings". Below it is a grid of 14 tiles; `click "TILE"` opens a tile.

| Row | Tiles |
|---|---|
| 1 | Network · Device & Software · Account & Profile Settings · Applications · Display & Sounds |
| 2 | Controllers & Bluetooth Devices · Preferences · Equipment Control · Live TV · Notifications |
| 3 | Alexa · Sleep Timer · Accessibility · Help |

### What each tile holds

Items marked † act as soon as you press OK, and items marked ‡ are switches. Never press OK on either in an exploring script.

- **Network:** saved and visible Wi-Fi networks, See All Networks, Join Other Network, Configure Network, Wi-Fi ‡, Basic Wi-Fi Troubleshooting Tips
- **Device & Software:** About, Developer options, Legal & Compliance, Sleep †, Restart †, Reset to Factory Defaults †
  - **About:** device name, storage, Amazon account, Your TV, Software Version, Fire TV Home Version, Device Uptime, Network, Model, Product Information, Serial Number, Current Date and Time, **System Update** (the last item: OK checks for updates)
  - **Developer options:** ADB debugging ‡ (ON), USB debugging ‡, Install unknown apps
  - **Legal & Compliance:** Legal Notices, Terms of Use, TCL Terms & Privacy, Privacy, Alexa FAQs, Fire TV FAQs
- **Account & Profile Settings:** Amazon Account † (deregisters), Profiles, Sync Amazon Content †, Prime Video (opens the Prime Video app), Parental Controls, Profile Sharing (info only)
  - **Profiles:** "Who's Watching" with Add Profile and Profile Settings
- **Applications:** Manage Installed Applications, Clear all Application Caches †, Amazon Silk, Appstore, Auto Offload ‡
  - **Manage Installed Applications:** Show / Sort filters, then the apps A–Z. Each app shows version, size, storage, cache and launch defaults.
  - **Amazon Silk:** Silk's own settings screen
  - **Appstore:** Automatic Updates ‡, External Market Links, In-App Purchases, Manage My Subscriptions, Simple Sign-in, Notifications ‡, Auto Download ‡
- **Display & Sounds:** a Quick-settings style panel with Picture Settings, Sound Settings, Screen Settings, AirPlay and HomeKit Settings, Power Controls, Audio Output Settings, Ambient Experience, HDMI-CEC Device Control, Inputs Settings, Advanced Settings
  - **Picture Settings and Screen Settings** first ask for a source: HDMI1–4, AirPlay, Apps & Video. Picking an HDMI input **switches the TV to that input**.
  - **Power Controls:** Power On behavior (currently Home)
- **Controllers & Bluetooth Devices:** Voice Remotes with Alexa, Game Controllers, Other Bluetooth Devices. Inside each is an "add" item that starts pairing.
- **Preferences:** Parental Controls, Privacy Settings, Notification Settings, Featured Content, Time Zone, Sync Date and Time, Language, Metric Units ‡
- **Equipment Control:** Add Equipment
- **Live TV:** Channel Scan (leads to a scan), Favorite Channels, Add & Manage Channels, Parental Controls, Sync Sources †, Info Banner ‡
  - **Add & Manage Channels:** My Lists, Broadcast Channels (Scan), Streaming Channels, Add Channels (provider apps)
- **Notifications:** the notification list (Tailscale's "VPN is connected", AirPlay, Alexa), then Options
- **Alexa:** Alexa App (info), Favor This Device ‡, Wakeword
- **Sleep Timer:** opens Quick settings with **Sleep Now** † already highlighted, then 5 to 90 minutes
- **Accessibility:** Closed Caption, Alexa Caption, VoiceView, Text Banner, Screen Magnifier ‡, High Contrast Text ‡, Audio Type, Feedback & Support
- **Help:** a separate app (`com.amazon.tv.csapp`) containing Device Health, Help Topics and Get More Help. **Back from Help goes to Home**, not back to Settings.

## Developer Tools Menu

Amazon's hidden developer menu, listed in the app list as "System Status Monitor" (`com.amazon.ssm`, version 5.01). It is a panel over whatever was in front. The remote opens it with More → Apps → **Dev tools** (`am start -n com.amazon.ssm/.ControlPanel`), and the bar and `look` call it "Developer tools". Back closes it. Studied with `highlight "ITEM"` + `if focused`, reading each item's description in the right-hand pane. Nothing was switched on.

| Item | Kind | The menu's own description |
|---|---|---|
| System X-Ray | switch, off | "displays system information on an overlay that is always visible at the top of the screen" |
| Advanced Options | switch, off | "enables multimedia information to be displayed when Android MediaCodec APIs are in use" (adds to the X-Ray overlay) |
| Launch Configuration Panel | screen | What the X-Ray overlay shows: Basic Options — Display, Memory, Network (all on); Position — Top (chosen), Bottom, Left, Right; Advanced Options — Multimedia, Audio Focus Stack (both on). |
| Record & Share | switch, off | "enables developers to get recorded metrics through command line"; the Menu button clears its database |
| Safezone | switch, off | "displays overscan area of the screen" (the edge a TV may crop) |
| Network Proxy † | screen | "enables Network Proxy on Fire TV. Supports both Ethernet and Wi-Fi." Choices None (chosen) / Auto / Manual, then Cancel / Save. A wrong proxy cuts the TV off the internet. |
| Launch Network Advisor | screen | "provides suggestions to help solve network connectivity problems". A separate app (`com.amazon.ssmsys`, "Network Advisor" in the bar): Wi-Fi and internet status, a Run Speed Test button, recommendations, Advanced. |

- `look` marks every item of the Configuration Panel with `>`: the whole panel takes the highlight there, so `if focused` can't tell its rows apart.
- In the menu itself `highlight` and `if focused` work on every row.

## Quirks that matter to scripts

- `click "TEXT"` opens items in Settings lists too (fixed 2026-12-20: it now moves the highlight and presses OK). Before that it only moved the highlight there.
- The name in "on screen (…)" is read fresh for every `look`. Settings shows as Settings, even though it lives in the launcher's package.
- `ftv … | head` stops quietly (exit code 141) when `head` closes early, and the script stops with it.
