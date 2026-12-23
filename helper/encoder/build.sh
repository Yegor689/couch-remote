#!/bin/bash
# Builds ftvr-x264, the TV's video encoder (32-bit ARM, static). The first time it downloads the zig
# compiler and x264's source into dev/.bin (or say where they are: ZIG=... X264=...).
set -e
cd "$(dirname "$0")/../.."
ROOT=$PWD
ZIG=${ZIG:-$ROOT/dev/.bin/zig/zig} X264=${X264:-$ROOT/dev/.bin/x264}
get() {   # address, sha256 or "", folder
  mkdir -p "$3"
  curl -fL -o "$3.download" "$1"
  [ -z "$2" ] || echo "$2  $3.download" | shasum -a 256 -c -
  tar xf "$3.download" -C "$3" --strip-components 1
  rm "$3.download"
}
[ -x "$ZIG" ] || get https://ziglang.org/download/0.17.1/zig-aarch64-macos-0.17.1.tar.xz \
  75f1bc7a1e9852f17ec9a0c1895f767c4ec56d46bc8a834920eece1d0359dd8d "$ROOT/dev/.bin/zig"
[ -f "$X264/x264.h" ] || get https://code.videolan.org/videolan/x264/-/archive/b35605ace3ddf7c1a5d67a2eb553f034aef41d55/x264.tar.gz "" "$ROOT/dev/.bin/x264"
B=$ROOT/dev/.bin/x264-build; mkdir -p "$B"; cd "$B"
export ZIG_GLOBAL_CACHE_DIR=$ROOT/dev/.bin/zigcache
CPU=-mcpu=cortex_a73   # (this TV's; x264's configure would name it in a way zig doesn't know)
for t in cc:"cc -target arm-linux-musleabihf -Wno-date-time" ar:ar ranlib:ranlib; do
  printf '#!/bin/bash\nexec "%s" %s "$@"\n' "$ZIG" "${t#*:}" > "${t%%:*}"; chmod +x "${t%%:*}"
done
[ -f libx264.a ] || {
  CC=$B/cc AR=$B/ar RANLIB=$B/ranlib STRIP=true "$X264/configure" --host=arm-linux-gnueabihf --enable-static \
    --disable-cli --disable-opencl --bit-depth=8 --extra-cflags=$CPU --extra-ldflags="-static $CPU"
  make -j6
}
./cc -O3 $CPU -static -s -Wall -I"$X264" -I"$B" -o "$ROOT/ftvr-x264" "$ROOT/helper/encoder/ftvr-x264.c" libx264.a -lm -lpthread
ls -l "$ROOT/ftvr-x264"
