#!/bin/sh
set -eu

ROOT=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
LIBPNG_DIR=${LIBPNG_DIR:-$ROOT/../libpng}
ZLIB_DIR=${ZLIB_DIR:-$ROOT/../zlib}
ZLIB_BUILD_DIR=${ZLIB_BUILD_DIR:-$ROOT/build/zlib}
BUILD=${LIBPNG_BUILD_DIR:-$ROOT/build/libpng}
export ZLIB_DIR ZLIB_BUILD_DIR

if [ ! -f "$LIBPNG_DIR/png.h" ]; then
    echo "libpng not found at $LIBPNG_DIR; downloading it..." >&2
    mkdir -p "$(dirname -- "$LIBPNG_DIR")"
    git clone --depth 1 https://github.com/pnggroup/libpng.git "$LIBPNG_DIR"
fi
if [ ! -f "$LIBPNG_DIR/pnglibconf.h" ]; then
    if [ ! -f "$LIBPNG_DIR/pnglibconf.h.prebuilt" ]; then
        echo "pnglibconf.h and pnglibconf.h.prebuilt are missing from $LIBPNG_DIR" >&2
        exit 1
    fi
    cp "$LIBPNG_DIR/pnglibconf.h.prebuilt" "$LIBPNG_DIR/pnglibconf.h"
fi

# Build zlib with the same compiler first; libpng links these objects directly.
"$ROOT/targets/build_zlib.sh"

mkdir -p "$BUILD"
cd "$ROOT"
sources="png pngerror pngget pngmem pngpread pngread pngrio pngrtran pngrutil pngset pngtrans pngwio pngwrite pngwtran pngwutil"
for name in $sources; do
    python3 -m pycc "$LIBPNG_DIR/$name.c" -c -I"$LIBPNG_DIR" -I"$ZLIB_DIR" -o "$BUILD/$name.o"
done
python3 -m pycc "$LIBPNG_DIR/pngtest.c" -c -I"$LIBPNG_DIR" -I"$ZLIB_DIR" -o "$BUILD/pngtest.o"

SDK=${MACOSX_SDK:-$(xcrun --show-sdk-path)}
if [ -f "$SDK/usr/lib/libSystem.tbd" ]; then
    SYSTEM="$SDK/usr/lib/libSystem.tbd"
elif [ -f "$SDK/usr/lib/libSystem.B.tbd" ]; then
    SYSTEM="$SDK/usr/lib/libSystem.B.tbd"
else
    echo "libSystem stub not found in $SDK" >&2
    exit 1
fi

png_objects=""
zlib_objects=""
for name in $sources; do
    png_objects="$png_objects $BUILD/$name.o"
done
for name in adler32 crc32 deflate infback inffast inflate inftrees trees zutil compress uncompr gzclose gzlib gzread gzwrite; do
    zlib_objects="$zlib_objects $ZLIB_BUILD_DIR/$name.o"
done
# Word splitting is intentional: these are pycc-generated object paths.
# shellcheck disable=SC2086
ld -arch arm64 -platform_version macos 11.0 11.0 \
    -o "$BUILD/pngtest" $png_objects $zlib_objects "$BUILD/pngtest.o" "$SYSTEM"

(
    cd "$BUILD"
    ./pngtest "$LIBPNG_DIR/pngtest.png"
)

printf 'Built and tested %s\n' "$BUILD/pngtest"
