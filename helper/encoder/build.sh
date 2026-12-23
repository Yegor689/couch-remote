#!/bin/bash
# Builds the TV's video encoder, static: ftvr-x264 (32-bit ARM) and ftvr-x264-64 (64-bit ARM).
# The first time it downloads the zig compiler and x264's source into dev/.bin (or say where they are:
# ZIG=... X264=...).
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
export ZIG_GLOBAL_CACHE_DIR=$ROOT/dev/.bin/zigcache

build() {   # program, zig's target, x264's host, processor (configure would name it in a way zig doesn't know)
  B=$ROOT/dev/.bin/x264-build-${2%%-*}; mkdir -p "$B"; cd "$B"
  for t in cc:"cc -target $2 -Wno-date-time" ar:ar ranlib:ranlib; do
    printf '#!/bin/bash\nexec "%s" %s "$@"\n' "$ZIG" "${t#*:}" > "${t%%:*}"; chmod +x "${t%%:*}"
  done
  [ -f libx264.a ] || {
    CC=$B/cc AR=$B/ar RANLIB=$B/ranlib STRIP=true "$X264/configure" --host=$3 --enable-static \
      --disable-cli --disable-opencl --bit-depth=8 --extra-cflags=$4 --extra-ldflags="-static $4"
    make -j4
  }
  ./cc -O3 $4 -static -s -Wall -I"$X264" -I"$B" -o "$ROOT/$1" "$ROOT/helper/encoder/ftvr-x264.c" libx264.a -lm -lpthread
  ls -l "$ROOT/$1"
}
build ftvr-x264 arm-linux-musleabihf arm-linux-gnueabihf -mcpu=cortex_a73     # 32-bit Fire TVs, such as this one
build ftvr-x264-64 aarch64-linux-musl aarch64-linux-gnu -mcpu=cortex_a53      # 64-bit ones, from the smallest processor up
