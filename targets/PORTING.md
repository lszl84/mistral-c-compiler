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
- Mach-O symbols and text/data relocations.

Unsupported constructs produce explicit diagnostics rather than being delegated
to another compiler. Complete system-header parsing, all floating-point types,
all aggregate ABI cases, calls with more than eight total arguments, and the
full C/C23 grammar remain future work.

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

The complete test suite passes with 20 tests, including an automated cJSON
compile/link/run regression test.

libpng, curl, SQLite, and the Linux kernel have not been ported.
