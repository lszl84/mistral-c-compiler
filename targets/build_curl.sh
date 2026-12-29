#!/bin/sh
set -eu

ROOT=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
CURL_DIR=${CURL_DIR:-$ROOT/../curl}
BUILD=${CURL_BUILD_DIR:-$ROOT/build/curl}
CONFIG=${CURL_CONFIG:-$ROOT/targets/curl_config_mac_arm64.h}

if [ ! -f "$CURL_DIR/include/curl/curl.h" ]; then
    echo "curl not found at $CURL_DIR; downloading it..." >&2
    mkdir -p "$(dirname -- "$CURL_DIR")"
    git clone --depth 1 https://github.com/curl/curl.git "$CURL_DIR"
fi

# This is a reduced pycc target, not a generated production curl configuration.
cp "$CONFIG" "$CURL_DIR/lib/curl_config.h"
rm -rf "$BUILD/lib" "$BUILD/src"
rm -f "$BUILD/curl" "$BUILD/curl_smoke" "$BUILD/curl_smoke.o"
mkdir -p "$BUILD"
cd "$ROOT"

find "$CURL_DIR/lib" -type f -name '*.c' | sort | while IFS= read -r source; do
    relative=${source#"$CURL_DIR/"}
    output="$BUILD/$relative.o"
    mkdir -p "$(dirname -- "$output")"
    python3 -m pycc "$source" -c \
        -DHAVE_CONFIG_H -DBUILDING_LIBCURL -DCURL_STATICLIB \
        -I"$CURL_DIR/lib" -I"$CURL_DIR/include" -o "$output"
done

find "$CURL_DIR/src" -type f -name '*.c' | sort | while IFS= read -r source; do
    relative=${source#"$CURL_DIR/"}
    output="$BUILD/$relative.o"
    mkdir -p "$(dirname -- "$output")"
    python3 -m pycc "$source" -c \
        -DHAVE_CONFIG_H -DCURL_STATICLIB \
        -I"$CURL_DIR/lib" -I"$CURL_DIR/include" -I"$CURL_DIR/src" -o "$output"
done

python3 -m pycc "$ROOT/targets/curl_smoke.c" -DCURL_STATICLIB \
    -I"$CURL_DIR/include" -c -o "$BUILD/curl_smoke.o"

SDK=${MACOSX_SDK:-$(xcrun --show-sdk-path)}
if [ -f "$SDK/usr/lib/libSystem.tbd" ]; then
    SYSTEM="$SDK/usr/lib/libSystem.tbd"
elif [ -f "$SDK/usr/lib/libSystem.B.tbd" ]; then
    SYSTEM="$SDK/usr/lib/libSystem.B.tbd"
else
    echo "libSystem stub not found in $SDK" >&2
    exit 1
fi

lib_objects=$(find "$BUILD/lib" -type f -name '*.o' | sort)
cli_objects=$(find "$BUILD/lib" "$BUILD/src" -type f -name '*.o' ! -name 'curlinfo.c.o' | sort)
# Word splitting is intentional: these are pycc-generated object paths.
# shellcheck disable=SC2086
ld -arch arm64 -platform_version macos 11.0 11.0 \
    -o "$BUILD/curl" $cli_objects "$SYSTEM"
# shellcheck disable=SC2086
ld -arch arm64 -platform_version macos 11.0 11.0 \
    -o "$BUILD/curl_smoke" "$BUILD/curl_smoke.o" $lib_objects "$SYSTEM"

"$BUILD/curl" --version >/dev/null
"$BUILD/curl_smoke"

WEB_DIR=$(mktemp -d)
SERVER_PID=
cleanup() {
    if [ -n "${SERVER_PID:-}" ]; then
        kill "$SERVER_PID" 2>/dev/null || true
    fi
    rm -rf "$WEB_DIR"
}
trap cleanup EXIT
printf 'pycc curl works\n' >"$WEB_DIR/test.txt"
PORT=$(python3 -c 'import socket; s=socket.socket(); s.bind(("127.0.0.1", 0)); print(s.getsockname()[1]); s.close()')
python3 -m http.server "$PORT" --bind 127.0.0.1 --directory "$WEB_DIR" >"$WEB_DIR/server.log" 2>&1 &
SERVER_PID=$!
sleep 1
response=$("$BUILD/curl" --silent --show-error "http://127.0.0.1:$PORT/test.txt")
if [ "$response" != "pycc curl works" ]; then
    echo "curl HTTP round trip failed: $response" >&2
    exit 1
fi
kill "$SERVER_PID" 2>/dev/null || true
wait "$SERVER_PID" 2>/dev/null || true
SERVER_PID=
printf 'curl HTTP round trip passed\n'
printf 'Built and tested %s and %s\n' "$BUILD/curl" "$BUILD/curl_smoke"
