#!/bin/sh
set -eu

ROOT=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
CJSON_DIR=${CJSON_DIR:-$ROOT/../cJSON}
BUILD=${CJSON_BUILD_DIR:-$ROOT/build/cjson}

# cJSON is an external dependency and is not tracked by this repository.
if [ ! -f "$CJSON_DIR/cJSON.c" ]; then
    echo "cJSON not found at $CJSON_DIR; downloading it..." >&2
    mkdir -p "$(dirname -- "$CJSON_DIR")"
    git clone --depth 1 https://github.com/DaveGamble/cJSON.git "$CJSON_DIR"
fi

mkdir -p "$BUILD"
cd "$ROOT"
python3 -m pycc "$CJSON_DIR/cJSON.c" -c -o "$BUILD/cJSON.o"
python3 -m pycc "$CJSON_DIR/cJSON_Utils.c" -c -o "$BUILD/cJSON_Utils.o"
python3 -m pycc "$CJSON_DIR/test.c" -c -o "$BUILD/test.o"

SDK=${MACOSX_SDK:-$(xcrun --show-sdk-path)}
if [ -f "$SDK/usr/lib/libSystem.tbd" ]; then
    SYSTEM="$SDK/usr/lib/libSystem.tbd"
elif [ -f "$SDK/usr/lib/libSystem.B.tbd" ]; then
    SYSTEM="$SDK/usr/lib/libSystem.B.tbd"
else
    echo "libSystem stub not found in $SDK" >&2
    exit 1
fi

ld -arch arm64 -platform_version macos 11.0 11.0 \
    -o "$BUILD/cjson_test" \
    "$BUILD/cJSON.o" "$BUILD/cJSON_Utils.o" "$BUILD/test.o" \
    "$SYSTEM"

printf 'Built %s\n' "$BUILD/cjson_test"
