# pycc — ANSI C compiler project

pycc is a work-in-progress ANSI C compiler written in Python, developed by Mistral 5 Nano running locally on Macbook Pro M3 Max 96GB RAM. It preprocesses and parses C, performs semantic
analysis and optimization, and generates native macOS arm64 object files for
linking with a standard linker.

It is **not yet a complete ANSI/ISO C implementation**; see the limitations
below. No GCC, Clang, `cc`, or other C compiler is used by the native build path.

The native backend targets **macOS arm64 Mach-O objects**. A standard linker
such as `ld` performs the final link. The cJSON sources, including
`cJSON_Utils.c` and `test.c`, have been successfully built and run this way.

## Quick start

```sh
# Compile C to a pycc-owned object file
python3 -m pycc tests/native_return.c -c -o native_return.o

# Compile and link an executable using only pycc and the standard linker
python3 -m pycc tests/native_return.c -o native_return
./native_return
```

Other modes:

```sh
python3 -m pycc -E program.c          # preprocessed source
python3 -m pycc --frontend-only program.c
python3 -m pycc -DDEBUG=1 -Iinclude program.c -c -o program.o
```

Use `-` as the input name to read from standard input.  Diagnostics use
`file:line:column: error: message` formatting.  The native backend reports an
error for unsupported constructs rather than delegating them to another
compiler.

## Implementation

The pipeline is:

1. **Preprocessor** — object-like and function-like macros, variadic macros,
   stringization, token pasting, conditional inclusion, `#include`, `#undef`,
   `#error`, and `#warning`.  Quoted local headers are recursively included.
2. **Lexer and parser** — source-located tokens and a recursive-descent C
   grammar, including complicated pointer/array/function declarators.
3. **Semantic analyzer** — lexical scopes, typedefs and tags, function
   signatures, lvalue/pointer/arithmetic checks, initializers, and returns.
4. **Optimizer** — conservative constant folding that avoids implementation-
   sensitive C overflow and signed arithmetic cases.
5. **Native backend** — arm64 instruction generation and a pycc-owned Mach-O
   object writer, including undefined symbols and `ARM64_RELOC_BRANCH26`
   relocations for external calls.  The standard linker performs the final link.

The native path emits Mach-O objects directly and does not use an intermediate
C translation unit.

## Currently supported native subset

The native backend is deliberately bounded and is not yet a complete ISO C
compiler.  It supports:

- macOS arm64 object generation and standard-linker output;
- scalar integer/pointer, `float`, and `double` function definitions and prototypes;
- automatic and static locals, global data, aggregates, arrays, and string data;
- integer and floating constants, casts, `sizeof`, and aggregate initialization;
- C99/C11 features including variable-length arrays, designated initializers,
  compound literals, `_Alignas`, `_Generic`, `_Static_assert`, wide strings,
  and a subset of atomic builtins;
- arithmetic, division/remainder, shifts, bitwise operators, comparisons,
  logical operators, conditionals, and compound assignments;
- assignments, addresses, pointer dereference, member/subscript access, and
  increment/decrement;
- blocks, returns, `if`, loops, `switch`, `goto`, `break`, and `continue`;
- direct, indirect, and declared external calls, including function pointers,
  GOT addresses, variadic stack arguments, and calls with more than eight
  total arguments.

The native backend still does **not** implement complete system-header parsing,
complete 32-bit `float`/`long double` semantics, every aggregate ABI case, the
full C11 atomic memory model, or the full C/C23 grammar.  The broader C
frontend can parse and check many more constructs; some supported features,
such as `__int128`, statement expressions, and `typeof`, are GNU extensions
rather than ISO C.

## Building external cJSON

cJSON is **not tracked by this repository**. Download it outside the repository:

```sh
git clone --depth 1 https://github.com/DaveGamble/cJSON.git ../cJSON
```

Then build and run it with pycc and `ld`:

```sh
targets/build_cjson.sh
build/cjson/cjson_test
```

The script downloads cJSON automatically if it is missing. Set `CJSON_DIR` to
use another source location or `CJSON_BUILD_DIR` to change the output directory.
The resulting test program returns zero and prints the cJSON demonstration JSON.

## Building external zlib

zlib is also kept outside the repository.  The build script downloads it if
needed, compiles every library object with pycc, links `example` and `minigzip`
with `ld`, and runs both the zlib test program and a gzip round trip:

```sh
targets/build_zlib.sh
```

Set `ZLIB_DIR` to use another source location or `ZLIB_BUILD_DIR` to change the
output directory.  No system C compiler is used.

## Building external libpng

libpng is kept outside the repository as well.  `targets/build_libpng.sh`
uses the prebuilt `pnglibconf.h` when necessary, rebuilds zlib, compiles the
libpng library and `pngtest.c` with pycc, links everything with `ld`, and runs
the libpng test suite:

```sh
targets/build_libpng.sh
```

Set `LIBPNG_DIR` or `LIBPNG_BUILD_DIR` to override the source or output
locations.  The test finishes with `libpng passes test` and status 0.

