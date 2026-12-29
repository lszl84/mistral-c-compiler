#!/bin/sh
set -eu

ROOT=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
ZLIB_DIR=${ZLIB_DIR:-$ROOT/../zlib}
BUILD=${ZLIB_BUILD_DIR:-$ROOT/build/zlib}

# zlib is an external dependency and is not tracked by this repository.
if [ ! -f "$ZLIB_DIR/zlib.h" ]; then
    echo "zlib not found at $ZLIB_DIR; downloading it..." >&2
    mkdir -p "$(dirname -- "$ZLIB_DIR")"
    git clone --depth 1 https://github.com/madler/zlib.git "$ZLIB_DIR"
fi

mkdir -p "$BUILD"
cd "$ROOT"

sources="adler32 crc32 deflate infback inffast inflate inftrees trees zutil compress uncompr gzclose gzlib gzread gzwrite"
for name in $sources; do
    python3 -m pycc "$ZLIB_DIR/$name.c" -c -I"$ZLIB_DIR" -o "$BUILD/$name.o"
done
for name in example minigzip; do
    python3 -m pycc "$ZLIB_DIR/test/$name.c" -c -I"$ZLIB_DIR" -I"$ZLIB_DIR/test" -o "$BUILD/$name.o"
done

SDK=${MACOSX_SDK:-$(xcrun --show-sdk-path)}
if [ -f "$SDK/usr/lib/libSystem.tbd" ]; then
    SYSTEM="$SDK/usr/lib/libSystem.tbd"
elif [ -f "$SDK/usr/lib/libSystem.B.tbd" ]; then
    SYSTEM="$SDK/usr/lib/libSystem.B.tbd"
else
    echo "libSystem stub not found in $SDK" >&2
    exit 1
fi

objects=""
for name in $sources; do
    objects="$objects $BUILD/$name.o"
done
# Word splitting is intentional: these are paths to pycc-generated objects.
# shellcheck disable=SC2086
ld -arch arm64 -platform_version macos 11.0 11.0 \
    -o "$BUILD/example" $objects "$BUILD/example.o" "$SYSTEM"
# shellcheck disable=SC2086
ld -arch arm64 -platform_version macos 11.0 11.0 \
    -o "$BUILD/minigzip" $objects "$BUILD/minigzip.o" "$SYSTEM"

(
    cd "$BUILD"
    ./example
    printf 'hello hello hello\n' > input.txt
    ./minigzip -c input.txt > compressed.gz
    ./minigzip -d -c compressed.gz > decompressed.txt
    cmp input.txt decompressed.txt
)

printf 'Built and tested %s and %s\n' "$BUILD/example" "$BUILD/minigzip"
