#!/bin/sh
set -eu

ROOT=$(CDPATH= cd -- "$(dirname "$0")/.." && pwd)
SQLITE_DIR=${SQLITE_DIR:-$ROOT/../sqlite/sqlite-amalgamation-3550000}
BUILD=${SQLITE_BUILD_DIR:-$ROOT/build/sqlite}

if [ ! -f "$SQLITE_DIR/sqlite3.c" ]; then
    echo "SQLite 3.55.0 amalgamation not found at $SQLITE_DIR" >&2
    echo "Set SQLITE_DIR to an official sqlite-amalgamation-3550000 directory." >&2
    exit 1
fi

mkdir -p "$BUILD"
cd "$ROOT"

# Start with the core library, standard malloc, POSIX locking, and no pthread
# dependency.  JSON remains enabled; these options do not remove SQL features.
python3 -m pycc "$SQLITE_DIR/sqlite3.c" -c \
    -I"$SQLITE_DIR" \
    -DSQLITE_WITHOUT_ZONEMALLOC \
    -DSQLITE_THREADSAFE=0 \
    -DSQLITE_ENABLE_LOCKING_STYLE=0 \
    -o "$BUILD/sqlite3.o"

python3 -m pycc "$ROOT/targets/sqlite_smoke.c" -c \
    -I"$SQLITE_DIR" -o "$BUILD/sqlite_smoke.o"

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
    -o "$BUILD/sqlite_smoke" \
    "$BUILD/sqlite_smoke.o" "$BUILD/sqlite3.o" "$SYSTEM"

"$BUILD/sqlite_smoke"
printf 'Built and tested %s\n' "$BUILD/sqlite_smoke"
