# Notices

Couch Remote is free software under the GNU General Public License, version 3 ([LICENSE](LICENSE)). It comes without any warranty. These parts were made by others:

| File | What it is | License |
|---|---|---|
| `scrcpy-server-v5.1` | The server of [scrcpy](https://github.com/Genymobile/scrcpy) 5.1, unchanged. Copyright (C) 2018 Genymobile, 2018-2026 Romain Vimont. | Apache-2.0: [licenses/scrcpy-LICENSE.txt](licenses/scrcpy-LICENSE.txt) |
| `ftvr-x264`, `ftvr-x264-64` | `helper/encoder/ftvr-x264.c` built, for 32-bit and 64-bit ARM, with [x264](https://code.videolan.org/videolan/x264), commit `b35605ace3ddf7c1a5d67a2eb553f034aef41d55`. Copyright (C) 2003-2026 x264 project. | GPL-2.0 or later: [helper/encoder/COPYING](helper/encoder/COPYING) |
| in both | The C library [musl](https://musl.libc.org), linked in. | MIT: [licenses/musl-COPYRIGHT.txt](licenses/musl-COPYRIGHT.txt) |
| in `firetv_remote.py` | Which Fire TV has which remote, the keys on each, and some devices' own key codes (`MODEL_REMOTES`, `MODEL_KEYS`, `REMOTES`), taken from [HA-Firemote](https://github.com/PRProd/HA-Firemote), commit `5349867`, by PRProd and contributors. The drawings are our own. | GPL-3.0: [LICENSE](LICENSE) |

The complete source of both is `helper/encoder/ftvr-x264.c` and that x264 commit; `helper/encoder/build.sh` downloads x264 and builds them the same way.

The setup can download ADB from Google and Tailscale from Tailscale Inc. Neither is part of this repository, and each has its own terms.
