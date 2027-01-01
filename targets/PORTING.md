# Compiler-only project porting log

## Constraint

No GCC, Clang, `cc`, or other C compiler is used for native builds. Compilation
is performed by `python3 -m pycc`; final linking is performed by the standard
`ld` linker. `make` may be used for build orchestration.

## Native backend

pycc now contains a pycc-owned macOS arm64 Mach-O object writer and native code
generator. It emits objects directly; it does not invoke a C compiler or
assembler.

The backend supports the constructs needed by cJSON, including:

- scalar integer/pointer and double functions, locals, and static storage;
- global data, string data, aggregate layout and initialization;
- arithmetic, division/remainder, shifts, comparisons, and compound assignment;
- pointers, arrays, structs/unions, member access, and aggregate copies;
- branches, loops, `switch`, `goto`, and function-scoped labels;
- direct, indirect, and external calls, function pointers, GOT addresses, and
  Darwin arm64 variadic stack arguments;
- chained aggregate designators, wide string literals, `_Alignas`, type queries,
  qualified parameters, and single-threaded atomic builtins;
- Mach-O symbols and text/data relocations, including over-aligned data and
  dynamically aligned stack frames;
- variable-length arrays with runtime sizing, scoped stack cleanup, and
  control-flow-aware restoration;
- pthread-based synchronization and Darwin/POSIX declarations used by large
  native projects.

Unsupported constructs produce explicit diagnostics rather than being delegated
to another compiler.  The backend remains bounded: GNU assembly and most GNU
extensions, complete system-header parsing, every floating-point type, and every
aggregate ABI case remain outside the claimed scope.

## Verified native programs

The test suite covers constant returns, arithmetic and internal calls, loops,
expressions, pointers, external calls and relocations, switch/goto, arithmetic
operators, doubles, aggregates, globals, and object generation. A pycc-generated
`-c` object also links through the normal macOS startup path with `ld`.

## cJSON — built and run successfully

Source: external `../cJSON` checkout (DaveGamble/cJSON), downloaded separately
and not tracked by this repository.

The following translation units compile to pycc-generated native objects:

- `cJSON.c`
- `cJSON_Utils.c`
- `test.c`

They link with `ld` into `cjson_test`, which returns status 0 and prints the
cJSON demonstration JSON, including `Version: 1.7.19`.

Reproduce the build with:

```sh
targets/build_cjson.sh
build/cjson/cjson_test
```

The complete test suite passes with 73 tests, including automated cJSON, native
semantics, VLA, and compatibility regressions.  `tools/tcc_conformance.py`
additionally runs the portable TinyCC execution corpus with per-test timeouts
and expected-output comparisons.  The latest snapshot has 100 `RUN`, 11
`COMPILE_ERROR`, and 1 `OUTPUT_MISMATCH` results.  All TinyCC VLA cases pass.
The remaining failures are principally GNU/driver-specific tests and the
bounds-checker instrumentation test.

## zlib — built and tested successfully

Source: external `../zlib` checkout (madler/zlib), downloaded separately and
not tracked by this repository.  `targets/build_zlib.sh` compiles all library
sources and the `example` and `minigzip` test programs with pycc, links them
with `ld`, runs `example` to status 0, and verifies a gzip compression and
decompression round trip.

## libpng — built and tested successfully

Source: external `../libpng` checkout, downloaded separately and not tracked by
this repository.  `targets/build_libpng.sh` rebuilds zlib, compiles all libpng
library sources and `pngtest.c` with pycc, links them with `ld`, and runs
`pngtest` against the bundled PNG.  It finishes with `libpng passes test` and
status 0.

## Reduced libcurl and CLI build checks

Source: external `../curl` checkout, downloaded separately and not tracked by
this repository.  `targets/build_curl.sh` installs the tracked reduced
arm64-macOS configuration, compiles all 194 C sources under `lib` and all CLI
sources under `src` with pycc, and links the full CLI plus `targets/curl_smoke.c`.
It verifies `curl --version`, a libcurl initialize/easy-handle/version smoke
run, and a loopback HTTP round trip with status 0.  TLS, IPv6, and
threaded-resolver support are not claimed.

## SQLite 3.55.0 — native core and query smoke test

The official SQLite 3.55.0 amalgamation is built with pycc by
`targets/build_sqlite.sh`, including JSON.  The target uses standard malloc,
POSIX locking, and `SQLITE_THREADSAFE=1` for pthread-backed thread safety.
The smoke program creates and populates an in-memory table, executes a `SELECT`,
and verifies the returned value 42.  Both `sqlite3_close` and
`sqlite3_close_v2` are exercised by the smoke test.  A separate native pthread
test covers mutex initialization, locking, thread creation, and joining.  Native
VLA regressions cover runtime sizing, scoped cleanup, and control flow.

## nginx 1.30.9 — minimal non-TLS native build and HTTP smoke test

The official nginx 1.30.9 source archive is kept outside the repository at
`../nginx-1.30.9` (SHA-256
`ac9d2bdee6da1f98e12eedf25775048dab2ca2253a4979f54f0402eaaf414039`).
`targets/build_nginx.sh` downloads and verifies it when necessary, generates the
Darwin configuration with `targets/nginx_pycc_cc.py`, compiles the generated
source list with pycc, and links with `ld`.  PCRE, rewrite, gzip, TLS, and other
optional dependencies are disabled.  The resulting `build/nginx/nginx` reports
nginx 1.30.9, passes `nginx -t`, and serves a static file in a loopback HTTP
round trip using the kqueue event method.

```sh
targets/build_nginx.sh
```

## PostgreSQL 18.7 — full native build

`targets/build_postgresql.sh` builds official PostgreSQL 18.7 with pycc and
`ld`, with ICU, readline, and zlib enabled.  It uses the external zlib source
and Homebrew's arm64 readline/ICU dependencies, stages a test installation,
and runs the complete upstream `parallel_schedule` regression suite.  The
verified build passes all 235 tests.  The script also records the source
archive checksum and the pycc-only compiler/linker build path.

```sh
targets/build_postgresql.sh
```