## libcurl and CLI smoke builds

`targets/build_curl.sh` builds every C source under curl's `lib` and `src`
directories with pycc, using the tracked reduced arm64-macOS configuration in
`targets/curl_config_mac_arm64.h`.  It links the full curl CLI and a small
libcurl smoke program, verifies `curl --version`, initializes and cleans up an
easy handle, and prints `curl_version()`:

```sh
targets/build_curl.sh
```

Set `CURL_DIR`, `CURL_BUILD_DIR`, or `CURL_CONFIG` to override the source,
output, or configuration locations.  This verifies reduced libcurl and CLI
builds plus a loopback HTTP round trip; it does not claim TLS, IPv6, or
threaded-resolver support.

## SQLite 3.55.0 — core library and query smoke test

The official SQLite 3.55.0 amalgamation is kept outside the repository at
`../sqlite/sqlite-amalgamation-3550000` (or override it with `SQLITE_DIR`).
`targets/build_sqlite.sh` compiles the complete `sqlite3.c`, including JSON,
with pycc and links a small program with `ld`.  The smoke test opens an
in-memory database, creates and populates a table, runs a `SELECT`, and verifies
that the returned value is 42.

The target uses standard malloc, POSIX locking, and `SQLITE_THREADSAFE=1`
for pthread-backed thread safety.  Both `sqlite3_close` and
`sqlite3_close_v2` are exercised by the smoke test.  Native VLA regressions
cover runtime sizing, scoped cleanup, and control flow.

```sh
targets/build_sqlite.sh
```

## nginx 1.30.9 — minimal non-TLS build and HTTP smoke test

`targets/build_nginx.sh` builds the official nginx 1.30.9 source outside the
repository with pycc and `ld`.  It generates the Darwin configuration using the
pycc-only wrapper in `targets/nginx_pycc_cc.py`, disables PCRE, rewrite, gzip,
TLS, and other optional dependencies, and verifies a loopback static-file HTTP
request.  The executable is written to `build/nginx/nginx`.

```sh
targets/build_nginx.sh
```

## PostgreSQL 18.7 — full ICU, readline, and zlib native build

`targets/build_postgresql.sh` builds the official PostgreSQL 18.7 source with
pycc and the system linker.  It enables ICU, GNU readline, and zlib rather than
producing a reduced database.  The script verifies the source archive,
compiles the external zlib objects with pycc, configures an out-of-tree build,
installs a staged test tree, supplies arm64 runtime library paths, and runs the
complete `parallel_schedule` regression suite.

The default dependency locations are the official source beside this repository
and Homebrew's arm64 readline/ICU installations.  Override them with
`POSTGRESQL_DIR`, `READLINE_PREFIX`, `ICU_PREFIX`, `ZLIB_DIR`, or the build and
install directory variables documented at the top of the script.

```sh
targets/build_postgresql.sh
```

The verified full build reports PostgreSQL 18.7 and passes all 235 tests in the
upstream parallel regression schedule, including numeric/Ryu conversion,
GEQO, text-search dictionaries, compression, subscriptions, and ICU-related
paths.

## TCC conformance corpus

TinyCC's test sources are used as external test data, not as a compiler
dependency.  After cloning TinyCC beside this repository, run:

```sh
python3 tools/tcc_conformance.py --jobs 4 --timeout 3
```

The runner invokes only pycc and the standard linker, applies execution
timeouts, and compares program output with TCC's checked-in `.expect` files.
GNU-specific, assembly, and platform-specific tests are excluded from the
initial portable corpus; failures are recorded separately rather than hidden.
The latest snapshot is **100 RUN, 11 COMPILE_ERROR, and 1 OUTPUT_MISMATCH**;
the remaining failures are primarily GNU/driver-specific tests and the
bounds-checker instrumentation test.

## Reference drafts

Freely available WG14 drafts are in `reference/`:

- `n3998-c2y-working-draft.pdf` — latest full C202y working draft found, N3998;
- `n3220-c23-working-draft.pdf` — ISO/IEC 9899:2024 working draft N3220;
- `n3096-c23-draft.pdf` — C23 working draft N3096;
- `n1570-c11-draft.pdf` — C11 committee draft N1570.

The official ISO standard itself is paywalled; these are freely distributed
working drafts from <https://www.open-std.org/jtc1/sc22/wg14/www/docs/>.

## Tests

```sh
python3 -m unittest discover -s tests -v
```

The suite separates broad frontend validation from native end-to-end tests.
Native tests compile and run programs using only pycc and the standard linker.
The current suite contains **73 tests**.

## Project porting status

`targets/PORTING.md` records the successful native cJSON, zlib, libpng, reduced
libcurl/CLI, SQLite, nginx, and full PostgreSQL 18.7 build and test runs.  nginx
uses a minimal non-TLS configuration and passes a loopback HTTP round trip;
TLS, PCRE, and gzip support are not claimed for that target.  PostgreSQL is
built with ICU, readline, and zlib enabled and passes all 235 upstream
regression tests.
