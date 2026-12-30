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
  dynamically aligned stack frames.

Unsupported constructs produce explicit diagnostics rather than being delegated
to another compiler.  The backend remains bounded: variable-length arrays,
pthread-based atomic tests, GNU assembly and most GNU extensions, complete
system-header parsing, every floating-point type, and every aggregate ABI case
remain outside the claimed scope.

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

The complete test suite passes with 51 tests, including automated cJSON and
native semantics compile/link/run regression tests.  `tools/tcc_conformance.py`
additionally runs the portable TinyCC execution corpus with per-test timeouts
and expected-output comparisons.  The latest snapshot has 89 `RUN`, 20
`COMPILE_ERROR`, and 3 `OUTPUT_MISMATCH` results.  The mismatches are the
bounds-checker instrumentation test, an out-of-range floating-to-integer
conversion (undefined or implementation-defined by ISO C), and TCC's
non-ISO signed promotion of wide unsigned bit-fields.  The positive
`125_atomic_misc` variants also pass individually; its default invocation has
no selected `main` and is not a runtime test.  Remaining compile errors are
principally VLAs, pthread-dependent atomics, GNU assembly/driver-specific
tests, and diagnostic-variant tests.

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
POSIX locking, and `SQLITE_THREADSAFE=0`; it does not require Apple zone
allocator or pthread support.  The smoke program creates and populates an
in-memory table, executes a `SELECT`, and verifies the returned value 42.

`sqlite3_close` and `sqlite3_close_v2` still fail in the native backend and are
not part of the passing smoke test.  The test finalizes its statement but leaves
the database handle open until process exit.  True VLA support remains a
separate milestone.
