#!/bin/sh
set -eu

ROOT=$(CDPATH= cd -- "$(dirname "$0")/.." && pwd)
VERSION=18.7
PG_DIR=${POSTGRESQL_DIR:-$ROOT/../postgresql-$VERSION}
ARCHIVE=$ROOT/../postgresql-$VERSION.tar.gz
SHA256=19c2dc7d8520e10532d082b43c36c4d2dcc6cd9e40506c6f598e7338f84bbde7
WRAPPER=$ROOT/targets/nginx_pycc_cc.py
BUILD=${POSTGRESQL_BUILD_DIR:-$ROOT/build/postgresql}
INSTALL_ROOT=${POSTGRESQL_INSTALL_ROOT:-$BUILD/stage}
PREFIX=$INSTALL_ROOT/usr/local/pgsql
JOBS=${JOBS:-8}
ZLIB_DIR=${ZLIB_DIR:-$ROOT/../zlib}
ZLIB_BUILD=${ZLIB_BUILD_DIR:-$ROOT/build/zlib}
DEPS=$BUILD/deps
READLINE_PREFIX=${READLINE_PREFIX:-/opt/homebrew/opt/readline}
ICU_PREFIX=${ICU_PREFIX:-/opt/homebrew/opt/icu4c}

if [ ! -f "$PG_DIR/src/backend/postgres.c" ]; then
    if [ ! -f "$ARCHIVE" ]; then
        curl -fsSL "https://ftp.postgresql.org/pub/source/v$VERSION/postgresql-$VERSION.tar.gz" -o "$ARCHIVE"
    fi
    echo "$SHA256  $ARCHIVE" | shasum -a 256 -c -
    tar -xzf "$ARCHIVE" -C "$(dirname "$PG_DIR")"
fi
if [ ! -f "$ZLIB_DIR/zlib.h" ]; then
    echo "zlib source not found at $ZLIB_DIR; set ZLIB_DIR to an official zlib checkout" >&2
    exit 1
fi
for header in "$READLINE_PREFIX/include/readline/readline.h" "$ICU_PREFIX/include/unicode/ucol.h"; do
    if [ ! -f "$header" ]; then
        echo "required dependency header not found: $header" >&2
        echo "Set READLINE_PREFIX and ICU_PREFIX to arm64 Homebrew installations." >&2
        exit 1
    fi
done

# Build the external zlib objects with pycc and make a static archive for
# configure's link probes.  No system C compiler is used.
mkdir -p "$ZLIB_BUILD"
zlib_objects=""
for name in adler32 crc32 deflate infback inffast inflate inftrees trees zutil compress uncompr gzclose gzlib gzread gzwrite; do
    python3 -m pycc "$ZLIB_DIR/$name.c" -c -I"$ZLIB_DIR" -o "$ZLIB_BUILD/$name.o"
    zlib_objects="$zlib_objects $ZLIB_BUILD/$name.o"
done
# Word splitting is intentional: these are paths to pycc-generated objects.
# shellcheck disable=SC2086
rm -rf "$BUILD"
mkdir -p "$BUILD"
# DEPS was created above, but BUILD was just removed; recreate it.
mkdir -p "$DEPS"
ar rcs "$DEPS/libz.a" $zlib_objects
cd "$BUILD"
CC=$WRAPPER CPP="$WRAPPER -E" CXX=false CFLAGS=-O \
CPPFLAGS="-D__INTEL_COMPILER=1 -I$ZLIB_DIR -I$READLINE_PREFIX/include -I$ICU_PREFIX/include" \
LDFLAGS="-L$READLINE_PREFIX/lib -L$ICU_PREFIX/lib -L$DEPS" \
ICU_CFLAGS="-I$ICU_PREFIX/include" \
ICU_LIBS="-L$ICU_PREFIX/lib -licui18n -licuuc -licudata" \
ac_cv_c_decl_report=error pgac_cv__static_assert=yes \
    "$PG_DIR/configure" --with-icu --with-readline --with-zlib
make -C "$BUILD" -j"$JOBS"
make -C "$BUILD" install DESTDIR="$INSTALL_ROOT"

# The SDK's arm64e-only zlib/readline stubs are not suitable for this arm64
# executable.  Provide a pycc-built zlib dylib and use Homebrew's arm64
# readline library in the staged test installation.
SDK=${MACOSX_SDK:-$(xcrun --show-sdk-path)}
if [ -f "$SDK/usr/lib/libSystem.tbd" ]; then
    SYSTEM=$SDK/usr/lib/libSystem.tbd
else
    SYSTEM=$SDK/usr/lib/libSystem.B.tbd
