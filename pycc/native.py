"""Native instruction helpers, constant evaluation, and linker support for pycc."""
from __future__ import annotations

import os
import struct
import sys
from pathlib import Path
from typing import Iterable

from .ast import Expr, Program
from .errors import CompileError


# ---------------------------------------------------------------------------
# arm64 instruction encoding


def u32(value: int) -> bytes:
    return struct.pack("<I", value & 0xFFFFFFFF)


def movz(register: int, immediate: int, shift: int = 0) -> int:
    return 0xD2800000 | ((shift // 16) << 21) | ((immediate & 0xFFFF) << 5) | register


def movk(register: int, immediate: int, shift: int = 0) -> int:
    return 0xF2800000 | ((shift // 16) << 21) | ((immediate & 0xFFFF) << 5) | register




def load_immediate(register: int, value: int) -> list[int]:
    value &= 0xFFFFFFFFFFFFFFFF
    chunks = [(value >> (16 * index)) & 0xFFFF for index in range(4)]
    result = [movz(register, chunks[0])]
    for index in range(1, 4):
        if chunks[index] or any(chunks[index + 1:]):
            result.append(movk(register, chunks[index], 16 * index))
    return result


# ---------------------------------------------------------------------------
# Native frontend subset


def integer_value(expression: Expr):
    """Evaluate a side-effect-free integer expression, or return None."""
    if expression.kind == "constant":
        text = expression.value
        if not text:
            return None
        if "'" in text:
            import ast as python_ast
            try:
                literal = text
                for prefix in ("u8", "u", "U", "L"):
                    if literal.startswith(prefix) and len(literal) > len(prefix) and literal[len(prefix)] == "'":
                        literal = literal[len(prefix):]
                        break
                value = python_ast.literal_eval(literal)
                if isinstance(value, bytes):
                    return value[0] if value else 0
                return ord(value[0]) if value else 0
            except Exception:
                return None
        if text[0] in "\"":
            return None
        # Reuse the lexer-compatible numeric rules without folding floats.
        import re
        value = text.replace("'", "")
        is_hex = value.lower().startswith("0x")
        value = re.sub(r"[uUlL]+$" if is_hex else r"[uUlLfF]+$", "", value)
        try:
            if re.search(r"[.eEpP]", value) and not is_hex:
                return None
            if is_hex and re.match(r"^0[xX][0-9a-fA-F]+$", value):
                return int(value, 16)
            if re.match(r"^0[bB][01]+$", value):
                return int(value, 2)
            if len(value) > 1 and value.startswith("0") and re.match(r"^0[0-7]+$", value):
                return int(value, 8)
            if re.match(r"^[0-9]+$", value):
                return int(value, 10)
        except ValueError:
            return None
        return None
    if expression.kind == "unary":
        operand = integer_value(expression.children[0])
        if operand is None:
            return None
        op = expression.value
        if op == "+": return operand
        if op == "-": return -operand
        if op == "~": return ~operand
        if op == "!": return int(not operand)
        return None
    if expression.kind == "binary":
        left = integer_value(expression.children[0])
        right = integer_value(expression.children[1])
        if left is None or right is None:
            return None
        op = expression.value
        try:
            if op == "+": return left + right
            if op == "-": return left - right
            if op == "*": return left * right
            if op == "/" and right: return int(left / right)
            if op == "%" and right: return left - int(left / right) * right
            if op == "<<": return left << right
            if op == ">>": return left >> right
            if op == "&": return left & right
            if op == "|": return left | right
            if op == "^": return left ^ right
            if op == "==": return int(left == right)
            if op == "!=": return int(left != right)
            if op == "<": return int(left < right)
            if op == "<=": return int(left <= right)
            if op == ">": return int(left > right)
            if op == ">=": return int(left >= right)
            if op == "&&": return int(bool(left) and bool(right))
            if op == "||": return int(bool(left) or bool(right))
        except (ArithmeticError, ValueError):
            return None
    if expression.kind == "conditional":
        condition = integer_value(expression.children[0])
        if condition is None:
            return None
        return integer_value(expression.children[1] if condition else expression.children[2])
    return None


def compile_native(program: Program, filename: str = "<input>", include_start: bool = False) -> bytes:
    from .native_scalar import generate_scalar_native
    return generate_scalar_native(program, filename, include_start)


def linker_command(output: Path, objects: Iterable[Path], entry: bool = True) -> list[str]:
    """Construct a standard-linker command for the current macOS host."""
    if sys.platform != "darwin":
        raise CompileError("the initial native object writer currently targets macOS arm64")
    sdk = os.environ.get("MACOSX_SDK") or ""
    if not sdk:
        import subprocess
        try:
            sdk = subprocess.check_output(["xcrun", "--show-sdk-path"], text=True).strip()
        except (OSError, subprocess.CalledProcessError):
            sdk = ""
    candidates = []
    if sdk:
        candidates.extend([
            Path(sdk) / "usr/lib/libSystem.tbd",
            Path(sdk) / "usr/lib/libSystem.B.tbd",
        ])
    candidates.extend([Path("/usr/lib/libSystem.B.dylib"), Path("/usr/lib/libSystem.dylib")])
    system = next((path for path in candidates if path.exists()), None)
    if system is None:
        raise CompileError("could not locate libSystem for the standard linker")
    command = ["ld", "-arch", "arm64", "-platform_version", "macos", "11.0", "11.0"]
    if entry:
        command.extend(["-e", "_start"])
    command.extend(["-o", str(output)])
    command.extend(str(path) for path in objects)
    command.append(str(system))
    return command
