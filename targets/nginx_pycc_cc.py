#!/usr/bin/env python3
"""pycc-only compiler wrapper used by nginx's configure and generated makefile.

nginx's configure probes are useful for generating its platform headers, but its
normal compiler driver flags are not all understood by pycc.  This wrapper keeps
those probes and all C compilation on pycc; only final object links go directly
to the system linker.
"""
from __future__ import annotations

import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]


def libsystem() -> str:
    sdk = os.environ.get("MACOSX_SDK") or subprocess.check_output(
        ["xcrun", "--show-sdk-path"], text=True).strip()
    for name in ("libSystem.tbd", "libSystem.B.tbd"):
        candidate = Path(sdk) / "usr/lib" / name
        if candidate.exists():
            return str(candidate)
    raise RuntimeError(f"libSystem stub not found in {sdk}")


def main(argv: list[str]) -> int:
    if any(arg in argv for arg in ("-v", "-V", "--version")):
        print("pycc nginx configure wrapper")
        return 0

    if "-E" in argv or any(Path(arg).name.startswith("conftest") and arg.endswith(".c") for arg in argv):
        include_dirs = [Path.cwd(), Path(subprocess.check_output(
            ["xcrun", "--show-sdk-path"], text=True).strip()) / "usr/include"]
        index = 0
        while index < len(argv):
            arg = argv[index]
            if arg == "-I" and index + 1 < len(argv):
                include_dirs.append(Path(argv[index + 1]))
                index += 2
                continue
            if arg.startswith("-I") and len(arg) > 2:
                include_dirs.append(Path(arg[2:]))
            index += 1
        for arg in argv:
            if not arg.endswith(".c") or not Path(arg).is_file():
                continue
            if not Path(arg).name.startswith("conftest"):
                continue
            text = Path(arg).read_text(errors="replace")
            for match in re.finditer(r"#\s*include\s*([<\"])([^>\"]+)[>\"]", text):
                quoted, name = match.groups()
                if name in {"stdarg.h", "stdbool.h"}:
                    # These are compiler-provided headers, not SDK files.
                    continue
                candidates = []
                if quoted == '"':
                    candidates.append(Path(arg).parent / name)
                candidates.extend(directory / name for directory in include_dirs)
                if not any(candidate.is_file() for candidate in candidates):
                    print(f"{arg}: {name}: No such file or directory", file=sys.stderr)
                    return 1

    objects = []
    index = 0
    while index < len(argv):
        arg = argv[index]
        if arg == "-o":
            index += 2
            continue
        if arg.startswith("-o") and len(arg) > 2:
            index += 1
            continue
        if arg.endswith((".o", ".a")):
            objects.append(arg)
        index += 1
    generated_objects: list[str] = []
    temporary = None
    source_files = [arg for arg in argv if arg.endswith(".c") and Path(arg).is_file()]
    if source_files and "-c" not in argv and "-E" not in argv:
        # pycc's command-line driver intentionally accepts only compiler
        # options.  Configure also uses CC for source-plus-library link
        # probes, so compile those sources here and retain the linker flags
        # instead of silently dropping -L/-l when delegating to pycc.
        temporary = tempfile.TemporaryDirectory(prefix="pycc-wrapper-")
        env = os.environ.copy()
        env["PYTHONPATH"] = str(ROOT) + (
            os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else ""
        )
        compile_args: list[str] = []
        index = 0
        while index < len(argv):
            arg = argv[index]
            if arg in ("-I", "-D", "-U", "-x"):
                if index + 1 < len(argv):
                    compile_args.extend((arg, argv[index + 1]))
                index += 2
                continue
            if arg == "-O":
                index += 1
                if index < len(argv) and not argv[index].startswith("-"):
                    index += 1
                continue
            if arg in ("-isysroot", "-arch"):
                index += 2
                continue
            if arg == "-pthread":
                compile_args.extend(("-D_REENTRANT", "-D_THREAD_SAFE"))
                index += 1
                continue
            if arg.startswith(("-I", "-D")) or arg in {"-g", "-Wall"} or \
                    (arg.startswith("-O") and len(arg) > 2) or arg == "--std" or arg.startswith("--std="):
                compile_args.append(arg)
                index += 1
                continue
            index += 1
        for source_index, source in enumerate(source_files):
            object_path = str(Path(temporary.name) / f"source-{source_index}.o")
            result = subprocess.run(
                [sys.executable, "-m", "pycc", *compile_args, "-c", source, "-o", object_path],
                env=env,
            )
            if result.returncode:
                temporary.cleanup()
                return result.returncode
            generated_objects.append(object_path)
        objects.extend(generated_objects)

    if objects:
        output = argv[argv.index("-o") + 1] if "-o" in argv else "a.out"
        link_options = []
        link_items = []
        index = 0
        while index < len(argv):
            arg = argv[index]
            if arg in ("-L", "-l", "-bundle_loader", "-u", "-alias", "-needed_library"):
                if index + 1 < len(argv):
                    link_items.extend((arg, argv[index + 1]))
                index += 2
                continue
            if arg.startswith(("-L", "-l")) and len(arg) > 2:
                link_items.append(arg)
                index += 1
                continue
            if arg in ("-bundle", "-shared", "-export_dynamic", "-dead_strip", "-dead_strip_dylibs"):
                link_items.append(arg)
                index += 1
                continue
            if arg == "-dynamiclib":
                link_items.append("-dylib")
                index += 1
                continue
            if arg in ("-install_name", "-compatibility_version", "-current_version", "-exported_symbols_list"):
                if index + 1 < len(argv):
                    link_items.extend((arg, argv[index + 1]))
                index += 2
                continue
            if arg.startswith("-Wl,"):
                linker_options = {
                    "--export-dynamic": "-export_dynamic",
                    "--dead_strip_dylibs": "-dead_strip_dylibs",
                }
                link_items.extend(linker_options.get(option, option)
                                  for option in arg.split(",", 1)[1].split(","))
                index += 1
                continue
            if arg in ("-isysroot", "-arch", "-framework", "-Xlinker", "-Xassembler"):
                index += 2
                continue
            if arg.endswith((".o", ".a")):
                link_items.append(arg)
            index += 1
        command = [
            "ld", "-arch", "arm64", "-platform_version", "macos", "11.0", "11.0",
            "-o", output, "-L" + (os.environ.get("MACOSX_SDK") or subprocess.check_output(
                ["xcrun", "--show-sdk-path"], text=True).strip()) + "/usr/lib",
            *generated_objects, *link_items, libsystem(),
        ]
        result = subprocess.run(command)
        if temporary is not None:
            temporary.cleanup()
        return result.returncode

    # Translate only the options needed by pycc.  Configure and nginx's
    # makefile use a mixture of separated and joined -I/-D/-o forms.
    translated: list[str] = []
    index = 0
    while index < len(argv):
        arg = argv[index]
        if arg in ("-I", "-D", "-o"):
            if index + 1 >= len(argv):
                return 2
            translated.extend((arg, argv[index + 1]))
            index += 2
            continue
        if arg in ("-arch", "-U", "-x", "-MF", "-MT", "-MQ", "-isysroot",
                   "-framework", "-Xlinker", "-Xassembler"):
            index += 2
            continue
        if arg in ("-c", "-E") or arg.endswith(".c"):
            translated.append(arg)
            index += 1
            continue
        if arg.startswith(("-I", "-D", "-o")):
            translated.append(arg)
            index += 1
            continue
        if arg.startswith((
            "-W", "-O", "-f", "-Wl,", "-std=", "-pipe", "-g", "-shared",
            "-dynamiclib", "-pthread", "-m64", "-m32", "-MD", "-MMD", "-MP",
            "-isysroot", "-framework", "-target", "-stdlib=", "-qlanglvl=",
        )):
            index += 1
            continue
        if arg.endswith(".o"):
            index += 1
            continue
        # Keep non-compiler arguments only when they are meaningful to pycc.
        if arg.startswith(("-L", "-l")):
            index += 1
            continue
        translated.append(arg)
        index += 1

    env = os.environ.copy()
    env["PYTHONPATH"] = str(ROOT) + (
        os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else ""
    )
    return subprocess.run([sys.executable, "-m", "pycc", *translated], env=env).returncode


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