fi
# shellcheck disable=SC2086
ld -arch arm64 -dylib -platform_version macos 11.0 11.0 \
    -o "$PREFIX/lib/libz.1.dylib" $zlib_objects "$SYSTEM"
install_name_tool -id @rpath/libz.1.dylib "$PREFIX/lib/libz.1.dylib"
cp "$BUILD/src/test/regress/regress.dylib" "$PREFIX/lib/regress.dylib"

for file in "$PREFIX"/bin/*; do
    [ -f "$file" ] || continue
    if otool -L "$file" 2>/dev/null | grep -q '/usr/local/pgsql/lib/libpq.5.dylib'; then
        install_name_tool -change /usr/local/pgsql/lib/libpq.5.dylib @loader_path/../lib/libpq.5.dylib "$file"
    fi
    if otool -L "$file" 2>/dev/null | grep -q '/usr/lib/libz.1.dylib'; then
        install_name_tool -change /usr/lib/libz.1.dylib @loader_path/../lib/libz.1.dylib "$file"
    fi
    if otool -L "$file" 2>/dev/null | grep -q '/usr/lib/libedit.3.dylib'; then
        install_name_tool -change /usr/lib/libedit.3.dylib "$READLINE_PREFIX/lib/libreadline.dylib" "$file"
    fi
done
for file in "$PREFIX"/lib/*.dylib; do
    [ -f "$file" ] || continue
    if otool -L "$file" 2>/dev/null | grep -q '/usr/local/pgsql/lib/libpq.5.dylib'; then
        install_name_tool -change /usr/local/pgsql/lib/libpq.5.dylib @loader_path/libpq.5.dylib "$file"
    fi
    if otool -L "$file" 2>/dev/null | grep -q '/usr/lib/libz.1.dylib'; then
        install_name_tool -change /usr/lib/libz.1.dylib @loader_path/libz.1.dylib "$file"
    fi
    if otool -L "$file" 2>/dev/null | grep -q '/usr/lib/libedit.3.dylib'; then
        install_name_tool -change /usr/lib/libedit.3.dylib "$READLINE_PREFIX/lib/libreadline.dylib" "$file"
    fi
done
for file in "$BUILD/src/test/regress/pg_regress" "$PREFIX/lib/pgxs/src/test/regress/pg_regress"; do
    [ -f "$file" ] || continue
    if otool -L "$file" 2>/dev/null | grep -q '/usr/local/pgsql/lib/libpq.5.dylib'; then
        install_name_tool -change /usr/local/pgsql/lib/libpq.5.dylib "$PREFIX/lib/libpq.5.dylib" "$file"
    fi
    if otool -L "$file" 2>/dev/null | grep -q '/usr/lib/libz.1.dylib'; then
        install_name_tool -change /usr/lib/libz.1.dylib "$PREFIX/lib/libz.1.dylib" "$file"
    fi
    if otool -L "$file" 2>/dev/null | grep -q '/usr/lib/libedit.3.dylib'; then
        install_name_tool -change /usr/lib/libedit.3.dylib "$READLINE_PREFIX/lib/libreadline.dylib" "$file"
    fi
done

ICU_LIBDIR=$(CDPATH= cd -- "$ICU_PREFIX/lib" && pwd -P)
export DYLD_LIBRARY_PATH="$PREFIX/lib:$READLINE_PREFIX/lib:$ICU_LIBDIR${DYLD_LIBRARY_PATH:+:$DYLD_LIBRARY_PATH}"
"$PREFIX/bin/postgres" --version
"$PREFIX/bin/psql" --version
"$PREFIX/bin/initdb" --version

PORT=$(python3 -c 'import socket; s=socket.socket(); s.bind(("127.0.0.1", 0)); print(s.getsockname()[1]); s.close()')
rm -rf "$BUILD/regression" "$BUILD/regress-instance"
mkdir -p "$BUILD/regression"
cleanup() {
    if [ -f "$BUILD/regress-instance/data/postmaster.pid" ]; then
        "$PREFIX/bin/pg_ctl" -D "$BUILD/regress-instance/data" -m immediate stop >/dev/null 2>&1 || true
    fi
}
trap cleanup EXIT
"$BUILD/src/test/regress/pg_regress" \
    --temp-instance="$BUILD/regress-instance" \
    --bindir="$PREFIX/bin" --dlpath="$PREFIX/lib" \
    --inputdir="$PG_DIR/src/test/regress" \
    --expecteddir="$PG_DIR/src/test/regress" \
    --outputdir="$BUILD/regression" --port="$PORT" --no-locale \
    --schedule="$PG_DIR/src/test/regress/parallel_schedule"
printf 'Built and tested full PostgreSQL %s with ICU, readline, and zlib\n' "$VERSION"
