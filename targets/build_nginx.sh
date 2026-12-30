#!/bin/sh
set -eu

ROOT=$(CDPATH= cd -- "$(dirname "$0")/.." && pwd)
VERSION=1.30.9
NGINX_DIR=${NGINX_DIR:-$ROOT/../nginx-$VERSION}
BUILD=${NGINX_BUILD_DIR:-$ROOT/build/nginx}
ARCHIVE=$ROOT/../nginx-$VERSION.tar.gz
SHA256=ac9d2bdee6da1f98e12eedf25775048dab2ca2253a4979f54f0402eaaf414039
WRAPPER=$ROOT/targets/nginx_pycc_cc.py

if [ ! -f "$NGINX_DIR/src/core/nginx.c" ]; then
    if [ ! -f "$ARCHIVE" ]; then
        curl -fsSL "https://nginx.org/download/nginx-$VERSION.tar.gz" -o "$ARCHIVE"
    fi
    echo "$SHA256  $ARCHIVE" | shasum -a 256 -c -
    tar -xzf "$ARCHIVE" -C "$(dirname "$NGINX_DIR")"
fi

rm -rf "$BUILD"
mkdir -p "$BUILD"
cd "$NGINX_DIR"

# Generate nginx's Darwin configuration using pycc for every compiler probe.
# PCRE, rewrite, gzip, TLS, and other optional dependencies are disabled.
CFLAGS=-O ./configure \
    --builddir="$BUILD" \
    --with-cc="$WRAPPER" \
    --with-cpp="$WRAPPER -E" \
    --without-pcre \
    --without-http_rewrite_module \
    --without-http_gzip_module

make -f "$BUILD/Makefile" -j1
"$BUILD/nginx" -V

SMOKE=$BUILD/smoke
rm -rf "$SMOKE"
mkdir -p "$SMOKE"/{conf,logs,html,client_body_temp,proxy_temp,fastcgi_temp,uwsgi_temp,scgi_temp}
printf 'pycc nginx works\n' > "$SMOKE/html/index.html"
PORT=$(python3 -c 'import socket; s=socket.socket(); s.bind(("127.0.0.1", 0)); print(s.getsockname()[1]); s.close()')
cat > "$SMOKE/conf/nginx.conf" <<EOF
worker_processes 1;
daemon off;
master_process off;
pid $SMOKE/logs/nginx.pid;
error_log stderr notice;
events { worker_connections 128; }
http {
    default_type text/plain;
    access_log off;
    server {
        listen 127.0.0.1:$PORT;
        server_name localhost;
        location / { root $SMOKE/html; }
    }
}
EOF

"$BUILD/nginx" -p "$SMOKE/" -c "$SMOKE/conf/nginx.conf" -t
"$BUILD/nginx" -p "$SMOKE/" -c "$SMOKE/conf/nginx.conf" > "$SMOKE/server.log" 2>&1 &
SERVER_PID=$!
cleanup() {
    if [ -n "${SERVER_PID:-}" ]; then
        kill "$SERVER_PID" 2>/dev/null || true
        wait "$SERVER_PID" 2>/dev/null || true
    fi
}
trap cleanup EXIT

python3 - "$PORT" <<'PY'
import socket
import sys
import time

port = int(sys.argv[1])
last = None
for _ in range(50):
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=1) as connection:
            connection.sendall(b"GET /index.html HTTP/1.0\r\nHost: localhost\r\n\r\n")
            response = b""
            while True:
                chunk = connection.recv(4096)
                if not chunk:
                    break
                response += chunk
        if not response.endswith(b"pycc nginx works\n"):
            raise RuntimeError("unexpected HTTP response")
        print("nginx loopback HTTP round trip passed")
        break
    except (OSError, RuntimeError) as error:
        last = error
        time.sleep(0.1)
else:
    raise SystemExit(f"nginx HTTP request failed: {last}")
PY

cleanup
trap - EXIT
printf 'Built and tested %s\n' "$BUILD/nginx"
