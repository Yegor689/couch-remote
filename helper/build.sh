#!/bin/bash
# Builds ftvr-helper.jar from helper/*.java. helper/stubs only names the Android classes that
# FtvrVideo uses, so that plain javac compiles it. Needs dev/.bin/r8/r8-9.6.3.jar (see specifications.md).
set -e
cd "$(dirname "$0")/.."
B=$(mktemp -d); trap 'rm -rf "$B"' EXIT
mkdir "$B/stubs" "$B/classes"
javac --release 11 -d "$B/stubs" $(find helper/stubs -name '*.java')
javac --release 11 -cp "$B/stubs" -d "$B/classes" helper/*.java
java -cp dev/.bin/r8/r8-9.6.3.jar com.android.tools.r8.D8 --release --min-api 30 --lib "$B/stubs" \
  --output "$B/helper.jar" $(find "$B/classes" -name '*.class') 2>&1 | grep -iE '^error' && exit 1
cp "$B/helper.jar" ftvr-helper.jar
ls -l ftvr-helper.jar
