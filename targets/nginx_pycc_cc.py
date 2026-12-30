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
import subprocess
import sys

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
        if arg.endswith(".o"):
            objects.append(arg)
        index += 1
    if objects:
        output = argv[argv.index("-o") + 1] if "-o" in argv else "a.out"
        command = [
            "ld", "-arch", "arm64", "-platform_version", "macos", "11.0", "11.0",
            "-o", output, *objects, libsystem(),
        ]
        return subprocess.run(command).returncode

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
        if arg in ("-arch", "-U", "-x", "-MF", "-MT", "-MQ"):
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
