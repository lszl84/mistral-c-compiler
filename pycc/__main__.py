"""Command-line driver for pycc's native C compiler."""
from __future__ import annotations

import argparse
import os
from pathlib import Path
import subprocess
import sys
import tempfile

from . import __version__
from .codegen import generate
from .checker import Checker
from .errors import CompileError
from .native import compile_native, linker_command
from .optimizer import optimize
from .parser import Parser
from .preprocessor import preprocess


def make_argument_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="pycc",
        description="A Python C compiler with pycc-owned native object generation.",
    )
    parser.add_argument("input", nargs="?", help="C source file (or - for standard input)")
    parser.add_argument("-o", "--output", help="output file")
    parser.add_argument("-E", action="store_true", help="preprocess only")
    parser.add_argument("-S", action="store_true", help="generate assembly (not yet implemented by the native backend)")
    parser.add_argument("-c", action="store_true", help="write a pycc-generated object file")
    parser.add_argument("--emit-c", action="store_true", help="write an intermediate C translation unit for debugging")
    parser.add_argument("--frontend-only", action="store_true", help="run preprocessing/parsing/checking without code generation")
    parser.add_argument("-I", action="append", default=[], metavar="DIR", help="include directory")
    parser.add_argument("-D", action="append", default=[], metavar="NAME[=VALUE]", help="define a preprocessor macro")
    parser.add_argument("-O", action="append", default=[], metavar="LEVEL", help="optimization level")
    parser.add_argument("-g", action="store_true", help="accepted for command-line compatibility")
    parser.add_argument("-Wall", action="store_true", help="accepted for command-line compatibility")
    parser.add_argument("--std", default="c11", choices=["c89", "c90", "c99", "c11", "c17", "c23"], help="C language level")
    parser.add_argument("--version", action="version", version=f"pycc {__version__}")
    return parser


def read_source(name: str) -> tuple[str, str]:
    if name == "-":
        return sys.stdin.read(), "<stdin>"
    path = Path(name)
    return path.read_text(encoding="utf-8"), str(path)


def frontend(source: str, filename: str, defines: list[str], include_dirs: list[str] | None = None,
             optimize_enabled: bool = True):
    parsed = preprocess(source, filename, include_dirs=include_dirs or [], defines=defines)
    for diagnostic in parsed.diagnostics:
        print(diagnostic.format(), file=sys.stderr)
    program = Parser(parsed, filename).parse()
    checker = Checker(program, filename)
    checker.check()
    program.checker = checker
    if optimize_enabled:
        optimize(program)
    return parsed, program


def main(argv: list[str] | None = None) -> int:
    args = make_argument_parser().parse_args(argv)
    if not args.input:
        make_argument_parser().error("an input C file is required (use - for stdin)")
    try:
        source, filename = read_source(args.input)
        if args.E:
            parsed = preprocess(source, filename, include_dirs=args.I, defines=args.D)
            for diagnostic in parsed.diagnostics:
                print(diagnostic.format(), file=sys.stderr)
            text = "\n".join(parsed.includes + parsed.pragmas)
            if text:
                text += "\n"
            text += parsed.source
            if args.output:
                Path(args.output).write_text(text, encoding="utf-8")
            else:
                sys.stdout.write(text)
            return 0

        parsed, program = frontend(source, filename, args.D, args.I,
                                   optimize_enabled=not args.O or args.O[-1] != "0")
        if args.frontend_only:
            return 0
        if args.emit_c:
            generated = generate(program)
            if args.output:
                Path(args.output).write_text(generated, encoding="utf-8")
            else:
                sys.stdout.write(generated)
            return 0
        if args.S:
            raise CompileError("native assembly output is not implemented; use -c for an object file")

        input_path = Path(args.input) if args.input != "-" else Path("input.c")
        if args.c:
            output = Path(args.output) if args.output else input_path.with_suffix(".o")
            output.write_bytes(compile_native(program, filename, include_start=False))
            return 0

        output = Path(args.output) if args.output else Path("a.out")
        with tempfile.TemporaryDirectory(prefix="pycc-native-") as directory:
            object_path = Path(directory) / "translation-unit.o"
            object_path.write_bytes(compile_native(program, filename, include_start=True))
            command = linker_command(output, [object_path], entry=True)
            try:
                result = subprocess.run(command)
                return result.returncode
            except FileNotFoundError as error:
                print(f"pycc: error: standard linker or SDK tool not found: {error}", file=sys.stderr)
                return 1
    except CompileError as error:
        print(error.format(), file=sys.stderr)
        return 1
    except (OSError, UnicodeError) as error:
        print(f"pycc: error: {error}", file=sys.stderr)
        return 1
    except Exception as error:
        if os.environ.get("PYCC_DEBUG"):
            raise
        print(f"pycc: internal error: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
