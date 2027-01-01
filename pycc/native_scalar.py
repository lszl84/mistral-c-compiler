"""Scalar arm64 code generation for pycc's native backend.

This is intentionally a bounded backend, not a claim of full C support.  It
handles integer/pointer scalar functions, stack locals, arithmetic, branches,
and direct calls between pycc-generated functions.  Unsupported constructs fail
with a source diagnostic rather than falling back to another compiler.
"""
from __future__ import annotations

from typing import Iterable
from dataclasses import dataclass
import ast as python_ast
import re
import struct
import hashlib

from .ast import Declaration, Expr, Field, FunctionDef, Init, Param, Program, Stmt, Type
from .errors import CompileError, SourceLocation
from .native import integer_value, load_immediate, u32
from .native_object import MachOObject, ObjectSymbol, ObjectRelocation
from .darwin_constants import ERRNO_CONSTANTS, POSIX_CONSTANTS, STDINT_CONSTANTS, ZLIB_CONSTANTS


# Register numbers: x0..x30, sp/xzr = 31.
SP = 31
FP = 20
XZR = 31
LR = 30


def rr(base: int, rd: int, rn: int, rm: int) -> int:
    return base | (rm << 16) | (rn << 5) | rd


def ri(base: int, rd: int, rn: int, immediate: int) -> int:
    return base | ((immediate & 0xFFF) << 10) | (rn << 5) | rd


def mov_reg(rd: int, rm: int) -> int:
    return rr(0xAA000000, rd, XZR, rm)


def add_reg(rd: int, rn: int, rm: int) -> int:
    return rr(0x8B000000, rd, rn, rm)


def sub_reg(rd: int, rn: int, rm: int) -> int:
    return rr(0xCB000000, rd, rn, rm)


def mul_reg(rd: int, rn: int, rm: int) -> int:
    # MUL is the MADD alias with XZR as the addend.
    return rr(0x9B000000, rd, rn, rm) | (31 << 10)


def and_reg(rd: int, rn: int, rm: int) -> int:
    return rr(0x8A000000, rd, rn, rm)


def or_reg(rd: int, rn: int, rm: int) -> int:
    return rr(0xAA000000, rd, rn, rm)


def eor_reg(rd: int, rn: int, rm: int) -> int:
    return rr(0xCA000000, rd, rn, rm)


def lslv(rd: int, rn: int, rm: int) -> int:
    return rr(0x9AC02000, rd, rn, rm)


def asrv(rd: int, rn: int, rm: int) -> int:
    return rr(0x9AC02800, rd, rn, rm)


def lsrv(rd: int, rn: int, rm: int) -> int:
    return rr(0x9AC02400, rd, rn, rm)


def umulh(rd: int, rn: int, rm: int) -> int:
    return rr(0x9BC07C00, rd, rn, rm)


def add_imm(rd: int, rn: int, immediate: int) -> int:
    return ri(0x91000000, rd, rn, immediate)


def sub_imm(rd: int, rn: int, immediate: int) -> int:
    return ri(0xD1000000, rd, rn, immediate)


def cmp_reg(rn: int, rm: int) -> int:
    return rr(0xEB000000, 31, rn, rm)


def fmov_d_from_x(rd: int, rm: int) -> int:
    return 0x9E670000 | (rm << 5) | rd


def fmov_x_from_d(rd: int, rn: int) -> int:
    return 0x9E660000 | (rn << 5) | rd


def fmov_s_from_w(rd: int, rm: int) -> int:
    return 0x1E270000 | (rm << 5) | rd


def fmov_w_from_s(rd: int, rn: int) -> int:
    return 0x1E260000 | (rn << 5) | rd


def fcvt_d_from_s(rd: int, rn: int) -> int:
    return 0x1E22C000 | (rn << 5) | rd


def fcvt_s_from_d(rd: int, rn: int) -> int:
    return 0x1E624000 | (rn << 5) | rd


def scvtf_s_from_w(rd: int, rn: int) -> int:
    return 0x1E220000 | (rn << 5) | rd


def fcvtzs_w_from_s(rd: int, rn: int) -> int:
    return 0x1E380000 | (rn << 5) | rd


def scvtf_d_from_x(rd: int, rn: int) -> int:
    return 0x9E620000 | (rn << 5) | rd


def ucvtf_d_from_x(rd: int, rn: int) -> int:
    return 0x9E630000 | (rn << 5) | rd


def ucvtf_s_from_w(rd: int, rn: int) -> int:
    return 0x1E230000 | (rn << 5) | rd


def fcvtzs_x_from_d(rd: int, rn: int) -> int:
    return 0x9E780000 | (rn << 5) | rd


def fcvtzu_x_from_d(rd: int, rn: int) -> int:
    return 0x9E790000 | (rn << 5) | rd


def fp_register(base: int, rd: int, rn: int, rm: int) -> int:
    return base | (rm << 16) | (rn << 5) | rd


def blr(register: int) -> int:
    return 0xD63F0000 | (register << 5)


@dataclass
class InstructionSequence:
    words: list[int]


def _memory_instruction(base: int, rt: int, rn: int, offset: int, scale: int):
    if offset % scale:
        raise ValueError("memory offset must be aligned")
    if 0 <= offset <= 4095 * scale:
        return base | ((offset // scale) << 10) | (rn << 5) | rt
    # x17 is reserved for large frame/address displacements.  Avoid it when
    # it is itself an operand; x16 is the indirect-call scratch register.
    scratch = 17 if rt != 17 and rn != 17 else 16 if rt != 16 and rn != 16 else 15
    if scratch in {rt, rn}:
        raise ValueError("no scratch register for large memory offset")
    words: list[int] = []
    remaining = offset
    if remaining >= 0:
        while remaining > 4095:
            words.append(add_imm(scratch, rn, 4095))
            rn = scratch
            remaining -= 4095
        if remaining:
            words.append(add_imm(scratch, rn, remaining))
    else:
        remaining = -remaining
        while remaining > 4095:
            words.append(sub_imm(scratch, rn, 4095))
            rn = scratch
            remaining -= 4095
        if remaining:
            words.append(sub_imm(scratch, rn, remaining))
    words.append(base | (scratch << 5) | rt)
    return InstructionSequence(words)


def ldr(rt: int, rn: int, offset: int = 0):
    return _memory_instruction(0xF9400000, rt, rn, offset, 8)


def load_w(rt: int, rn: int, offset: int = 0):
    return _memory_instruction(0xB9400000, rt, rn, offset, 4)


def str_reg(rt: int, rn: int, offset: int = 0):
    return _memory_instruction(0xF9000000, rt, rn, offset, 8)


def store_w(rt: int, rn: int, offset: int = 0):
    return _memory_instruction(0xB9000000, rt, rn, offset, 4)


def ldaxr(rt: int, rn: int, size: int = 8) -> int:
    """Load-acquire exclusive, using the baseline ARMv8 encoding."""
    if size == 8:
        return 0xC85FFC00 | (rn << 5) | rt
    if size == 4:
        return 0x885FFC00 | (rn << 5) | rt
    raise ValueError("ldaxr supports only 32- and 64-bit objects")


def stlxr(rs: int, rt: int, rn: int, size: int = 8) -> int:
    """Store-release exclusive, using the baseline ARMv8 encoding."""
    if size == 8:
        return 0xC800FC00 | (rs << 16) | (rn << 5) | rt
    if size == 4:
        return 0x8800FC00 | (rs << 16) | (rn << 5) | rt
    raise ValueError("stlxr supports only 32- and 64-bit objects")


def ldar(rt: int, rn: int, size: int = 8) -> int:
    if size == 8:
        return 0xC8DFFC00 | (rn << 5) | rt
    if size == 4:
        return 0x88DFFC00 | (rn << 5) | rt
    raise ValueError("ldar supports only 32- and 64-bit objects")


def stlr(rt: int, rn: int, size: int = 8) -> int:
    if size == 8:
        return 0xC89FFC00 | (rn << 5) | rt
    if size == 4:
        return 0x889FFC00 | (rn << 5) | rt
    raise ValueError("stlr supports only 32- and 64-bit objects")


@dataclass
class Branch:
    kind: str
    label: str
    condition: int = 0
    register: int = 0


class CodeBuilder:
    def __init__(self):
        self.items: list[int | Branch | InstructionSequence] = []
        self.labels: dict[str, int] = {}
        self.counter = 0
        self.relocations: list[ObjectRelocation] = []

    def emit(self, instruction) -> None:
        if isinstance(instruction, InstructionSequence):
            self.items.extend(instruction.words)
        else:
            self.items.append(instruction)

    def emit_many(self, instructions: Iterable) -> None:
        for instruction in instructions:
            self.emit(instruction)

    def label(self, name: str) -> None:
        if name in self.labels:
            raise ValueError(f"duplicate code label {name}")
        self.labels[name] = len(self.items)

    def new_label(self, prefix: str = "L") -> str:
        self.counter += 1
        return f"{prefix}_{self.counter}"

    def branch(self, kind: str, label: str, condition: int = 0, register: int = 0) -> None:
        self.items.append(Branch(kind, label, condition, register))

    def address(self, kind: str, label: str, rd: int = 0, rn: int = 0) -> None:
        self.items.append(Branch(kind, label, condition=rn, register=rd))

    def build(self) -> tuple[bytes, dict[str, int]]:
        offsets = {name: index * 4 for name, index in self.labels.items()}
        words: list[int] = []
        for index, item in enumerate(self.items):
            if isinstance(item, int):
                words.append(item)
                continue
            pc = index * 4
            if item.kind == "adrp":
                words.append(0x90000000 | item.register)
                self.relocations.append(ObjectRelocation(pc, item.label, "page21"))
                continue
            if item.kind == "got_adrp":
                words.append(0x90000000 | item.register)
                self.relocations.append(ObjectRelocation(pc, item.label, "got_page21"))
                continue
            if item.kind == "got_load":
                words.append(0xF9400000 | (item.condition << 5) | item.register)
                self.relocations.append(ObjectRelocation(pc, item.label, "got_pageoff12"))
                continue
            if item.kind == "adr":
                delta = offsets[item.label] - pc
                words.append(0x10000000 | ((delta & 3) << 29) |
                             (((delta >> 2) & 0x7FFFF) << 5) | item.register)
                continue
            if item.kind == "add_addr":
                words.append(0x91000000 | (item.condition << 5) | item.register)
                self.relocations.append(ObjectRelocation(pc, item.label, "pageoff12"))
                continue
            if item.kind == "bl_ext":
                words.append(0x94000000)
                self.relocations.append(ObjectRelocation(pc, item.label))
                continue
            delta = offsets[item.label] - pc
            if item.kind in {"b", "bl"}:
                opcode = 0x14000000 if item.kind == "b" else 0x94000000
                words.append(opcode | ((delta >> 2) & 0x3FFFFFF))
            elif item.kind == "cond":
                words.append(0x54000000 | item.condition | (((delta >> 2) & 0x7FFFF) << 5))
            elif item.kind in {"cbz", "cbnz"}:
                opcode = 0xB4000000 if item.kind == "cbz" else 0xB5000000
                words.append(opcode | item.register | (((delta >> 2) & 0x7FFFF) << 5))
            else:
                raise ValueError(item.kind)
        return b"".join(u32(word) for word in words), offsets


class FunctionContext:
    def __init__(self, compiler: "ScalarCompiler", function: FunctionDef,
                 slots: dict[str, int], frame_size: int,
                 types: dict[str, Type] | None = None, local_bytes: int | None = None,
                 static_symbols: dict[str, ObjectSymbol] | None = None,
                 temp_capacity: int | None = None):
        self.compiler = compiler
        self.function = function
        self.slots = slots
        self.types = types or {}
        self.static_symbols = static_symbols or {}
        self.symbol_slots: dict[int, int] = {}
        self.symbol_types: dict[int, Type] = {}
        self.symbol_static: dict[int, ObjectSymbol] = {}
        self.external_objects: dict[int, ObjectSymbol] = {}
        self.reference_params: set[int] = set()
        self.frame_size = frame_size
        self.temp_base = self.compiler.align(local_bytes if local_bytes is not None else len(slots) * 8, 8)
        self.temp_depth = 0
        self.temp_capacity = temp_capacity or compiler.temp_capacity
        self.break_labels: list[str] = []
        self.continue_labels: list[str] = []
        self.switch_labels: list[dict[int, str]] = []
        self.va_entry_slot: int | None = None
        self.original_sp_slot: int | None = None
        self.lr_slot: int | None = None
        self.dynamic_frame = False
        self.va_stack_offset = 0
        self.aggregate_return_slot: int | None = None
        self.original_fp_slot: int | None = None
        self.use_fp = False
        self.hidden_ptr_slot: int | None = None
        self.vla_blocks: list[list[int]] = []
        self.continue_depths: list[int] = []
        self.break_depths: list[int] = []
        self.label_vla_slots: dict[str, set[int]] = {}
        self.literal_blocks: list[list[int]] = []
        self.vla_size_slots = dict(compiler.current_vla_size_slots)
        self.vla_size_names = dict(compiler.current_vla_size_names)
        self.vla_suffix_slots = {key: list(value) for key, value in compiler.current_vla_suffix_slots.items()}
        self.vla_suffix_names = {key: list(value) for key, value in compiler.current_vla_suffix_names.items()}

    def alloc_temp(self, count: int = 1) -> int:
        if not self.compiler.measure_temp and self.temp_depth + count > self.temp_capacity:
            self.compiler.error("native expression temporary limit exceeded", self.function)
        result = self.temp_base + self.temp_depth * 8
        self.temp_depth += count
        name = self.function.name
        self.compiler.temp_high_water[name] = max(
            self.compiler.temp_high_water.get(name, 0), self.temp_depth)
        return result

    def release_temp(self, count: int = 1) -> None:
        self.temp_depth -= count

    def c_label(self, name: str) -> str:
        return f"C_{self.function.name}_{name}"


class ScalarCompiler:
    def __init__(self, program: Program, filename: str = "<input>",
                 temp_capacities: dict[str, int] | None = None,
                 measure_temp: bool = False):
        self.program = program
        self.filename = filename
        self.temp_capacities = temp_capacities or {}
        self.measure_temp = measure_temp
        self.temp_high_water: dict[str, int] = {}
        self.builder = CodeBuilder()
        self.frame_reg = SP
        self.temp_capacity = 256
        self.current_vla_symbols: set[int] = set()
        self.current_vla_names: set[str] = set()
        self.current_vla_size_slots: dict[int, int] = {}
        self.current_vla_size_names: dict[str, int] = {}
        self.current_vla_suffix_slots: dict[int, list[int]] = {}
        self.current_vla_suffix_names: dict[str, list[int]] = {}
        self.current_symbol_static: dict[int, ObjectSymbol] = {}
        self.current_static_symbols_by_name: dict[str, ObjectSymbol] = {}
        self.functions: dict[str, FunctionDef] = {}
        self.external_declarations: set[str] = set()
        self.atomic_stub_names: set[str] = set()
        self.checker = getattr(program, "checker", None)
        self.translation_id = hashlib.sha1(filename.encode("utf-8")).hexdigest()[:10]
        self.data = bytearray()
        self.data_alignment = 8
        self.data_symbols: list[ObjectSymbol] = []
        self.data_relocations: list[ObjectRelocation] = []
        self.global_symbols: dict[str, ObjectSymbol] = {}
        self.global_types: dict[str, Type] = {}
        self.string_symbols: dict[int, ObjectSymbol] = {}
        self.string_counter = 0
        self.max_aggregate_return_size = 16
        self.max_aggregate_return_alignment = 8
        self.integer_constants = {
            "INT_MAX": (1 << 31) - 1, "INT_MIN": -(1 << 31),
            "UINT_MAX": (1 << 32) - 1, "LONG_MAX": (1 << 63) - 1,
            "LONG_MIN": -(1 << 63), "ULONG_MAX": (1 << 64) - 1,
            "SIZE_MAX": (1 << 64) - 1, "CHAR_MAX": 127, "CHAR_MIN": -128,
            "CHAR_BIT": 8, "SIZEOF_CHAR": 1, "SIZEOF_SHORT": 2, "SIZEOF_INT": 4,
            "DBL_MIN_10_EXP": -307, "DBL_MAX_10_EXP": 308,
            "DBL_DIG": 15, "DBL_MANT_DIG": 53,
            "SIZEOF_LONG": 8, "SIZEOF_LONG_LONG": 8, "SIZEOF_VOID_P": 8,
            "SIZEOF_SIZE_T": 8, "SIZEOF_OFF_T": 8, "SIZEOF_TIME_T": 8,
            "SIZEOF_CURL_OFF_T": 8, "SIZEOF_FLOAT": 4, "SIZEOF_DOUBLE": 8,
            "SIZEOF_LONG_DOUBLE": 16,
            "SCHAR_MAX": 127, "SCHAR_MIN": -128, "UCHAR_MAX": 255,
            "SHRT_MAX": 32767, "SHRT_MIN": -32768, "USHRT_MAX": 65535,
            "EOF": -1, "EXIT_SUCCESS": 0, "EXIT_FAILURE": 1,
            "O_RDONLY": 0, "O_WRONLY": 1, "O_RDWR": 2,
            "O_CREAT": 0x200, "O_TRUNC": 0x400, "O_APPEND": 0x8,
            "F_OK": 0, "X_OK": 1, "W_OK": 2, "R_OK": 4,
            "F_GETLK": 7, "F_SETLK": 8, "F_SETLKW": 9,
            "F_RDLCK": 1, "F_UNLCK": 2, "F_WRLCK": 3, "F_FULLFSYNC": 51,
            "RTLD_LAZY": 0x1, "RTLD_NOW": 0x2, "RTLD_LOCAL": 0x4,
            "RTLD_GLOBAL": 0x8, "RTLD_NOLOAD": 0x10, "RTLD_NODELETE": 0x80,
            "RTLD_FIRST": 0x100, "_SC_PAGESIZE": 29, "_SC_PAGE_SIZE": 29,
            "_PTHREAD_MUTEX_SIG_init": 0x32AAABA7, "PTHREAD_MUTEX_RECURSIVE": 2,
            "PTHREAD_CREATE_JOINABLE": 1, "PTHREAD_CREATE_DETACHED": 2,
            "PROT_NONE": 0, "PROT_READ": 1, "PROT_WRITE": 2, "PROT_EXEC": 4,
            "MAP_SHARED": 1, "MAP_PRIVATE": 2, "MAP_FIXED": 0x10,
            "MAP_FILE": 0, "MAP_ANON": 0x1000, "MAP_ANONYMOUS": 0x1000,
            "MAP_FAILED": -1, "FILENAME_MAX": 1024,
            "PATH_MAX": 1024, "MAXPATHLEN": 1024,
        }
        self.integer_constants.update(ERRNO_CONSTANTS)
        self.integer_constants.update(POSIX_CONSTANTS)
        self.integer_constants.update(STDINT_CONSTANTS)
        self.integer_constants.update(ZLIB_CONSTANTS)
        self.double_constants = {
            "DBL_MAX": float.fromhex("0x1.fffffffffffffp+1023"),
            "DBL_MIN": float.fromhex("0x1.0p-1022"),
            "DBL_EPSILON": float.fromhex("0x1.0p-52"),
            "NAN": float("nan"), "INFINITY": float("inf"),
            "HUGE_VAL": float("inf"), "HUGE_VALF": float("inf"),
            "HUGE_VALL": float("inf"),
        }

    def error(self, message: str, node=None):
        raise CompileError(message, SourceLocation(
            self.filename, getattr(node, "line", 1), getattr(node, "column", 1)))

    @staticmethod
    def align(value: int, alignment: int) -> int:
        return (value + alignment - 1) & ~(alignment - 1)

    def scalar_type(self, typ: Type | None, node=None, allow_aggregate: bool = False) -> bool:
        if typ is None:
            return False
        if typ.kind == "function":
            return False
        if not allow_aggregate and typ.kind in {"struct", "union", "array"}:
            return False
        return True

    def resolve_type(self, typ: Type | None) -> Type | None:
        if typ is None:
            return None
        if typ.kind == "typedef" and self.checker is not None:
            resolved = self.checker.lookup_typedef(typ.typedef_name or typ.name or "")
            if resolved is not None and resolved is not typ:
                return self.resolve_type(resolved)
        if typ.kind in {"struct", "union"} and typ.fields is None and typ.name and self.checker is not None:
            tag = self.checker.lookup_tag(typ.name)
            if tag is not None:
                return tag
        return typ

    def type_alignment(self, typ: Type | None) -> int:
        typ = self.resolve_type(typ)
        if typ is None:
            return 1
        if typ.alignment is not None:
            alignment_kind, alignment_value = typ.alignment
            if alignment_kind == "type":
                return self.type_alignment(alignment_value)
            alignment = self.native_integer(alignment_value)
            if alignment is None or alignment <= 0 or alignment & (alignment - 1):
                self.error("alignment must be a positive power of two", alignment_value)
            return alignment
        if typ.kind == "array":
            return self.type_alignment(typ.element)
        if typ.kind in {"struct", "union"}:
            alignment = 1
            for field in typ.fields or []:
                alignment = max(alignment, self.type_alignment(field.type))
            return alignment
        return min(8, max(1, self.type_size(typ)))

    def bitfield_width(self, field: Field) -> int | None:
        declarator = field.declarator
        if declarator is None or declarator.bitfield_width is None:
            return None
        width = self.native_integer(declarator.bitfield_width)
        if width is None or width < 0:
            self.error("native backend requires a constant nonnegative bitfield width", declarator)
        return width

    def struct_layout(self, typ: Type) -> tuple[list[tuple[Field, int, int | None, int | None]], int, int]:
        """Return (field, byte offset, bit offset, bit width) and struct size."""
        typ = self.resolve_type(typ)
        if typ is None or typ.kind not in {"struct", "union"}:
            self.error("native layout requires a struct or union")
        entries: list[tuple[Field, int, int | None, int | None]] = []
        alignment = 1
        if typ.kind == "union":
            size = 0
            for field in typ.fields or []:
                field_type = self.resolve_type(field.type)
                field_alignment = self.type_alignment(field_type)
                alignment = max(alignment, field_alignment)
                width = self.bitfield_width(field)
                if width is None:
                    entries.append((field, 0, None, None))
                    size = max(size, self.type_size(field_type))
                else:
                    entries.append((field, 0, 0, width))
                    size = max(size, self.type_size(field_type))
            return entries, self.align(size, alignment), alignment

        offset = 0
        bit_unit_offset: int | None = None
        bit_unit_size = 0
        bit_used = 0
        bit_unit_kind = None
        for field in typ.fields or []:
            field_type = self.resolve_type(field.type)
            field_alignment = self.type_alignment(field_type)
            alignment = max(alignment, field_alignment)
            width = self.bitfield_width(field)
            if width is not None:
                unit_size = self.type_size(field_type)
                if width > unit_size * 8:
                    self.error("native backend bitfield exceeds its underlying type", field.declarator)
                if width == 0:
                    if bit_unit_offset is not None:
                        offset = bit_unit_offset + bit_unit_size
                        bit_unit_offset = None
                    offset = self.align(offset, field_alignment)
                    entries.append((field, offset, 0, 0))
                    continue
                kind = (field_type.kind, field_type.signed)
                if (bit_unit_offset is None or bit_unit_kind != kind or
                        bit_used + width > bit_unit_size * 8):
                    if bit_unit_offset is not None:
                        offset = bit_unit_offset + bit_unit_size
                    offset = self.align(offset, field_alignment)
                    bit_unit_offset = offset
                    bit_unit_size = unit_size
                    bit_used = 0
                    bit_unit_kind = kind
                entries.append((field, bit_unit_offset, bit_used, width))
                bit_used += width
                offset = bit_unit_offset + bit_unit_size
            else:
                if bit_unit_offset is not None:
                    offset = bit_unit_offset + bit_unit_size
                    bit_unit_offset = None
                offset = self.align(offset, field_alignment)
                entries.append((field, offset, None, None))
                offset += self.type_size(field_type)
        return entries, self.align(offset, alignment), alignment

    def bitfield_info(self, typ: Type | None, name: str):
        typ = self.resolve_type(typ)
        if typ is not None and typ.kind == "pointer":
            typ = self.resolve_type(typ.element)
        if typ is not None and typ.kind == "array":
            typ = self.resolve_type(typ.element)
        if typ is None or typ.kind not in {"struct", "union"}:
            return None
        for field, offset, bit_offset, width in self.struct_layout(typ)[0]:
            if field.name == name and width is not None:
                return offset, bit_offset or 0, width, field.type
        return None

    def member_bitfield_info(self, expression: Expr, context: FunctionContext):
        if expression.kind != "member":
            return None
        base = expression.children[0]
        base_type = self.expression_type(context, base)
        return self.bitfield_info(base_type, expression.value)

    def is_vla_type(self, typ: Type | None) -> bool:
        typ = self.resolve_type(typ)
        if typ is None or typ.kind != "array" or typ.length is None:
            return False
        try:
            constant = self.native_integer(typ.length)
        except CompileError:
            constant = None
        if constant is None:
            return True
        return self.is_vla_type(typ.element)

    def vla_dimensions(self, typ: Type | None) -> int:
        count = 0
        typ = self.resolve_type(typ)
        while typ is not None and typ.kind == "array":
            count += 1
            typ = self.resolve_type(typ.element)
        return count

    def vla_expression_location(self, context: FunctionContext, expression: Expr):
        """Return (symbol key, name, subscript depth) for a VLA object chain."""
        if expression.kind == "name":
            symbol = expression.extra.get("symbol")
            if symbol is None and self.checker is not None:
                symbol = self.checker.lookup(expression.value)
            key = id(symbol) if symbol is not None else None
            name = expression.value
            if key in context.vla_suffix_slots or name in context.vla_suffix_names:
                return key, name, 0
        elif expression.kind == "subscript" and expression.children:
            location = self.vla_expression_location(context, expression.children[0])
            if location is not None:
                key, name, depth = location
                return key, name, depth + 1
        return None

    def vla_suffix_slot(self, context: FunctionContext, expression: Expr,
                        element: bool = False) -> int | None:
        location = self.vla_expression_location(context, expression)
        if location is None:
            return None
        key, name, depth = location
        slots = context.vla_suffix_slots.get(key, context.vla_suffix_names.get(name))
        index = depth + 1 if element else depth
        if slots is not None and index < len(slots):
            return slots[index]
        return None

    def type_size(self, typ: Type | None) -> int:
        typ = self.resolve_type(typ)
        if typ is None:
            return 8
        if typ.kind in {"char", "bool"}:
            return 1
        if typ.kind == "short":
            return 2
        if typ.kind in {"int", "enum", "float"}:
            return 4
        if typ.kind == "array":
            if typ.length is None:
                return 0
            length = self.native_integer(typ.length)
            if length is None:
                self.error("native backend does not support variable-length arrays", typ.length)
            return length * self.type_size(typ.element)
        if typ.kind in {"struct", "union"}:
            return self.struct_layout(typ)[1]
        # pointers, long, double, functions, and other scalar slots
        return 8

    def is_small_aggregate(self, typ: Type | None) -> bool:
        typ = self.resolve_type(typ)
        return (typ is not None and typ.kind in {"struct", "union"} and
                0 < self.type_size(typ) <= 16)

    def collect_locals(self, function: FunctionDef) -> tuple[dict[str, int], dict[str, Type], int, dict[str, ObjectSymbol]]:
        from .parser import decl_name
        slots: dict[str, int] = {}
        types: dict[str, Type] = {}
        static_symbols: dict[str, ObjectSymbol] = {}
        self.current_symbol_slots: dict[int, int] = {}
        self.current_symbol_types: dict[int, Type] = {}
        self.current_symbol_static: dict[int, ObjectSymbol] = {}
        self.current_external_objects: dict[int, ObjectSymbol] = {}
        self.current_reference_params: set[int] = set()
        self.current_vla_symbols = set()
        self.current_vla_names = set()
        self.current_vla_size_slots = {}
        self.current_vla_size_names = {}
        self.current_vla_suffix_slots = {}
        self.current_vla_suffix_names = {}
        self.current_static_symbols_by_name = {}
        offset = 0

        def add(name: str | None, typ: Type | None, node=None, aggregate: bool = False) -> None:
            nonlocal offset
            if not name:
                return
            if not self.scalar_type(typ, node, allow_aggregate=aggregate):
                self.error("native backend currently supports scalar parameters and aggregate locals only", node)
            typ = self.resolve_type(typ)
            aggregate = typ is not None and typ.kind in {"struct", "union", "array"}
            vla = self.is_vla_type(typ)
            alignment = self.type_alignment(typ) if aggregate or typ.alignment is not None else 8
            if aggregate or typ.alignment is not None:
                alignment = max(8, alignment)
            offset = self.align(offset, alignment)
            symbol = getattr(node, "symbol", None)
            key = id(symbol) if symbol is not None else id(node)
            self.current_symbol_slots[key] = offset
            self.current_symbol_types[key] = typ
            slots[name] = offset
            types[name] = typ
            if vla:
                suffix_count = self.vla_dimensions(typ) + 1
                suffix_slots = [offset + 16 + index * 8 for index in range(suffix_count)]
                self.current_vla_symbols.add(key)
                self.current_vla_names.add(name)
                self.current_vla_size_slots[key] = offset + 8
                self.current_vla_size_names[name] = offset + 8
                self.current_vla_suffix_slots[key] = suffix_slots
                self.current_vla_suffix_names[name] = suffix_slots
                offset += 16 + suffix_count * 8
            else:
                offset += self.type_size(typ) if aggregate else 8

        for param in function.params:
            add(param.name, param.type, param, aggregate=True)
            param_symbol = getattr(param, "symbol", None)
            param_key = id(param_symbol) if param_symbol is not None else id(param)
            if self.resolve_type(param.type).kind in {"struct", "union"} and self.type_size(param.type) > 16:
                self.current_reference_params.add(param_key)

        def add_static(name: str | None, typ: Type | None, declaration: Declaration,
                       initializer=None, node=None) -> None:
            if not name:
                return
            typ = self.resolve_type(typ)
            size = self.type_size(typ)
            alignment = self.type_alignment(typ)
            self.data_alignment = max(self.data_alignment, alignment)
            data_offset = self.align(len(self.data), alignment)
            self.data.extend(b"\0" * (data_offset - len(self.data)))
            self.data.extend(b"\0" * size)
            self.data.extend(b"\0" * ((-size) % 8))
            symbol = ObjectSymbol(f"_{function.name}_{name}_{self.translation_id}_{len(self.data_symbols)}", data_offset,
                                  external=True, data=True)
            self.data_symbols.append(symbol)
            static_symbols[name] = symbol
            self.current_static_symbols_by_name[name] = symbol
            types[name] = typ
            symbol = getattr(node, "symbol", None)
            key = id(symbol) if symbol is not None else id(node)
            self.current_symbol_static[key] = static_symbols[name]
            self.current_symbol_types[key] = typ
            if initializer is not None:
                self.initialize_data_child(typ, initializer, data_offset)

        def walk_expression(expression: Expr) -> None:
            if expression.kind == "stmt_expr":
                for child in expression.children:
                    if isinstance(child, Declaration):
                        walk_declaration(child)
                    elif isinstance(child, Stmt):
                        walk_statement(child)
                    else:
                        walk_expression(child)
                return
            for child in expression.children:
                walk_expression(child)

        def walk_statement(statement: Stmt) -> None:
            for child in statement.children:
                if isinstance(child, Expr):
                    walk_expression(child)
            if statement.kind == "block":
                for child in statement.children:
                    if isinstance(child, Declaration):
                        walk_declaration(child)
                    else:
                        walk_statement(child)
            elif statement.kind == "for":
                init = statement.children[0]
                if isinstance(init, Declaration):
                    walk_declaration(init)
                walk_statement(statement.children[3])
            elif statement.kind in {"if", "while"}:
                walk_statement(statement.children[1])
                if len(statement.children) > 2:
                    walk_statement(statement.children[2])
            elif statement.kind == "do":
                walk_statement(statement.children[0])
            elif statement.kind == "switch":
                walk_statement(statement.children[1])
            elif statement.kind in {"case", "default", "label"}:
                if statement.children:
                    walk_statement(statement.children[-1])

        def walk_declaration(declaration: Declaration) -> None:
            if "typedef" in declaration.spec.storage:
                return
            if "extern" in declaration.spec.storage:
                for declarator in declaration.declarators:
                    if declarator.resolved_type is not None and declarator.resolved_type.kind == "function":
                        continue
                    name = decl_name(declarator)
                    symbol = getattr(declarator, "symbol", None)
                    if name and symbol is not None:
                        object_symbol = self.global_symbols.get(name)
                        if object_symbol is None:
                            object_symbol = ObjectSymbol(name if name.startswith("_") else "_" + name, 0, external=True, undefined=True, data=True)
                            self.data_symbols.append(object_symbol)
                            self.global_symbols[name] = object_symbol
                        self.global_types[name] = declarator.resolved_type
                        self.current_external_objects[id(symbol)] = object_symbol
                return
            for declarator, initializer in zip(declaration.declarators, declaration.initializers):
                name = decl_name(declarator)
                if initializer is not None:
                    if initializer.value is not None:
                        walk_expression(initializer.value)
                    for child in initializer.children:
                        if child.value is not None:
                            walk_expression(child.value)
                if declarator.resolved_type is not None and declarator.resolved_type.kind == "function":
                    continue
                declarator.resolved_type = self.infer_array_size(declarator.resolved_type, initializer)
                if "static" in declaration.spec.storage:
                    add_static(name, declarator.resolved_type, declaration, initializer, declarator)
                else:
                    add(name, declarator.resolved_type, declarator, aggregate=True)

        walk_statement(function.body)
        return slots, types, offset, static_symbols

    def write_data_scalar(self, offset: int, typ: Type, value) -> None:
        typ = self.resolve_type(typ)
        size = self.type_size(typ)
        if self.is_float_type(typ):
            data = struct.pack("<f", float(value))
        elif self.is_double_type(typ):
            if not isinstance(value, float):
                value = float(value)
            data = struct.pack("<d", value)
        else:
            number = int(value)
            if typ.signed is True:
                data = number.to_bytes(size, "little", signed=True)
            else:
                data = (number & ((1 << (size * 8)) - 1)).to_bytes(size, "little", signed=False)
        self.data[offset:offset + size] = data

    def is_string_array(self, typ: Type | None, value: Expr) -> bool:
        typ = self.resolve_type(typ)
        expression = value if isinstance(value, Expr) else value.value
        if typ is None or typ.kind != "array" or typ.element is None or expression is None or expression.kind != "string":
            return False
        text = expression.value.lstrip()
        if text.startswith(("L\"", "u\"", "U\"")):
            return self.is_integer_type(typ.element)
        return typ.element.kind in {"char", "bool"}

    def initializer_path(self, typ: Type, path) -> tuple[int, Type, tuple | None]:
        typ = self.resolve_type(typ)
        offset = 0
        bitfield = None
        for component_index, (kind, value) in enumerate(path):
            typ = self.resolve_type(typ)
            if typ is None:
                self.error("invalid native initializer path")
            if kind == "index":
                if typ.kind != "array":
                    self.error("array designator requires an array type")
                element = self.resolve_type(typ.element)
                offset += value * self.type_size(element)
                typ = element
                continue
            if typ.kind not in {"struct", "union"} or not typ.fields or value >= len(typ.fields):
                self.error("invalid field in native initializer path")
            entries = self.struct_layout(typ)[0]
            field, field_offset, bit_offset, width = entries[value]
            offset += field_offset
            typ = self.resolve_type(field.type)
            if width is not None:
                if component_index != len(path) - 1:
                    self.error("bitfield cannot contain a nested initializer")
                bitfield = (offset, bit_offset or 0, width, typ)
        return offset, self.resolve_type(typ), bitfield

    def initialize_data_flat(self, typ: Type, init: Init, base: int, plan) -> None:
        for path, original in plan["ops"]:
            offset, target, bitfield = self.initializer_path(typ, path)
            child = Init(value=original.value, children=original.children,
                         line=original.line, column=original.column)
            if bitfield is not None:
                unit_offset, bit_offset, width, field_type = bitfield
                value_node = child.value
                if value_node is None and child.children:
                    value_node = child.children[0].value
                value = self.native_integer(value_node) if value_node is not None else None
                if value is None and value_node is not None:
                    floating = self.native_float(value_node)
                    value = int(floating) if floating is not None else None
                if value is not None:
                    self.write_data_bitfield(base + unit_offset, bit_offset, width,
                                             self.type_size(field_type), value)
            elif child.value is not None or child.children:
                self.initialize_data_child(target, child, base + offset)

    def data_address(self, expression: Expr) -> tuple[str, int] | None:
        """Resolve a static symbol plus a constant byte offset, if possible."""
        if expression.kind == "name":
            name = expression.value
            symbol = expression.extra.get("symbol")
            static_symbol = self.current_symbol_static.get(id(symbol)) if symbol is not None else None
            if static_symbol is None and symbol is None:
                static_symbol = self.current_static_symbols_by_name.get(name)
            if static_symbol is not None:
                return static_symbol.name, 0
            object_symbol = self.global_symbols.get(name)
            if object_symbol is not None:
                return object_symbol.name, 0
            if (symbol is not None and symbol.kind == "function") or \
                    name in self.functions or name in self.external_declarations:
                return "_" + name, 0
            return None
        if expression.kind == "subscript":
            base, index = expression.children
            index_value = self.native_integer(index)
            if index_value is None:
                return None
            base_type = self.resolve_type(base.extra.get("type") or
                                          self.global_types.get(base.value))
            if base_type is None or base_type.kind != "array":
                return None
            base_address = self.data_address(base)
            if base_address is None:
                return None
            symbol, offset = base_address
            return symbol, offset + index_value * self.type_size(base_type.element)
        if expression.kind == "member" and not expression.extra.get("arrow"):
            base = expression.children[0]
            base_type = self.resolve_type(base.extra.get("type") or
                                          self.global_types.get(base.value))
            if base_type is None or base_type.kind not in {"struct", "union"}:
                return None
            base_address = self.data_address(base)
            if base_address is None:
                return None
            field_offset, _ = self.field_info(base_type, expression.value)
            symbol, offset = base_address
            return symbol, offset + field_offset
        if expression.kind == "binary" and expression.value in {"+", "-"}:
            left, right = expression.children
            left_address = self.data_address(left)
            if left_address is not None:
                index = self.native_integer(right)
                element = self.pointer_element(left)
                if index is not None and element is not None:
                    symbol, offset = left_address
                    delta = index * self.type_size(element)
                    return symbol, offset + delta if expression.value == "+" else offset - delta
            if expression.value == "+":
                right_address = self.data_address(right)
                if right_address is not None:
                    index = self.native_integer(left)
                    element = self.pointer_element(right)
                    if index is not None and element is not None:
                        symbol, offset = right_address
                        return symbol, offset + index * self.type_size(element)
        return None

    def initialize_data_child(self, typ: Type, child, base: int) -> None:
        plan = getattr(child, "extra", {}).get("flat_initializer")
        if plan is not None:
            self.initialize_data_flat(typ, child, base, plan)
            return
        typ = self.resolve_type(typ)
        if self.is_int128_type(typ):
            value_child = child
            while value_child.value is None and value_child.children:
                value_child = value_child.children[0]
            value = value_child.value
            if value is not None:
                number = self.native_integer(value)
                if number is None:
                    floating = self.native_float(value)
                    if floating is not None:
                        number = int(floating)
                if number is not None:
                    self.write_data_scalar(base, typ, number)
            return
        if child.children:
            if typ.kind in {"struct", "union", "array"}:
                self.initialize_data_aggregate(typ, child, base)
            elif child.children:
                self.initialize_data_child(typ, child.children[0], base)
            return
        if child.value is None:
            return
        value = child.value
        if value.kind == "cast" and value.children:
            # Constant casts do not change the storage represented by the
            # initializer (notably (u_char *)"text" in nginx command tables).
            self.initialize_data_child(typ, Init(value=value.children[0],
                                                line=child.line, column=child.column), base)
            return
        if value.kind == "binary":
            address = self.data_address(value)
            target_type = self.resolve_type(typ)
            if address is not None and target_type is not None and target_type.kind in {"pointer", "array", "function"}:
                symbol, offset = address
                if offset:
                    self.data[base:base + 8] = offset.to_bytes(8, "little")
                self.data_relocations.append(ObjectRelocation(base, symbol,
                                                              "unsigned", "data"))
                return
        if value.kind == "unary" and value.value == "&":
            address = self.data_address(value.children[0])
            if address is not None:
                symbol, offset = address
                if offset:
                    self.data[base:base + 8] = offset.to_bytes(8, "little")
                self.data_relocations.append(ObjectRelocation(base, symbol,
                                                              "unsigned", "data"))
                return
        if value.kind == "name":
            symbol = value.extra.get("symbol")
            target_type = self.resolve_type(typ)
            address_valued = target_type is not None and target_type.kind in {"pointer", "array", "function"}
            static_symbol = self.current_symbol_static.get(id(symbol)) if symbol is not None else None
            if static_symbol is None and symbol is None:
                static_symbol = self.current_static_symbols_by_name.get(value.value)
            if address_valued and static_symbol is not None:
                self.data_relocations.append(ObjectRelocation(base, static_symbol.name,
                                                              "unsigned", "data"))
                return
            object_symbol = self.global_symbols.get(value.value)
            if address_valued and object_symbol is not None:
                self.data_relocations.append(ObjectRelocation(base, object_symbol.name,
                                                              "unsigned", "data"))
                return
            if address_valued and ((symbol is not None and symbol.kind == "function") or
                                   value.value in self.functions or value.value in self.external_declarations):
                self.data_relocations.append(ObjectRelocation(base, "_" + value.value,
                                                              "unsigned", "data"))
                return
        if self.is_string_array(typ, value):
            data = self.decode_string(value)
            self.data[base:base + len(data)] = data
            return
        if value.kind == "string":
            string_symbol = self.emit_string(value)
            self.data_relocations.append(ObjectRelocation(base, string_symbol.name,
                                                          "unsigned", "data"))
            return
        if self.is_floating_type(typ):
            number = self.native_float(value)
            if number is not None:
                self.write_data_scalar(base, typ, number)
                return
        number = self.native_integer(value)
        if number is None and self.is_integer_type(typ):
            floating = self.native_float(value)
            if floating is not None:
                number = int(floating)
        if number is not None:
            self.write_data_scalar(base, typ, number)

    def write_data_bitfield(self, offset: int, bit_offset: int, width: int,
                            unit_size: int, value: int) -> None:
        unit = int.from_bytes(self.data[offset:offset + unit_size], "little")
        value_mask = (1 << width) - 1 if width < 64 else (1 << 64) - 1
        field_mask = value_mask << bit_offset
        unit_mask = (1 << (unit_size * 8)) - 1
        unit = (unit & (unit_mask & ~field_mask)) | ((value & value_mask) << bit_offset)
        self.data[offset:offset + unit_size] = unit.to_bytes(unit_size, "little")

    def initialize_data_designated(self, typ: Type, designators, child, base: int) -> None:
        if not designators:
            self.initialize_data_child(typ, child, base)
            return
        typ = self.resolve_type(typ)
        kind, value = designators[0]
        if kind == "index":
            if typ is None or typ.kind != "array":
                self.error("array designator requires an array type", child)
            index = self.native_integer(value)
            if index is None:
                self.error("native array designator must be constant", child)
            self.initialize_data_designated(typ.element, designators[1:], child,
                                            base + index * self.type_size(typ.element))
            return
        if kind == "field":
            if typ is None or typ.kind not in {"struct", "union"}:
                self.error("field designator requires a struct or union", child)
            field = next((item for item in typ.fields or [] if item.name == value), None)
            if field is None:
                self.error(f"unknown initializer field '{value}'", child)
            offset, _ = self.field_info(typ, field.name)
            self.initialize_data_designated(field.type, designators[1:], child, base + offset)
            return
        self.error("unsupported initializer designator", child)

    def initialize_data_aggregate(self, typ: Type, init, base: int) -> None:
        typ = self.resolve_type(typ)
        if typ.kind == "array":
            element = typ.element
            if len(init.children) == 1 and self.is_string_array(typ, init.children[0]):
                self.initialize_data_child(typ, init.children[0], base)
                return
            for index, child in enumerate(init.children):
                if child.designators:
                    self.initialize_data_designated(typ, child.designators, child, base)
                else:
                    self.initialize_data_child(element, child, base + index * self.type_size(element))
            return
        if typ.kind in {"struct", "union"}:
            fields = typ.fields or []
            for index, child in enumerate(init.children):
                if child.designators:
                    self.initialize_data_designated(typ, child.designators, child, base)
                    continue
                field = fields[index] if index < len(fields) else None
                if child.designators:
                    designator, name = child.designators[0]
                    if designator == "field":
                        field = next((item for item in fields if item.name == name), None)
                if field is None:
                    continue
                bitfield = self.bitfield_info(typ, field.name)
                if bitfield is not None:
                    offset, bit_offset, width, field_type = bitfield
                    value_node = child.value
                    if value_node is None and child.children:
                        value_node = child.children[0].value
                    value = self.native_integer(value_node) if value_node is not None else None
                    if value is not None:
                        self.write_data_bitfield(base + offset, bit_offset, width,
                                                 self.type_size(field_type), value)
                    continue
                offset, field_type = self.field_info(typ, field.name)
                self.initialize_data_child(field_type, child, base + offset)

    def infer_array_size(self, typ: Type | None, initializer) -> Type | None:
        typ = self.resolve_type(typ)
        if typ is None:
            return None
        typ = typ.copy()
        if typ.kind == "array":
            if typ.length is None and initializer is not None and initializer.children:
                typ.length = Expr("constant", str(len(initializer.children)))
            if typ.length is None and initializer is not None and initializer.value is not None and \
                    initializer.value.kind == "string" and typ.element and typ.element.kind in {"char", "bool"}:
                typ.length = Expr("constant", str(len(self.decode_string(initializer.value))))
            if initializer is not None:
                for child in initializer.children:
                    self.infer_array_size(typ.element, child)
        elif typ.kind in {"struct", "union"} and initializer is not None:
            fields = typ.fields or []
            for index, child in enumerate(initializer.children):
                field = fields[index] if index < len(fields) else None
                if child.designators and child.designators[0][0] == "field":
                    name = child.designators[0][1]
                    field = next((item for item in fields if item.name == name), None)
                if field is not None:
                    self.infer_array_size(field.type, child)
        return typ

    def declare_global(self, declaration: Declaration) -> bool:
        from .parser import decl_name
        if "typedef" in declaration.spec.storage:
            return True
        if not declaration.declarators:
            return True
        for declarator, initializer in zip(declaration.declarators, declaration.initializers):
            name = decl_name(declarator)
            typ = self.resolve_type(declarator.resolved_type)
            if typ is not None and typ.kind == "function":
                if name:
                    self.external_declarations.add(name)
                continue
            typ = self.infer_array_size(typ, initializer)
            declarator.resolved_type = typ
            if declarator.symbol is not None:
                declarator.symbol.type = typ
            if not name:
                continue
            if "extern" in declaration.spec.storage:
                existing = self.global_symbols.get(name)
                if existing is None:
                    symbol = ObjectSymbol("_" + name, 0, external=True, undefined=True, data=True)
                    self.data_symbols.append(symbol)
                    self.global_symbols[name] = symbol
                self.global_types[name] = typ
                continue
            existing = self.global_symbols.get(name)
            if existing is not None and not existing.undefined:
                # A tentative definition may be followed by an initialized
                # definition of the same object.  Reuse its storage instead of
                # emitting a duplicate Mach-O symbol and data allocation.
                self.global_types[name] = typ
                if initializer is not None:
                    self.initialize_data_child(typ, initializer, existing.offset)
                continue
            size = self.type_size(typ)
            alignment = self.type_alignment(typ)
            self.data_alignment = max(self.data_alignment, alignment)
            offset = self.align(len(self.data), alignment)
            self.data.extend(b"\0" * (offset - len(self.data)))
            self.data.extend(b"\0" * size)
            self.data.extend(b"\0" * ((-size) % 8))
            symbol_name = "_" + name if "static" not in declaration.spec.storage else f"_{self.translation_id}_{name}"
            existing = self.global_symbols.get(name)
            if existing is not None and existing.undefined:
                existing.offset = offset
                existing.undefined = False
                existing.external = True
                existing.data = True
                symbol = existing
            else:
                symbol = ObjectSymbol(symbol_name, offset, external=True, data=True)
                self.data_symbols.append(symbol)
            self.global_symbols[name] = symbol
            self.global_types[name] = typ
            if initializer is not None:
                self.initialize_data_child(typ, initializer, offset)
        return True

    def compile(self, include_start: bool = False) -> bytes:
        if self.program.includes:
            # System declarations are supplied by the checker's built-in header
            # environment; the native backend emits references to their symbols.
            pass
        function_defs = {external.name: external for external in self.program.externals
                         if isinstance(external, FunctionDef)}
        static_inline = {name for name, function in function_defs.items()
                         if "static" in function.spec.storage and "inline" in function.spec.storage}
        references: dict[str, set[str]] = {}

        def collect_references(node, result: set[str]) -> None:
            if isinstance(node, Expr):
                if node.kind == "name":
                    result.add(node.value)
                for child in node.children:
                    collect_references(child, result)
                initializer = node.extra.get("initializer")
                if initializer is not None:
                    collect_references(initializer, result)
            elif isinstance(node, Stmt):
                for child in node.children:
                    collect_references(child, result)
            elif isinstance(node, Declaration):
                for initializer in node.initializers:
                    collect_references(initializer, result)
            elif isinstance(node, Init):
                collect_references(node.value, result)
                for child in node.children:
                    collect_references(child, result)

        referenced: set[str] = set()
        for external in self.program.externals:
            if isinstance(external, FunctionDef) and external.name not in static_inline:
                collect_references(external.body, referenced)
            elif isinstance(external, Declaration):
                for initializer in external.initializers:
                    collect_references(initializer, referenced)
        for name, function in function_defs.items():
            refs: set[str] = set()
            collect_references(function.body, refs)
            references[name] = refs
        # Inline functions referenced only by other unused inline functions are
        # dead too.  Start with externally emitted functions and data, then
        # follow references through the static-inline graph.
        changed = True
        while changed:
            changed = False
            for name in static_inline & referenced:
                for ref in references[name]:
                    if ref not in referenced:
                        referenced.add(ref)
                        changed = True
        for external in self.program.externals:
            if isinstance(external, Stmt) and external.kind == "static_assert":
                continue
            if isinstance(external, FunctionDef):
                if external.name not in static_inline or external.name in referenced:
                    self.functions[external.name] = external
                continue
            if isinstance(external, Declaration):
                from .parser import decl_name
                if external.declarators and all(declarator.resolved_type and declarator.resolved_type.kind == "function"
                       for declarator in external.declarators):
                    for declarator in external.declarators:
                        self.external_declarations.add(decl_name(declarator) or "")
                    continue
                if self.declare_global(external):
                    continue
            self.error("native backend currently requires function definitions and prototypes only", external)
        if self.checker is not None:
            for name in ("atomic_thread_fence", "atomic_signal_fence",
                         "__atomic_thread_fence", "__atomic_signal_fence"):
                if name in self.checker.scopes[0] and name not in self.functions:
                    self.atomic_stub_names.add(name)
        if self.checker is not None:
            stream_symbols = {"stdin": "__stdinp", "stdout": "__stdoutp", "stderr": "__stderrp"}
            builtin_variables = {
                "optarg": "optarg", "optind": "optind", "opterr": "opterr",
                "optopt": "optopt", "tzname": "tzname", "environ": "environ",
                "timezone": "timezone", "daylight": "daylight",
                "in6addr_any": "in6addr_any", "in6addr_loopback": "in6addr_loopback",
            }
            for name, symbol in self.checker.scopes[0].items():
                if name in stream_symbols and name not in self.global_symbols:
                    stream_symbol = ObjectSymbol("_" + stream_symbols[name], 0,
                                                 external=True, undefined=True, data=True)
                    self.data_symbols.append(stream_symbol)
                    self.global_symbols[name] = stream_symbol
                    self.global_types[name] = symbol.type
                elif name in builtin_variables and name not in self.global_symbols:
                    variable_symbol = ObjectSymbol("_" + builtin_variables[name], 0,
                                                   external=True, undefined=True, data=True)
                    self.data_symbols.append(variable_symbol)
                    self.global_symbols[name] = variable_symbol
                    self.global_types[name] = symbol.type
                elif symbol.kind == "function" and name not in self.functions:
                    self.external_declarations.add(name)
        if include_start and "main" not in self.functions:
            self.error("linking an executable requires a main function")

        if include_start:
            self.builder.label("start")
            self.builder.branch("bl", "func_main")
            self.builder.branch("bl_ext", "_exit")
            self.builder.emit(0xD65F03C0)  # ret if exit unexpectedly returns

        return_types = [function.return_type for function in self.functions.values()]
        if self.checker is not None:
            return_types.extend(symbol.type.return_type for symbol in self.checker.scopes[0].values()
                                if symbol.kind == "function")
        for typ in return_types:
            try:
                resolved = self.resolve_type(typ)
                if resolved is not None and resolved.kind in {"struct", "union"}:
                    self.max_aggregate_return_size = max(self.max_aggregate_return_size,
                                                         self.type_size(resolved))
                    self.max_aggregate_return_alignment = max(self.max_aggregate_return_alignment,
                                                              self.type_alignment(resolved))
            except CompileError:
                pass

        for function in self.functions.values():
            self.emit_function(function)
        if self.measure_temp:
            # The probe only needs allocation high-water marks.  Its frame
            # layout and emitted instructions are deliberately discarded.
            return b""
        for name in sorted(self.atomic_stub_names):
            self.builder.label("func_" + name)
            self.builder.emit(0xD65F03C0)  # ret
        code, offsets = self.builder.build()
        symbols = []
        if include_start:
            symbols.append(ObjectSymbol("_start", offsets["start"], external=True))
        for function in self.functions.values():
            symbols.append(ObjectSymbol(
                "_" + function.name, offsets["func_" + function.name],
                external="static" not in function.spec.storage,
            ))
            symbols.append(ObjectSymbol(
                "func_" + function.name, offsets["func_" + function.name],
                external=False,
            ))
        for name in sorted(self.atomic_stub_names):
            symbols.append(ObjectSymbol(
                "func_" + name, offsets["func_" + name], external=False,
            ))
        return MachOObject(code, symbols, self.builder.relocations,
                           data=bytes(self.data), data_symbols=self.data_symbols,
                           data_relocations=self.data_relocations,
                           data_alignment=self.data_alignment).write()

    def parameter_stack_bytes(self, function: FunctionDef) -> int:
        integer_argument = 0
        double_argument = 0
        stack_bytes = 0
        for param in function.params:
            param_type = self.resolve_type(param.type)
            if self.is_small_aggregate(param_type):
                aggregate_size = self.type_size(param_type)
                registers_needed = (aggregate_size + 7) // 8
                if integer_argument + registers_needed <= 8:
                    integer_argument += registers_needed
                else:
                    stack_bytes += self.align(aggregate_size, 8)
                continue
            if self.is_floating_type(param_type):
                if double_argument < 8:
                    double_argument += 1
                else:
                    stack_bytes += 8
            else:
                if integer_argument < 8:
                    integer_argument += 1
                else:
                    stack_bytes += 8
        return stack_bytes

    def function_temp_capacity(self, function: FunctionDef) -> int:
        if function.name in self.temp_capacities:
            return self.temp_capacities[function.name]
        nodes = 0
        call_arguments = 0
        compound_literals = 0

        def walk(node) -> None:
            nonlocal nodes, call_arguments, compound_literals
            if isinstance(node, Expr):
                nodes += 1
                if node.kind == "call":
                    call_arguments += max(0, len(node.children) - 1)
                elif node.kind == "compound_literal":
                    compound_literals += 1
                for child in node.children:
                    walk(child)
                initializer = node.extra.get("initializer")
                if initializer is not None:
                    walk(initializer)
            elif isinstance(node, Stmt):
                for child in node.children:
                    walk(child)
            elif isinstance(node, Declaration):
                for initializer in node.initializers:
                    walk(initializer)
            elif isinstance(node, Init):
                walk(node.value)
                for child in node.children:
                    walk(child)

        walk(function.body)
        # A call retains its complete outgoing argument area while evaluating
        # nested arguments.  Other expression forms can retain a few slots as
        # well.  Bound the total by the AST size and all call arguments rather
        # than underestimating nested expression depth.
        return max(32, nodes * 4 + call_arguments * 2 + compound_literals + 32)

    def emit_function(self, function: FunctionDef) -> None:
        slots, local_types, local_bytes, static_symbols = self.collect_locals(function)
        temp_capacity = self.function_temp_capacity(function)
        use_fp = bool(self.current_vla_symbols)
        self.frame_reg = FP if use_fp else SP
        function_type = self.resolve_type(function.declarator.resolved_type)
        function_return_type = self.resolve_type(function_type.return_type if function_type is not None else function.return_type)
        large_return = (function_return_type is not None and function_return_type.kind in {"struct", "union"} and
                        self.type_size(function_return_type) > 16)
        variadic = function_type is not None and function_type.variadic
        stack_bytes = self.parameter_stack_bytes(function)
        va_entry_slot = None
        if variadic or stack_bytes:
            # Save the incoming SP for stack parameters and for va_start.
            va_entry_slot = self.align(local_bytes, 8)
            local_bytes = va_entry_slot + 8
        stack_alignment = 16
        for typ in list(local_types.values()) + [function_return_type]:
            if typ is not None:
                stack_alignment = max(stack_alignment, self.type_alignment(typ))
        stack_alignment = max(stack_alignment, self.max_aggregate_return_alignment)
        dynamic_frame = stack_alignment > 16
        original_sp_slot = None
        original_fp_slot = None
        if use_fp:
            if va_entry_slot is not None:
                original_sp_slot = va_entry_slot
            else:
                original_sp_slot = self.align(local_bytes, 8)
                local_bytes = original_sp_slot + 8
            original_fp_slot = self.align(local_bytes, 8)
            local_bytes = original_fp_slot + 8
        elif dynamic_frame:
            if va_entry_slot is not None:
                original_sp_slot = va_entry_slot
            else:
                original_sp_slot = self.align(local_bytes, 8)
                local_bytes = original_sp_slot + 8
        # Small aggregate returns use a stable per-function memory slot so an
        # address remains valid while the caller copies the returned value.
        aggregate_return_slot = self.align(local_bytes, max(8, self.max_aggregate_return_alignment))
        local_bytes = aggregate_return_slot + self.max_aggregate_return_size
        hidden_ptr_slot = None
        if large_return:
            hidden_ptr_slot = self.align(local_bytes, 8)
            local_bytes = hidden_ptr_slot + 8
        # Locals, temporary expression storage, saved LR, and alignment.
        if dynamic_frame:
            lr_slot = self.align(local_bytes + temp_capacity * 8, 8)
            required = lr_slot + 16
            frame_size = self.align(required, stack_alignment) + stack_alignment
        else:
            lr_slot = None
            frame_size = self.align(local_bytes + temp_capacity * 8 + 16, 16)
            lr_slot = frame_size - 8
        context = FunctionContext(self, function, slots, frame_size,
                                  types=local_types, local_bytes=local_bytes,
                                  static_symbols=static_symbols,
                                  temp_capacity=temp_capacity)
        context.external_objects = self.current_external_objects
        context.va_entry_slot = va_entry_slot
        context.aggregate_return_slot = aggregate_return_slot
        context.hidden_ptr_slot = hidden_ptr_slot
        context.original_sp_slot = original_sp_slot
        context.original_fp_slot = original_fp_slot
        context.use_fp = use_fp
        context.lr_slot = lr_slot
        context.dynamic_frame = dynamic_frame
        context.symbol_slots = self.current_symbol_slots
        context.symbol_types = self.current_symbol_types
        context.symbol_static = self.current_symbol_static
        context.external_objects = self.current_external_objects
        context.reference_params = self.current_reference_params
        self.builder.label("func_" + function.name)
        if use_fp:
            # Keep the entry SP and caller FP in registers while establishing
            # a stable FP for fixed frame slots.  VLAs may move SP repeatedly.
            self.builder.emit(add_imm(9, SP, 0))
            self.builder.emit(add_imm(10, FP, 0))
            self.emit_stack_sub(frame_size)
            if dynamic_frame:
                self.builder.emit_many(load_immediate(11, ~(stack_alignment - 1)))
                self.builder.emit(add_imm(12, SP, 0))
                self.builder.emit(and_reg(12, 12, 11))
                self.builder.emit(add_imm(SP, 12, 0))
            self.builder.emit(add_imm(FP, SP, 0))
            self.builder.emit(str_reg(9, FP, original_sp_slot))
            self.builder.emit(str_reg(10, FP, original_fp_slot))
            self.builder.emit(str_reg(LR, FP, lr_slot))
            if va_entry_slot is not None and va_entry_slot != original_sp_slot:
                self.builder.emit(str_reg(9, FP, va_entry_slot))
        elif dynamic_frame:
            # Preserve the incoming SP, allocate the frame, then round SP down
            # to the required alignment.  x10 retains the original value while
            # x9/x11 are used for the alignment operation.
            self.builder.emit(add_imm(10, SP, 0))
            self.emit_stack_sub(frame_size)
            self.builder.emit_many(load_immediate(11, ~(stack_alignment - 1)))
            self.builder.emit(add_imm(9, SP, 0))
            self.builder.emit(and_reg(9, 9, 11))
            self.builder.emit(add_imm(SP, 9, 0))
            self.builder.emit(str_reg(10, SP, original_sp_slot))
            self.builder.emit(str_reg(LR, SP, lr_slot))
        else:
            if va_entry_slot is not None:
                # MOV cannot encode SP as its source register; use ADD for the
                # entry-stack pointer saved for stack parameters and va_start.
                self.builder.emit(add_imm(9, SP, 0))
            self.emit_stack_sub(frame_size)
            self.builder.emit(str_reg(LR, SP, frame_size - 8))
            if va_entry_slot is not None:
                self.builder.emit(str_reg(9, SP, va_entry_slot))
        if hidden_ptr_slot is not None:
            self.builder.emit(str_reg(8, self.frame_reg, hidden_ptr_slot))
        if use_fp and va_entry_slot is not None:
            self.builder.emit(ldr(9, FP, va_entry_slot))
        integer_argument = 0
        double_argument = 0
        stack_offset = 0
        for param in function.params:
            param_type = self.resolve_type(param.type)
            param_symbol = getattr(param, "symbol", None)
            param_key = id(param_symbol) if param_symbol is not None else id(param)
            param_slot = (context.symbol_slots.get(param_key, slots[param.name])
                          if param.name else None)
            if self.is_small_aggregate(param_type):
                aggregate_size = self.type_size(param_type)
                registers_needed = (aggregate_size + 7) // 8
                if integer_argument + registers_needed <= 8:
                    for chunk in range(registers_needed):
                        if param.name:
                            self.builder.emit(str_reg(integer_argument, self.frame_reg, param_slot + chunk * 8))
                        integer_argument += 1
                else:
                    if param.name:
                        for chunk in range(registers_needed):
                            self.builder.emit(ldr(15, 9, stack_offset + chunk * 8))
                            self.builder.emit(str_reg(15, self.frame_reg, param_slot + chunk * 8))
                    stack_offset += self.align(aggregate_size, 8)
                continue
            if self.is_float_type(param_type):
                if double_argument < 8:
                    if param.name:
                        self.builder.emit(fmov_w_from_s(15, double_argument))
                        self.builder.emit(store_w(15, self.frame_reg, param_slot))
                    double_argument += 1
                else:
                    if param.name:
                        self.builder.emit(load_w(15, 9, stack_offset))
                        self.builder.emit(store_w(15, self.frame_reg, param_slot))
                    stack_offset += 4
                continue
            if self.is_floating_type(param_type):
                if double_argument < 8:
                    if param.name:
                        self.builder.emit(fmov_x_from_d(15, double_argument))
                        self.builder.emit(str_reg(15, self.frame_reg, param_slot))
                    double_argument += 1
                else:
                    if param.name:
                        self.builder.emit(ldr(15, 9, stack_offset))
                        self.builder.emit(str_reg(15, self.frame_reg, param_slot))
                    stack_offset += 8
            else:
                if integer_argument < 8:
                    if param.name:
                        self.builder.emit(str_reg(integer_argument, self.frame_reg, param_slot))
                    integer_argument += 1
                else:
                    if param.name:
                        self.builder.emit(ldr(15, 9, stack_offset))
                        self.builder.emit(str_reg(15, self.frame_reg, param_slot))
                    stack_offset += 8
        context.va_stack_offset = stack_offset
        context.label_vla_slots = self.collect_vla_label_slots(function.body, context)
        self.emit_statement(context, function.body)
        # Falling off a non-void function is undefined C behavior; returning zero
        # is a deterministic backend choice for this subset.
        self.builder.emit_many(load_immediate(0, 0))
        return_type = self.resolve_type(function.return_type)
        if self.is_float_type(return_type):
            self.builder.emit(fmov_s_from_w(0, 0))
        if return_type is not None and return_type.kind in {"struct", "union"} and \
                0 < self.type_size(return_type) <= 16:
            self.builder.emit_many(load_immediate(1, 0))
        if return_type is not None and return_type.kind in {"struct", "union"} and self.type_size(return_type) > 16:
            self.builder.emit(ldr(0, self.frame_reg, context.hidden_ptr_slot))
        self.emit_epilogue(context)

    def emit_stack_sub(self, size: int) -> None:
        while size > 4095:
            self.builder.emit(sub_imm(SP, SP, 4095))
            size -= 4095
        if size:
            self.builder.emit(sub_imm(SP, SP, size))

    def emit_stack_add(self, size: int) -> None:
        while size > 4095:
            self.builder.emit(add_imm(SP, SP, 4095))
            size -= 4095
        if size:
            self.builder.emit(add_imm(SP, SP, size))

    def emit_epilogue(self, context: FunctionContext) -> None:
        if context.use_fp:
            self.builder.emit(ldr(LR, FP, context.lr_slot))
            self.builder.emit(ldr(9, FP, context.original_sp_slot))
            self.builder.emit(ldr(10, FP, context.original_fp_slot))
            self.builder.emit(add_imm(FP, 10, 0))
            self.builder.emit(add_imm(SP, 9, 0))
        elif context.dynamic_frame:
            self.builder.emit(ldr(LR, SP, context.lr_slot))
            self.builder.emit(ldr(9, SP, context.original_sp_slot))
            self.builder.emit(add_imm(SP, 9, 0))
        else:
            self.builder.emit(ldr(LR, SP, context.frame_size - 8))
            self.emit_stack_add(context.frame_size)
        self.builder.emit(0xD65F03C0)

    def collect_vla_label_slots(self, body: Stmt, context: FunctionContext) -> dict[str, set[int]]:
        """Record the VLA allocations live at each C label.

        This is a lexical prepass, so forward gotos have the same information as
        backward gotos.  The actual cleanup at a goto uses the allocations active
        in the current emission scope and subtracts those live at the target.
        """
        from .parser import decl_name
        result: dict[str, set[int]] = {}
        scopes: list[list[int]] = []

        def active() -> set[int]:
            return {slot for scope in scopes for slot in scope}

        def declaration(node: Declaration) -> None:
            if "typedef" in node.spec.storage or "static" in node.spec.storage:
                return
            for declarator in node.declarators:
                name = decl_name(declarator)
                symbol = getattr(declarator, "symbol", None)
                key = id(symbol) if symbol is not None else None
                slot = context.vla_size_slots.get(key, context.vla_size_names.get(name))
                if slot is not None:
                    scopes[-1].append(slot)

        def visit(node: Stmt) -> None:
            kind = node.kind
            if kind == "block":
                scopes.append([])
                for child in node.children:
                    if isinstance(child, Declaration):
                        declaration(child)
                    else:
                        visit(child)
                scopes.pop()
                return
            if kind == "label":
                result[node.extra["label"]] = active()
                if node.children:
                    visit(node.children[0])
                return
            if kind == "for":
                init, _, _, body = node.children
                if isinstance(init, Declaration):
                    scopes.append([])
                    declaration(init)
                    visit(body)
                    scopes.pop()
                else:
                    visit(body)
                return
            if kind in {"while", "do"}:
                visit(node.children[1] if kind == "while" else node.children[0])
                return
            if kind == "if":
                for child in node.children[1:]:
                    visit(child)
                return
            if kind == "switch":
                visit(node.children[1])
                return
            if kind in {"case", "default"} and node.children:
                child = node.children[1] if kind == "case" else node.children[0]
                if isinstance(child, Declaration):
                    declaration(child)
                elif isinstance(child, Stmt):
                    visit(child)

        visit(body)
        return result

    def emit_goto_cleanup(self, context: FunctionContext, label: str) -> None:
        target_slots = context.label_vla_slots.get(label, set())
        current_slots = [slot for scope in context.vla_blocks for slot in scope]
        cleanup = [slot for slot in current_slots if slot not in target_slots]
        self.emit_vla_cleanup(context, cleanup)

    def emit_truth(self, context: FunctionContext, expression: Expr) -> None:
        """Produce a scalar nonzero test, including for 128-bit integers."""
        if self.is_int128_type(expression.extra.get("type")):
            self.emit_expr(context, expression)
            b = self.builder
            b.emit(ldr(1, 0))
            b.emit(ldr(2, 0, 8))
            b.emit(or_reg(0, 1, 2))
        else:
            self.emit_expr(context, expression)

    def emit_statement(self, context: FunctionContext, statement: Stmt) -> None:
        kind = statement.kind
        b = self.builder
        if kind in {"empty", "static_assert"}:
            return
        if kind == "expr":
            self.emit_expr(context, statement.children[0])
            return
        if kind == "block":
            context.vla_blocks.append([])
            context.literal_blocks.append([])
            for child in statement.children:
                if isinstance(child, Declaration):
                    self.emit_declaration(context, child)
                else:
                    self.emit_statement(context, child)
            size_slots = context.vla_blocks.pop()
            self.emit_vla_cleanup(context, size_slots)
            literal_count = context.literal_blocks.pop()
            if literal_count:
                context.release_temp(sum(literal_count))
            return
        if kind == "return":
            return_type = self.resolve_type(context.function.return_type)
            if return_type is not None and return_type.kind in {"struct", "union"}:
                aggregate_size = self.type_size(return_type)
                if statement.children:
                    if aggregate_size <= 16:
                        # Allocate copy pointers before evaluating the value so
                        # nested aggregate expressions cannot reuse these slots.
                        temporary = context.alloc_temp(2)
                        self.emit_expr(context, statement.children[0])
                        # Copy through the reserved return slot.  It is always
                        # 16 bytes, so both eightbytes can be loaded without
                        # reading beyond a partial final aggregate object.
                        b.emit(str_reg(0, self.frame_reg, temporary + 8))
                        self.emit_address_offset(0, self.frame_reg,
                                                 context.aggregate_return_slot)
                        b.emit(str_reg(0, self.frame_reg, temporary))
                        self.emit_aggregate_copy(context, return_type,
                                                 temporary, temporary + 8)
                        b.emit(ldr(1, self.frame_reg,
                                   context.aggregate_return_slot + 8))
                        b.emit(ldr(0, self.frame_reg, context.aggregate_return_slot))
                        context.release_temp(2)
                    else:
                        self.emit_expr(context, statement.children[0])
                        b.emit(ldr(1, self.frame_reg, context.hidden_ptr_slot))
                        self.emit_aggregate_copy_registers(0, 1, aggregate_size)
                        b.emit(ldr(0, self.frame_reg, context.hidden_ptr_slot))
                else:
                    b.emit_many(load_immediate(0, 0))
                    if aggregate_size > 8:
                        b.emit_many(load_immediate(1, 0))
                    elif aggregate_size > 16:
                        b.emit(ldr(0, self.frame_reg, context.hidden_ptr_slot))
            elif statement.children:
                self.emit_expr(context, statement.children[0])
                if self.is_float_type(return_type):
                    self.emit_to_float(statement.children[0].extra.get("type"))
                    b.emit(fmov_s_from_w(0, 0))
                elif self.is_double_type(return_type):
                    self.emit_to_double(statement.children[0].extra.get("type"))
                    b.emit(fmov_d_from_x(0, 0))
                else:
                    self.emit_from_double(return_type,
                                          statement.children[0].extra.get("type"))
            if self.is_integer_type(return_type):
                self.normalize_integer(return_type)
            self.emit_vla_cleanup_to_depth(context, 0)
            self.emit_epilogue(context)
            return
        if kind == "if":
            otherwise = b.new_label("else")
            end = b.new_label("endif")
            self.emit_truth(context, statement.children[0])
            b.branch("cbz", otherwise, register=0)
            self.emit_statement(context, statement.children[1])
            if len(statement.children) > 2:
                b.branch("b", end)
                b.label(otherwise)
                self.emit_statement(context, statement.children[2])
            else:
                b.label(otherwise)
            b.label(end)
            return
        if kind == "while":
            start = b.new_label("while")
            end = b.new_label("endwhile")
            b.label(start)
            loop_depth = len(context.vla_blocks)
            context.continue_labels.append(start)
            context.break_labels.append(end)
            context.continue_depths.append(loop_depth)
            context.break_depths.append(loop_depth)
            self.emit_truth(context, statement.children[0])
            b.branch("cbz", end, register=0)
            self.emit_statement(context, statement.children[1])
            b.branch("b", start)
            b.label(end)
            context.continue_labels.pop()
            context.break_labels.pop()
            context.continue_depths.pop()
            context.break_depths.pop()
            return
        if kind == "do":
            start = b.new_label("do")
            continue_label = b.new_label("docontinue")
            end = b.new_label("enddo")
            b.label(start)
            loop_depth = len(context.vla_blocks)
            context.continue_labels.append(continue_label)
            context.break_labels.append(end)
            context.continue_depths.append(loop_depth)
            context.break_depths.append(loop_depth)
            self.emit_statement(context, statement.children[0])
            b.label(continue_label)
            self.emit_truth(context, statement.children[1])
            b.branch("cbnz", start, register=0)
            b.label(end)
            context.continue_labels.pop()
            context.break_labels.pop()
            context.continue_depths.pop()
            context.break_depths.pop()
            return
        if kind == "for":
            init, condition, increment, body = statement.children
            outer_depth = len(context.vla_blocks)
            for_scope = isinstance(init, Declaration)
            if for_scope:
                context.vla_blocks.append([])
                context.literal_blocks.append([])
            if isinstance(init, Declaration):
                self.emit_declaration(context, init)
            elif init is not None:
                self.emit_expr(context, init)
            loop_depth = len(context.vla_blocks)
            start = b.new_label("for")
            continue_label = b.new_label("forcontinue")
            end = b.new_label("endfor")
            b.label(start)
            context.continue_labels.append(continue_label)
            context.break_labels.append(end)
            context.continue_depths.append(loop_depth)
            context.break_depths.append(outer_depth)
            if condition is not None:
                self.emit_truth(context, condition)
                b.branch("cbz", end, register=0)
            self.emit_statement(context, body)
            b.label(continue_label)
            if increment is not None:
                self.emit_expr(context, increment)
            b.branch("b", start)
            b.label(end)
            context.continue_labels.pop()
            context.break_labels.pop()
            context.continue_depths.pop()
            context.break_depths.pop()
            if for_scope:
                size_slots = context.vla_blocks.pop()
                self.emit_vla_cleanup(context, size_slots)
                literal_count = context.literal_blocks.pop()
                if literal_count:
                    context.release_temp(sum(literal_count))
            return
        if kind == "break":
            if not context.break_labels:
                self.error("break outside a native loop", statement)
            self.emit_vla_cleanup_to_depth(context, context.break_depths[-1])
            b.branch("b", context.break_labels[-1])
            return
        if kind == "continue":
            if not context.continue_labels:
                self.error("continue outside a native loop", statement)
            self.emit_vla_cleanup_to_depth(context, context.continue_depths[-1])
            b.branch("b", context.continue_labels[-1])
            return
        if kind == "goto":
            self.emit_goto_cleanup(context, statement.extra["label"])
            b.branch("b", context.c_label(statement.extra["label"]))
            return
        if kind == "label":
            b.label(context.c_label(statement.extra["label"]))
            self.emit_statement(context, statement.children[0])
            return
        if kind == "switch":
            self.emit_switch(context, statement)
            return
        if kind in {"case", "default"}:
            if not context.switch_labels or id(statement) not in context.switch_labels[-1]:
                self.error("native switch label was not registered", statement)
            b.label(context.switch_labels[-1][id(statement)])
            child = statement.children[1] if kind == "case" else statement.children[0]
            self.emit_statement(context, child)
            return
        self.error(f"native backend does not yet support statement '{kind}'", statement)

    def emit_switch(self, context: FunctionContext, statement: Stmt) -> None:
        nodes: list[Stmt] = []

        def collect(node: Stmt) -> None:
            if node.kind == "switch":
                return
            if node.kind in {"case", "default"}:
                nodes.append(node)
                child = node.children[1] if node.kind == "case" else node.children[0]
                if isinstance(child, Stmt):
                    collect(child)
            elif node.kind == "block":
                for child in node.children:
                    if isinstance(child, Stmt):
                        collect(child)
            elif node.kind == "if":
                for child in node.children[1:]:
                    if isinstance(child, Stmt):
                        collect(child)
            elif node.kind == "while":
                collect(node.children[1])
            elif node.kind == "do":
                collect(node.children[0])
            elif node.kind == "for":
                collect(node.children[3])
            elif node.kind == "label" and node.children:
                collect(node.children[0])

        collect(statement.children[1])
        b = self.builder
        labels = {id(node): b.new_label("switch_case") for node in nodes}
        end = b.new_label("endswitch")
        temporary = context.alloc_temp()
        self.emit_expr(context, statement.children[0])
        b.emit(str_reg(0, self.frame_reg, temporary))
        for node in nodes:
            if node.kind != "case":
                continue
            value = self.native_integer(node.children[0])
            if value is None:
                self.error("native switch cases currently require integer constant expressions", node)
            b.emit(ldr(0, self.frame_reg, temporary))
            b.emit_many(load_immediate(1, value))
            b.emit(cmp_reg(0, 1))
            b.branch("cond", labels[id(node)], condition=0)
        default = next((node for node in nodes if node.kind == "default"), None)
        b.branch("b", labels[id(default)] if default is not None else end)
        context.release_temp()
        context.switch_labels.append(labels)
        context.break_labels.append(end)
        context.break_depths.append(len(context.vla_blocks))
        self.emit_statement(context, statement.children[1])
        context.break_labels.pop()
        context.break_depths.pop()
        context.switch_labels.pop()
        b.label(end)

    def emit_zero_memory(self, context: FunctionContext, address_temp: int, size: int) -> None:
        b = self.builder
        b.emit(ldr(0, self.frame_reg, address_temp))
        for offset in range(size):
            b.emit(0x39000000 | (offset << 10) | 31)  # strb wzr, [x0, #offset]

    def emit_flat_initializer(self, context: FunctionContext, typ: Type, init: Init,
                              base_temp: int, plan) -> None:
        b = self.builder
        for path, original in plan["ops"]:
            offset, target, bitfield = self.initializer_path(typ, path)
            child = Init(value=original.value, children=original.children,
                         line=original.line, column=original.column)
            if bitfield is not None:
                value_node = child.value
                if value_node is None and child.children:
                    value_node = child.children[0].value
                if value_node is None:
                    continue
                destination = context.alloc_temp()
                b.emit(ldr(0, self.frame_reg, base_temp))
                if offset:
                    self.emit_address_offset(0, 0, offset)
                b.emit(str_reg(0, self.frame_reg, destination))
                self.emit_bitfield_store(context, None, value_node, bitfield,
                                         address_temp=destination)
                context.release_temp()
            elif target is not None and target.kind in {"struct", "union", "array"} and \
                    not self.is_int128_type(target) and \
                    child.value is not None and not self.is_string_array(target, child.value):
                destination = context.alloc_temp()
                source = context.alloc_temp()
                b.emit(ldr(0, self.frame_reg, base_temp))
                if offset:
                    self.emit_address_offset(0, 0, offset)
                b.emit(str_reg(0, self.frame_reg, destination))
                self.emit_expr(context, child.value)
                b.emit(str_reg(0, self.frame_reg, source))
                self.emit_aggregate_copy(context, target, destination, source)
                context.release_temp()
                context.release_temp()
            elif child.value is not None or child.children:
                self.emit_initializer_child(context, target, child, base_temp, offset)

    def emit_aggregate_initializer(self, context: FunctionContext, typ: Type,
                                   init, base_temp: int) -> None:
        typ = self.resolve_type(typ)
        b = self.builder
        self.emit_zero_memory(context, base_temp, self.type_size(typ))
        if self.is_int128_type(typ):
            if init.children:
                self.emit_initializer_child(context, typ, init.children[0], base_temp, 0)
            elif init.value is not None:
                self.emit_initializer_child(context, typ, init, base_temp, 0)
            return
        plan = getattr(init, "extra", {}).get("flat_initializer")
        if plan is not None:
            self.emit_flat_initializer(context, typ, init, base_temp, plan)
            return
        if typ.kind == "array":
            element_type = typ.element
            if len(init.children) == 1 and self.is_string_array(typ, init.children[0]):
                self.emit_initializer_child(context, typ, init.children[0], base_temp, 0)
                return
            for index, child in enumerate(init.children):
                child_offset = index * self.type_size(element_type)
                if child.designators:
                    designator, value = child.designators[0]
                    if designator != "index":
                        self.error("array initializer requires an index designator", child)
                    index_value = self.native_integer(value)
                    if index_value is None:
                        self.error("native array designator must be constant", child)
                    child_offset = index_value * self.type_size(element_type)
                self.emit_initializer_child(context, element_type, child, base_temp, child_offset)
            return
        if typ.kind in {"struct", "union"}:
            fields = typ.fields or []
            for index, child in enumerate(init.children):
                field = fields[index] if index < len(fields) else None
                if child.designators:
                    designator, value = child.designators[0]
                    if designator != "field":
                        self.error("struct initializer requires a field designator", child)
                    field = next((item for item in fields if item.name == value), None)
                    if field is None:
                        self.error(f"unknown initializer field '{value}'", child)
                if field is None:
                    self.error("too many aggregate initializer elements", child)
                bitfield = self.bitfield_info(typ, field.name)
                if bitfield is not None:
                    child_offset, _, _, _ = bitfield
                    destination = context.alloc_temp()
                    b.emit(ldr(0, self.frame_reg, base_temp))
                    self.emit_address_offset(0, 0, child_offset)
                    b.emit(str_reg(0, self.frame_reg, destination))
                    value_node = child.value
                    if value_node is None and child.children:
                        value_node = child.children[0].value
                    if value_node is not None:
                        self.emit_bitfield_store(context, None, value_node, bitfield,
                                                 address_temp=destination)
                    context.release_temp()
                    continue
                child_offset, child_type = self.field_info(typ, field.name)
                self.emit_initializer_child(context, child_type, child, base_temp, child_offset)
            return
        # Scalar brace initializer: use its first value.
        if init.children:
            self.emit_initializer_child(context, typ, init.children[0], base_temp, 0)

    def emit_address_offset(self, rd: int, rn: int, offset: int) -> None:
        """Add a possibly large byte offset without truncating its immediate."""
        if 0 <= offset <= 4095:
            self.builder.emit(add_imm(rd, rn, offset))
            return
        if offset >= 0:
            remaining = offset
            while remaining > 4095:
                self.builder.emit(add_imm(rd, rn, 4095))
                rn = rd
                remaining -= 4095
            if remaining:
                self.builder.emit(add_imm(rd, rn, remaining))
        else:
            remaining = -offset
            while remaining > 4095:
                self.builder.emit(sub_imm(rd, rn, 4095))
                rn = rd
                remaining -= 4095
            if remaining:
                self.builder.emit(sub_imm(rd, rn, remaining))

    def emit_initializer_child(self, context: FunctionContext, typ: Type, child,
                               base_temp: int, offset: int) -> None:
        typ = self.resolve_type(typ)
        b = self.builder
        destination = context.alloc_temp()
        b.emit(ldr(0, self.frame_reg, base_temp))
        if offset:
            self.emit_address_offset(0, 0, offset)
        b.emit(str_reg(0, self.frame_reg, destination))
        if self.is_int128_type(typ):
            value_child = child
            while value_child.value is None and value_child.children:
                value_child = value_child.children[0]
            if value_child.value is not None:
                value_expression = value_child.value
                if not self.is_int128_type(value_expression.extra.get("type")):
                    value_expression = Expr("cast", typ, [value_expression],
                                            extra={"resolved_type": typ, "type": typ},
                                            line=value_expression.line, column=value_expression.column)
                source = context.alloc_temp()
                self.emit_expr(context, value_expression)
                b.emit(str_reg(0, self.frame_reg, source))
                self.emit_aggregate_copy(context, typ, destination, source)
                context.release_temp()
            context.release_temp()
            return
        if child.children:
            if typ.kind in {"struct", "union", "array"}:
                self.emit_aggregate_initializer(context, typ, child, destination)
            elif child.children:
                self.emit_initializer_child(context, typ, child.children[0], destination, 0)
        elif child.value is not None:
            if self.is_string_array(typ, child.value):
                data = self.decode_string(child.value)
                for index, byte in enumerate(data[:self.type_size(typ)]):
                    b.emit(ldr(0, self.frame_reg, destination))
                    b.emit_many(load_immediate(1, byte))
                    b.emit(0x39000000 | (index << 10) | 1)  # strb w1, [x0, #index]
            elif typ.kind in {"struct", "union", "array"}:
                self.error("native aggregate initializer requires a nested initializer", child)
            else:
                value_temp = context.alloc_temp()
                self.emit_expr(context, child.value)
                if self.is_double_type(typ):
                    self.emit_to_double(child.value.extra.get("type"))
                else:
                    self.emit_from_double(typ, child.value.extra.get("type"))
                b.emit(str_reg(0, self.frame_reg, value_temp))
                b.emit(ldr(1, self.frame_reg, value_temp))
                b.emit(ldr(0, self.frame_reg, destination))
                self.emit_store_type(typ)
                context.release_temp()
        context.release_temp()

    def emit_vla_size(self, context: FunctionContext, typ: Type) -> None:
        typ = self.resolve_type(typ)
        b = self.builder
        if typ is not None and typ.kind == "array":
            element_temp = context.alloc_temp()
            self.emit_vla_size(context, typ.element)
            b.emit(str_reg(0, self.frame_reg, element_temp))
            self.emit_expr(context, typ.length)
            b.emit(ldr(1, self.frame_reg, element_temp))
            b.emit(mul_reg(0, 0, 1))
            context.release_temp()
            return
        b.emit_many(load_immediate(0, self.type_size(typ)))

    def emit_vla_suffixes(self, context: FunctionContext, typ: Type,
                          suffix_slots: list[int], depth: int = 0) -> None:
        typ = self.resolve_type(typ)
        b = self.builder
        if typ is not None and typ.kind == "array":
            self.emit_vla_suffixes(context, typ.element, suffix_slots, depth + 1)
            self.emit_expr(context, typ.length)
            b.emit(ldr(1, self.frame_reg, suffix_slots[depth + 1]))
            b.emit(mul_reg(0, 0, 1))
            b.emit(str_reg(0, self.frame_reg, suffix_slots[depth]))
            return
        b.emit_many(load_immediate(0, self.type_size(typ)))
        b.emit(str_reg(0, self.frame_reg, suffix_slots[depth]))

    def emit_vla_allocation(self, context: FunctionContext, typ: Type,
                            pointer_slot: int, size_slot: int,
                            suffix_slots: list[int]) -> None:
        b = self.builder
        size_temp = context.alloc_temp()
        self.emit_vla_suffixes(context, typ, suffix_slots)
        b.emit(str_reg(0, self.frame_reg, size_temp))
        # Round the byte count, then round the resulting SP down.  The latter
        # is necessary when an over-aligned VLA follows a 16-byte allocation.
        alignment = max(16, self.type_alignment(typ))
        b.emit_many(load_immediate(1, alignment - 1))
        b.emit(add_reg(0, 0, 1))
        b.emit_many(load_immediate(1, ~(alignment - 1)))
        b.emit(and_reg(0, 0, 1))
        b.emit(mov_reg(9, 0))                 # rounded byte count
        b.emit(add_imm(10, SP, 0))            # old SP
        b.emit(sub_reg(11, 10, 9))            # candidate new SP
        b.emit_many(load_immediate(12, ~(alignment - 1)))
        b.emit(and_reg(11, 11, 12))
        b.emit(sub_reg(9, 10, 11))            # actual allocation, including padding
        b.emit(add_imm(SP, 11, 0))
        b.emit(str_reg(9, self.frame_reg, size_slot))
        b.emit(ldr(0, self.frame_reg, size_temp))
        b.emit(str_reg(0, self.frame_reg, suffix_slots[0]))
        b.emit(add_imm(0, SP, 0))
        b.emit(str_reg(0, self.frame_reg, pointer_slot))
        context.release_temp()
        if context.vla_blocks:
            context.vla_blocks[-1].append(size_slot)

    def emit_vla_cleanup(self, context: FunctionContext, size_slots: list[int]) -> None:
        b = self.builder
        for slot in reversed(size_slots):
            b.emit(ldr(9, self.frame_reg, slot))
            b.emit(add_imm(10, SP, 0))
            b.emit(add_reg(10, 10, 9))
            b.emit(add_imm(SP, 10, 0))

    def emit_vla_cleanup_to_depth(self, context: FunctionContext, depth: int) -> None:
        for size_slots in reversed(context.vla_blocks[depth:]):
            self.emit_vla_cleanup(context, size_slots)

    def emit_declaration(self, context: FunctionContext, declaration: Declaration) -> None:
        if "typedef" in declaration.spec.storage or "static" in declaration.spec.storage:
            return
        from .parser import decl_name
        for declarator, initializer in zip(declaration.declarators, declaration.initializers):
            name = decl_name(declarator)
            symbol = getattr(declarator, "symbol", None)
            key = id(symbol) if symbol is not None else None
            slot = context.symbol_slots.get(key, context.slots.get(name))
            typ = self.resolve_type(declarator.resolved_type)
            vla_size_slot = context.vla_size_slots.get(key, context.vla_size_names.get(name))
            vla_suffix_slots = context.vla_suffix_slots.get(key, context.vla_suffix_names.get(name))
            if vla_size_slot is not None and vla_suffix_slots is not None and slot is not None:
                self.emit_vla_allocation(context, typ, slot, vla_size_slot, vla_suffix_slots)
                continue
            if initializer is None or slot is None:
                continue
            if typ is not None and (typ.kind in {"struct", "union", "array"} or initializer.children or initializer.value is None):
                destination = context.alloc_temp()
                self.emit_address_offset(0, self.frame_reg, slot)
                self.builder.emit(str_reg(0, self.frame_reg, destination))
                if typ.kind in {"struct", "union"} and initializer.value is not None and not initializer.children:
                    source = context.alloc_temp()
                    value_expression = initializer.value
                    if self.is_int128_type(typ) and not self.is_int128_type(value_expression.extra.get("type")):
                        value_expression = Expr("cast", typ, [value_expression],
                                                extra={"resolved_type": typ, "type": typ},
                                                line=value_expression.line, column=value_expression.column)
                    self.emit_expr(context, value_expression)
                    self.builder.emit(str_reg(0, self.frame_reg, source))
                    self.emit_aggregate_copy(context, typ, destination, source)
                    context.release_temp()
                elif initializer.value is not None and self.is_string_array(typ, initializer.value):
                    self.emit_zero_memory(context, destination, self.type_size(typ))
                    child = Init(initializer.value)
                    self.emit_initializer_child(context, typ, child, destination, 0)
                else:
                    self.emit_aggregate_initializer(context, typ, initializer, destination)
                context.release_temp()
            else:
                value_temp = context.alloc_temp()
                self.emit_expr(context, initializer.value)
                if self.is_int128_type(initializer.value.extra.get("type")) and not self.is_int128_type(typ):
                    self.builder.emit(ldr(0, 0))
                if self.is_double_type(typ):
                    self.emit_to_double(initializer.value.extra.get("type"))
                else:
                    self.emit_from_double(typ, initializer.value.extra.get("type"))
                self.builder.emit(str_reg(0, self.frame_reg, value_temp))
                self.emit_address_offset(0, self.frame_reg, slot)
                self.builder.emit(ldr(1, self.frame_reg, value_temp))
                self.emit_store_type(typ)
                context.release_temp()

    # ---- expression generation -----------------------------------------
    def field_info(self, typ: Type | None, name: str | list) -> tuple[int, Type]:
        if isinstance(name, list):
            total = 0
            current = typ
            for component, value in name:
                if component == "field":
                    offset, current = self.field_info(current, value)
                    total += offset
                    continue
                current = self.resolve_type(current)
                if current is None or current.kind != "array":
                    self.error("array designator requires an array type")
                index = self.native_integer(value)
                if index is None:
                    self.error("native offsetof array index must be constant", value)
                total += index * self.type_size(current.element)
                current = current.element
            return total, self.resolve_type(current)
        if "." in name:
            first, rest = name.split(".", 1)
            offset, nested_type = self.field_info(typ, first)
            nested_offset, result_type = self.field_info(nested_type, rest)
            return offset + nested_offset, result_type
        typ = self.resolve_type(typ)
        if typ is not None and typ.kind == "pointer":
            typ = self.resolve_type(typ.element)
        if typ is None or typ.kind not in {"struct", "union"}:
            self.error(f"member '{name}' requires a struct or union")
        for field, offset, _, _ in self.struct_layout(typ)[0]:
            if field.name == name:
                return offset, field.type
            if field.name == "<anonymous>":
                try:
                    nested_offset, nested_type = self.field_info(field.type, name)
                    return offset + nested_offset, nested_type
                except CompileError:
                    pass
        self.error(f"no member named '{name}' in native aggregate")
        raise AssertionError

    def emit_lvalue_address(self, context: FunctionContext, expression: Expr) -> None:
        kind = expression.kind
        b = self.builder
        if kind == "tmp_lvalue":
            b.emit(ldr(0, self.frame_reg, expression.extra["address_temp"]))
            return
        if kind == "compound_literal":
            self.emit_compound_literal_address(context, expression)
            return
        if kind == "name":
            symbol = expression.extra.get("symbol")
            if symbol is not None and symbol.kind == "function":
                self.emit_function_address(expression.value)
                return
            if symbol is None and (expression.value in self.functions or
                                   expression.value in self.external_declarations or
                                   expression.value in self.atomic_stub_names):
                self.emit_function_address(expression.value)
                return
            key = id(symbol) if symbol is not None else None
            if symbol is not None:
                vla_size_slot = context.vla_size_slots.get(key)
                if vla_size_slot is not None:
                    pointer_slot = context.symbol_slots.get(key)
                    if pointer_slot is None:
                        self.error(f"native backend cannot resolve VLA '{expression.value}'", expression)
                    b.emit(ldr(0, self.frame_reg, pointer_slot))
                    return
                if key in context.reference_params:
                    b.emit(ldr(0, self.frame_reg, context.symbol_slots[key]))
                    return
                if key in context.symbol_slots:
                    self.emit_address_offset(0, self.frame_reg, context.symbol_slots[key])
                    return
                if key in context.symbol_static:
                    self.emit_symbol_address(context.symbol_static[key])
                    return
                if key in context.external_objects:
                    self.emit_object_address(context.external_objects[key])
                    return
                if self.is_global_object(expression.value, symbol):
                    self.emit_global_address(expression.value)
                    return
                self.error(f"native backend cannot resolve lvalue '{expression.value}'", expression)
                return
            vla_size_slot = context.vla_size_names.get(expression.value)
            if vla_size_slot is not None:
                pointer_slot = context.slots.get(expression.value)
                b.emit(ldr(0, self.frame_reg, pointer_slot))
                return
            if expression.value in context.slots:
                self.emit_address_offset(0, self.frame_reg, context.slots[expression.value])
                return
            if expression.value in context.static_symbols:
                self.emit_symbol_address(context.static_symbols[expression.value])
                return
            if expression.value in self.global_symbols:
                self.emit_global_address(expression.value)
                return
            self.error(f"native backend cannot resolve lvalue '{expression.value}'", expression)
        if kind == "unary" and expression.value == "*":
            self.emit_expr(context, expression.children[0])
            return
        if kind == "member":
            base = expression.children[0]
            base_type = self.expression_type(context, base)
            if expression.extra.get("arrow"):
                if base_type and base_type.kind == "array":
                    self.emit_lvalue_address(context, base)
                    base_type = base_type.element
                else:
                    self.emit_expr(context, base)
                    if base_type and base_type.kind == "pointer":
                        base_type = base_type.element
            else:
                if base.kind in {"call", "assign", "conditional", "compound_literal"}:
                    self.emit_expr(context, base)
                else:
                    self.emit_lvalue_address(context, base)
            offset, _ = self.field_info(base_type, expression.value)
            if offset:
                self.emit_address_offset(0, 0, offset)
            return
        if kind == "subscript":
            base, index = expression.children
            base_type = self.expression_type(context, base)
            base_type = self.resolve_type(base_type)
            if base_type is None:
                self.error("native subscript has no base type", expression)
            element = base_type.element if base_type.kind in {"array", "pointer"} else None
            if element is None:
                self.error("native subscript requires an array or pointer", expression)
            if base_type.kind == "array":
                self.emit_lvalue_address(context, base)
            else:
                self.emit_expr(context, base)
            suffix_slot = self.vla_suffix_slot(context, expression)
            dynamic_element = self.is_vla_type(element)
            temporary_count = 2 if suffix_slot is not None or dynamic_element else 1
            temporary = context.alloc_temp(temporary_count)
            b.emit(str_reg(0, self.frame_reg, temporary))
            self.emit_expr(context, index)
            if suffix_slot is not None:
                b.emit(ldr(1, self.frame_reg, temporary))
                b.emit(ldr(2, self.frame_reg, suffix_slot))
                b.emit(mul_reg(0, 0, 2))
            elif dynamic_element:
                b.emit(str_reg(0, self.frame_reg, temporary + 8))
                b.emit(ldr(1, self.frame_reg, temporary))
                self.emit_vla_size(context, element)
                b.emit(mov_reg(2, 0))
                b.emit(ldr(0, self.frame_reg, temporary + 8))
                b.emit(ldr(1, self.frame_reg, temporary))
                b.emit(mul_reg(0, 0, 2))
            else:
                b.emit(ldr(1, self.frame_reg, temporary))
                size = self.type_size(element)
                if size != 1:
                    b.emit_many(load_immediate(2, size))
                    b.emit(mul_reg(0, 0, 2))
            b.emit(add_reg(0, 1, 0))
            context.release_temp(temporary_count)
            return
        self.error(f"native backend cannot form an address for '{kind}'", expression)

    def emit_load_type(self, typ: Type | None) -> None:
        typ = self.resolve_type(typ)
        size = self.type_size(typ)
        if size == 8:
            self.builder.emit(ldr(0, 0))
        elif size == 4:
            # ldrsw for signed int, ldr w0 for unsigned int.
            self.builder.emit(0xB9800000 if typ and typ.signed is True else 0xB9400000)
        elif size == 2:
            # Signed short/char loads must sign-extend into the 64-bit slot;
            # unsigned loads use the ordinary zero-extending forms.
            self.builder.emit(0x79800000 if typ and typ.signed is True else 0x79400000)
        elif size == 1:
            self.builder.emit(0x39800000 if typ and typ.signed is True else 0x39400000)
        else:
            self.error("native backend cannot load aggregate value directly")

    def emit_store_type(self, typ: Type | None) -> None:
        typ = self.resolve_type(typ)
        b = self.builder
        if typ is not None and typ.kind == "bool":
            # C's _Bool conversion tests the whole value for nonzero; it does
            # not truncate it to the low byte before storing.
            b.emit(mov_reg(2, 0))  # preserve the destination address
            b.emit(mov_reg(0, 1))
            self.normalize_integer(typ)
            b.emit(mov_reg(1, 0))
            b.emit(mov_reg(0, 2))
        size = self.type_size(typ)
        if size == 8:
            self.builder.emit(str_reg(1, 0))
        elif size == 4:
            self.builder.emit(0xB9000001)  # str w1, [x0]
        elif size == 2:
            self.builder.emit(0x79000001)  # strh w1, [x0]
        elif size == 1:
            self.builder.emit(0x39000001)  # strb w1, [x0]
        else:
            self.error("native backend cannot store aggregate value directly")

    def emit_load_unit(self, register: int, base: int, size: int) -> None:
        if size == 8:
            self.builder.emit(ldr(register, base))
        elif size == 4:
            self.builder.emit(0xB9400000 | (base << 5) | register)
        elif size == 2:
            self.builder.emit(0x79400000 | (base << 5) | register)
        elif size == 1:
            self.builder.emit(0x39400000 | (base << 5) | register)
        else:
            self.error("native backend cannot load this bitfield storage unit")

    def emit_store_unit(self, register: int, base: int, size: int) -> None:
        if size == 8:
            self.builder.emit(str_reg(register, base))
        elif size == 4:
            self.builder.emit(0xB9000000 | (base << 5) | register)
        elif size == 2:
            self.builder.emit(0x79000000 | (base << 5) | register)
        elif size == 1:
            self.builder.emit(0x39000000 | (base << 5) | register)
        else:
            self.error("native backend cannot store this bitfield storage unit")

    def emit_bitfield_load(self, info) -> None:
        _, bit_offset, width, typ = info
        b = self.builder
        self.emit_load_unit(0, 0, self.type_size(typ))
        if bit_offset:
            b.emit_many(load_immediate(1, bit_offset))
            b.emit(lsrv(0, 0, 1))
        mask = (1 << width) - 1 if width < 64 else (1 << 64) - 1
        b.emit_many(load_immediate(1, mask))
        b.emit(and_reg(0, 0, 1))
        if typ.signed is True and width < 64:
            b.emit_many(load_immediate(1, 64 - width))
            b.emit(lslv(0, 0, 1))
            b.emit(asrv(0, 0, 1))

    def emit_bitfield_store(self, context: FunctionContext, target: Expr | None,
                            value: Expr, info, address_temp: int | None = None) -> None:
        _, bit_offset, width, typ = info
        b = self.builder
        unit_size = self.type_size(typ)
        value_temp = context.alloc_temp()
        self.emit_expr(context, value)
        b.emit(str_reg(0, self.frame_reg, value_temp))
        if address_temp is None:
            self.emit_lvalue_address(context, target)
            b.emit(mov_reg(3, 0))
        else:
            b.emit(ldr(3, self.frame_reg, address_temp))
        self.emit_load_unit(1, 3, unit_size)
        field_mask = ((1 << width) - 1 if width < 64 else (1 << 64) - 1) << bit_offset
        unit_mask = (1 << (unit_size * 8)) - 1
        b.emit_many(load_immediate(2, unit_mask & ~field_mask))
        b.emit(and_reg(1, 1, 2))
        b.emit(ldr(0, self.frame_reg, value_temp))
        value_mask = (1 << width) - 1 if width < 64 else (1 << 64) - 1
        b.emit_many(load_immediate(2, value_mask))
        b.emit(and_reg(0, 0, 2))
        if bit_offset:
            b.emit_many(load_immediate(2, bit_offset))
            b.emit(lslv(0, 0, 2))
        b.emit(or_reg(1, 1, 0))
        self.emit_store_unit(1, 3, unit_size)
        b.emit(ldr(0, self.frame_reg, value_temp))
        b.emit_many(load_immediate(2, value_mask))
        b.emit(and_reg(0, 0, 2))
        if typ.signed is True and width < 64:
            b.emit_many(load_immediate(1, 64 - width))
            b.emit(lslv(0, 0, 1))
            b.emit(asrv(0, 0, 1))
        context.release_temp()

    def native_float(self, expression: Expr):
        kind = expression.kind
        if kind == "constant":
            text = expression.value
            if not text or "'" in text:
                return None
            numeric = re.sub(r"[fFlL]+$", "", text)
            try:
                if re.search(r"[.eEpP]", numeric) or numeric.lower().startswith("0x"):
                    return float.fromhex(numeric) if numeric.lower().startswith("0x") else float(numeric)
                value = integer_value(expression)
                return float(value) if value is not None else None
            except (ValueError, OverflowError):
                return None
        if kind == "name":
            if expression.value in self.double_constants:
                return self.double_constants[expression.value]
            symbol = expression.extra.get("symbol")
            if symbol is None and self.checker is not None:
                symbol = self.checker.lookup(expression.value)
            if symbol is not None and symbol.value is not None:
                return float(symbol.value)
            return None
        if kind == "unary":
            value = self.native_float(expression.children[0])
            if value is None:
                return None
            if expression.value == "+":
                return value
            if expression.value == "-":
                return -value
            return None
        if kind == "binary":
            left = self.native_float(expression.children[0])
            right = self.native_float(expression.children[1])
            if left is None or right is None:
                return None
            op = expression.value
            try:
                if op == "+": result = left + right
                elif op == "-": result = left - right
                elif op == "*": result = left * right
                elif op == "/": result = left / right
                elif op == "==": return int(left == right)
                elif op == "!=": return int(left != right)
                elif op == "<": return int(left < right)
                elif op == "<=": return int(left <= right)
                elif op == ">": return int(left > right)
                elif op == ">=": return int(left >= right)
                elif op == "&&": return int(bool(left) and bool(right))
                elif op == "||": return int(bool(left) or bool(right))
                else: return None
            except (ArithmeticError, ValueError, OverflowError):
                return None
            if self.is_float_type(expression.extra.get("type")):
                try:
                    return struct.unpack("<f", struct.pack("<f", result))[0]
                except (OverflowError, ValueError):
                    return None
            return result
        if kind == "cast":
            value = self.native_float(expression.children[0])
            if value is None:
                return None
            target = self.resolve_type(expression.extra.get("resolved_type", expression.value))
            if self.is_float_type(target):
                try:
                    return struct.unpack("<f", struct.pack("<f", value))[0]
                except (OverflowError, ValueError):
                    return None
            if self.is_integer_type(target):
                return int(value)
            return value
        if kind == "conditional":
            condition = self.native_float(expression.children[0])
            if condition is None:
                return None
            return self.native_float(expression.children[1] if condition else expression.children[2])
        return None

    def native_integer(self, expression: Expr):
        value = integer_value(expression)
        if value is not None:
            return value
        kind = expression.kind
        if kind == "sizeof_type":
            return self.type_size(expression.value)
        if kind == "sizeof":
            child = expression.children[0]
            if child.kind == "string":
                return len(self.decode_string(child))
            return self.type_size(child.extra.get("type"))
        if kind == "alignof_type":
            return self.type_alignment(expression.value)
        if kind == "alignof":
            return self.type_alignment(expression.children[0].extra.get("type"))
        if kind == "offsetof":
            offset, _ = self.field_info(expression.extra.get("resolved_type_name", expression.extra["type_name"]),
                                        expression.extra.get("member_path", expression.extra["member"]))
            return offset
        if kind == "name":
            symbol = expression.extra.get("symbol")
            if symbol is None and self.checker is not None:
                symbol = self.checker.lookup(expression.value)
            if symbol is not None and symbol.value is not None:
                return symbol.value
            if expression.value in self.integer_constants:
                return self.integer_constants[expression.value]
            return None
        if kind == "cast":
            return self.native_integer(expression.children[0])
        if kind == "unary":
            operand = self.native_integer(expression.children[0])
            if operand is None:
                return None
            op = expression.value
            if op == "+": return operand
            if op == "-": return -operand
            if op == "~": return ~operand
            if op == "!": return int(not operand)
            return None
        if kind == "binary":
            left = self.native_integer(expression.children[0])
            right = self.native_integer(expression.children[1])
            if left is None or right is None:
                return None
            op = expression.value
            try:
                if op == "+": return left + right
                if op == "-": return left - right
                if op == "*": return left * right
                if op in {"/", "%"} and right:
                    quotient = abs(left) // abs(right)
                    if (left < 0) != (right < 0):
                        quotient = -quotient
                    return quotient if op == "/" else left - quotient * right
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
            return None
        if kind == "conditional":
            condition = self.native_integer(expression.children[0])
            if condition is None:
                return None
            return self.native_integer(expression.children[1] if condition else expression.children[2])
        return None

    def is_double_type(self, typ: Type | None) -> bool:
        typ = self.resolve_type(typ)
        return typ is not None and typ.kind in {"double", "long_double"}

    def is_float_type(self, typ: Type | None) -> bool:
        typ = self.resolve_type(typ)
        return typ is not None and typ.kind == "float"

    def is_floating_type(self, typ: Type | None) -> bool:
        return self.is_float_type(typ) or self.is_double_type(typ)

    def emit_to_float(self, source_type: Type | None) -> None:
        source_type = self.resolve_type(source_type)
        if self.is_float_type(source_type):
            return
        b = self.builder
        if self.is_double_type(source_type):
            b.emit(fmov_d_from_x(0, 0))
            b.emit(fcvt_s_from_d(0, 0))
        elif self.is_integer_type(source_type):
            self.normalize_integer(source_type)
            if self.type_size(source_type) > 4:
                if source_type.signed is False:
                    b.emit(ucvtf_d_from_x(0, 0))
                else:
                    b.emit(scvtf_d_from_x(0, 0))
                b.emit(fcvt_s_from_d(0, 0))
            elif source_type.signed is False:
                b.emit(ucvtf_s_from_w(0, 0))
            else:
                b.emit(scvtf_s_from_w(0, 0))
        b.emit(fmov_w_from_s(0, 0))

    def emit_to_double(self, source_type: Type | None) -> None:
        source_type = self.resolve_type(source_type)
        if self.is_double_type(source_type):
            return
        b = self.builder
        if self.is_float_type(source_type):
            b.emit(fmov_s_from_w(0, 0))
            b.emit(fcvt_d_from_s(0, 0))
        elif self.is_integer_type(source_type):
            self.normalize_integer(source_type)
            if source_type.signed is False:
                b.emit(ucvtf_d_from_x(0, 0))
            else:
                b.emit(scvtf_d_from_x(0, 0))
        b.emit(fmov_x_from_d(0, 0))

    def emit_from_double(self, target_type: Type | None, source_type: Type | None) -> None:
        target_type = self.resolve_type(target_type)
        source_type = self.resolve_type(source_type)
        if self.is_float_type(target_type):
            if not self.is_float_type(source_type):
                self.emit_to_float(source_type)
            return
        if self.is_double_type(target_type):
            if not self.is_double_type(source_type):
                self.emit_to_double(source_type)
            return
        if self.is_floating_type(source_type):
            b = self.builder
            if self.is_float_type(source_type):
                b.emit(fmov_s_from_w(0, 0))
                b.emit(fcvt_d_from_s(0, 0))
            else:
                b.emit(fmov_d_from_x(0, 0))
            unsigned = target_type is not None and (
                target_type.signed is False or target_type.kind in {"pointer", "array"})
            if unsigned:
                b.emit(fcvtzu_x_from_d(0, 0))
            else:
                b.emit(fcvtzs_x_from_d(0, 0))
            if self.is_integer_type(target_type):
                self.normalize_integer(target_type)

    def is_int128_type(self, typ: Type | None) -> bool:
        typ = self.resolve_type(typ)
        return typ is not None and typ.kind == "struct" and typ.name == "__int128"

    def is_integer_type(self, typ: Type | None) -> bool:
        typ = self.resolve_type(typ)
        return typ is not None and (typ.kind in {
            "bool", "char", "short", "int", "long", "long_long", "enum",
        } or self.is_int128_type(typ))

    def normalize_integer(self, typ: Type | None) -> None:
        """Apply the value semantics of an integer result in x0.

        The backend keeps every scalar in a 64-bit register.  C integer casts
        and arithmetic nevertheless have a width and signedness; failing to
        apply them before a shift or comparison changes the result even when a
        later store would happen to truncate it.
        """
        typ = self.resolve_type(typ)
        if not self.is_integer_type(typ):
            return
        b = self.builder
        if typ.kind == "bool":
            zero = b.new_label("bool_zero")
            end = b.new_label("bool_end")
            b.branch("cbz", zero, register=0)
            b.emit_many(load_immediate(0, 1))
            b.branch("b", end)
            b.label(zero)
            b.emit_many(load_immediate(0, 0))
            b.label(end)
            return
        size = self.type_size(typ)
        if size >= 8:
            return
        bits = size * 8
        if typ.signed is True:
            # Left then arithmetic-right shift sign-extends without relying on
            # a particular assembler's sxtb/sxth/sxtw mnemonic encoding.
            b.emit_many(load_immediate(1, 64 - bits))
            b.emit(lslv(0, 0, 1))
            b.emit(asrv(0, 0, 1))
        else:
            b.emit_many(load_immediate(1, (1 << bits) - 1))
            b.emit(and_reg(0, 0, 1))

    def pointer_element(self, expression: Expr) -> Type | None:
        typ = self.resolve_type(expression.extra.get("type"))
        if typ is not None and typ.kind in {"pointer", "array"}:
            return typ.element
        return None

    def scale_pointer_operand(self, context: FunctionContext, register: int, element: Type | None,
                              size_slot: int | None = None) -> None:
        b = self.builder
        if size_slot is not None:
            b.emit(ldr(2, self.frame_reg, size_slot))
            b.emit(mul_reg(register, register, 2))
            return
        if not self.is_vla_type(element):
            size = self.type_size(element)
            if size == 1:
                return
            self.builder.emit_many(load_immediate(2, size))
            self.builder.emit(mul_reg(register, register, 2))
            return
        temporary = context.alloc_temp(2)
        b.emit(str_reg(0, self.frame_reg, temporary))
        b.emit(str_reg(1, self.frame_reg, temporary + 8))
        self.emit_vla_size(context, element)
        b.emit(mov_reg(2, 0))
        b.emit(ldr(0, self.frame_reg, temporary))
        b.emit(ldr(1, self.frame_reg, temporary + 8))
        b.emit(mul_reg(register, register, 2))
        context.release_temp(2)

    def is_float_expression(self, expression: Expr) -> bool:
        if self.is_float_type(expression.extra.get("type")):
            return True
        return any(self.is_float_type(child.extra.get("type")) for child in expression.children)

    def emit_float_binary(self, context: FunctionContext, expression: Expr) -> None:
        op = expression.value
        left, right = expression.children
        b = self.builder
        temporary = context.alloc_temp()
        self.emit_expr(context, left)
        self.emit_to_float(left.extra.get("type"))
        b.emit(str_reg(0, self.frame_reg, temporary))
        self.emit_expr(context, right)
        self.emit_to_float(right.extra.get("type"))
        b.emit(ldr(1, self.frame_reg, temporary))
        context.release_temp()
        b.emit(fmov_s_from_w(0, 0))
        b.emit(fmov_s_from_w(1, 1))
        if op in {"+", "-", "*", "/"}:
            bases = {"+": 0x1E202800, "-": 0x1E203800,
                     "*": 0x1E200800, "/": 0x1E201800}
            b.emit(fp_register(bases[op], 0, 1, 0))
            b.emit(fmov_w_from_s(0, 0))
            return
        if op in {"==", "!=", "<", "<=", ">", ">="}:
            conditions = {"==": 0, "!=": 1, "<": 11, "<=": 13, ">": 12, ">=": 10}
            true_label = b.new_label("float_compare_true")
            ordered_label = b.new_label("float_compare_ordered")
            end = b.new_label("float_compare_end")
            b.emit(fp_register(0x1E202000, 0, 1, 0))
            b.branch("cond", ordered_label, condition=7)  # VC
            b.emit_many(load_immediate(0, 1 if op == "!=" else 0))
            b.branch("b", end)
            b.label(ordered_label)
            b.branch("cond", true_label, condition=conditions[op])
            b.emit_many(load_immediate(0, 0))
            b.branch("b", end)
            b.label(true_label)
            b.emit_many(load_immediate(0, 1))
            b.label(end)
            return
        self.error(f"native backend does not yet support float operator '{op}'", expression)

    def is_double_expression(self, expression: Expr) -> bool:
        if self.is_double_type(expression.extra.get("type")):
            return True
        return any(self.is_double_type(child.extra.get("type")) or
                   (child.kind == "name" and child.value in self.double_constants)
                   for child in expression.children)

    def emit_double_binary(self, context: FunctionContext, expression: Expr) -> None:
        op = expression.value
        left, right = expression.children
        b = self.builder
        temporary = context.alloc_temp()
        self.emit_expr(context, left)
        self.emit_to_double(left.extra.get("type"))
        b.emit(str_reg(0, self.frame_reg, temporary))
        self.emit_expr(context, right)
        self.emit_to_double(right.extra.get("type"))
        b.emit(ldr(1, self.frame_reg, temporary))
        context.release_temp()
        b.emit(fmov_d_from_x(1, 1))
        b.emit(fmov_d_from_x(0, 0))
        if op in {"+", "-", "*", "/"}:
            bases = {"+": 0x1E602800, "-": 0x1E603800,
                     "*": 0x1E600800, "/": 0x1E601800}
            b.emit(fp_register(bases[op], 0, 1, 0))
            b.emit(fmov_x_from_d(0, 0))
            return
        if op in {"==", "!=", "<", "<=", ">", ">="}:
            conditions = {"==": 0, "!=": 1, "<": 11, "<=": 13, ">": 12, ">=": 10}
            true_label = b.new_label("double_compare_true")
            ordered_label = b.new_label("double_compare_ordered")
            end = b.new_label("double_compare_end")
            b.emit(fp_register(0x1E602000, 0, 1, 0))
            # FCMP sets V for an unordered comparison.  C's ordered
            # relational operators are false for NaN, while != is true.
            b.branch("cond", ordered_label, condition=7)  # VC
            b.emit_many(load_immediate(0, 1 if op == "!=" else 0))
            b.branch("b", end)
            b.label(ordered_label)
            b.branch("cond", true_label, condition=conditions[op])
            b.emit_many(load_immediate(0, 0))
            b.branch("b", end)
            b.label(true_label)
            b.emit_many(load_immediate(0, 1))
            b.label(end)
            return
        self.error(f"native backend does not yet support double operator '{op}'", expression)

    def emit_symbol_address(self, symbol: ObjectSymbol) -> None:
        self.builder.address("adrp", symbol.name, rd=0)
        self.builder.address("add_addr", symbol.name, rd=0, rn=0)

    def emit_function_address(self, name: str) -> None:
        if name in self.functions or name in self.atomic_stub_names:
            # ADR reaches only +/-1 MiB.  Large translation units place
            # functions much farther apart, so use page-relative addressing.
            self.builder.address("adrp", "func_" + name, rd=0)
            self.builder.address("add_addr", "func_" + name, rd=0, rn=0)
        else:
            self.builder.address("got_adrp", "_" + name, rd=0)
            self.builder.address("got_load", "_" + name, rd=0, rn=0)

    def emit_global_address(self, name: str) -> None:
        symbol = self.global_symbols[name]
        if symbol.undefined:
            self.builder.address("got_adrp", symbol.name, rd=0)
            self.builder.address("got_load", symbol.name, rd=0, rn=0)
        else:
            self.emit_symbol_address(symbol)

    def emit_object_address(self, symbol: ObjectSymbol) -> None:
        if symbol.undefined:
            self.builder.address("got_adrp", symbol.name, rd=0)
            self.builder.address("got_load", symbol.name, rd=0, rn=0)
        else:
            self.emit_symbol_address(symbol)

    def is_global_object(self, name: str, symbol) -> bool:
        if symbol is None:
            return name in self.global_symbols
        return (self.checker is not None and
                self.checker.scopes[0].get(name) is symbol and
                name in self.global_symbols)

    def is_global_symbol(self, name: str, symbol) -> bool:
        return (symbol is not None and self.checker is not None and
                self.checker.scopes[0].get(name) is symbol)

    def expression_type(self, context: FunctionContext, expression: Expr) -> Type | None:
        symbol = expression.extra.get("symbol")
        key = id(symbol) if symbol is not None else None
        if key in context.symbol_types:
            return context.symbol_types[key]
        if expression.extra.get("type") is not None:
            return expression.extra["type"]
        if symbol is not None:
            return symbol.type
        if expression.kind == "name":
            return context.types.get(expression.value) or self.global_types.get(expression.value)
        return None

    def decode_string(self, expression: Expr) -> bytes:
        text = expression.value
        pattern = re.compile(r'(?:u8|u|U|L)?"(?:\\.|[^"\\])*"')
        first = pattern.search(text)
        prefix = ""
        if first is not None:
            literal = first.group(0)
            for candidate in ("u8", "u", "U", "L"):
                if literal.startswith(candidate) and literal[len(candidate)] == '"':
                    prefix = candidate
                    break
        pieces: list[bytes | str] = []
        for match in pattern.finditer(text):
            literal = match.group(0)
            for candidate in ("u8", "u", "U", "L"):
                if literal.startswith(candidate) and literal[len(candidate)] == '"':
                    literal = literal[len(candidate):]
                    break
            try:
                value = python_ast.literal_eval(literal)
                if isinstance(value, bytes):
                    if prefix in {"L", "U", "u"}:
                        pieces.append(value.decode("utf-8"))
                    else:
                        pieces.append(value)
                elif prefix in {"L", "U", "u"}:
                    pieces.append(value)
                else:
                    pieces.append(value.encode("utf-8"))
            except Exception:
                self.error("could not decode C string literal", expression)
        if not pieces:
            self.error("could not decode C string literal", expression)
        if prefix in {"L", "U"}:
            value = "".join(piece for piece in pieces if isinstance(piece, str))
            return value.encode("utf-32-le") + b"\0" * 4
        if prefix == "u":
            value = "".join(piece for piece in pieces if isinstance(piece, str))
            return value.encode("utf-16-le") + b"\0" * 2
        return b"".join(piece for piece in pieces if isinstance(piece, bytes)) + b"\0"

    def emit_string(self, expression: Expr) -> ObjectSymbol:
        key = id(expression)
        if key not in self.string_symbols:
            data = self.decode_string(expression)
            offset = self.align(len(self.data), 8)
            self.data.extend(b"\0" * (offset - len(self.data)))
            self.data.extend(data)
            self.string_counter += 1
            symbol = ObjectSymbol(f"__pycc_string_{self.translation_id}_{self.string_counter}", offset,
                                  external=True, data=True)
            self.data_symbols.append(symbol)
            self.string_symbols[key] = symbol
        return self.string_symbols[key]

    def emit_compound_literal_address(self, context: FunctionContext, expression: Expr) -> None:
        typ = self.resolve_type(expression.extra.get("resolved_type", expression.value))
        size = self.type_size(typ)
        count = max(1, (size + 7) // 8)
        slot = context.alloc_temp(count)
        if context.literal_blocks:
            context.literal_blocks[-1].append(count)
        destination = context.alloc_temp()
        self.emit_address_offset(0, self.frame_reg, slot)
        self.builder.emit(str_reg(0, self.frame_reg, destination))
        initializer = expression.extra.get("initializer")
        if initializer is None or (not initializer.children and initializer.value is None):
            self.emit_zero_memory(context, destination, size)
            context.release_temp()
        else:
            self.emit_initializer_child(context, typ, initializer, destination, 0)
        self.emit_address_offset(0, self.frame_reg, slot)

    def emit_expr(self, context: FunctionContext, expression: Expr) -> None:
        kind = expression.kind
        b = self.builder
        if kind == "tmp_value":
            b.emit(ldr(0, self.frame_reg, expression.extra["address_temp"]))
            typ = self.resolve_type(expression.extra.get("type"))
            if typ is not None and typ.kind in {"struct", "union", "array"}:
                return
            self.emit_load_type(typ)
            return
        if kind == "stmt_expr":
            context.vla_blocks.append([])
            context.literal_blocks.append([])
            for index, child in enumerate(expression.children):
                if isinstance(child, Declaration):
                    self.emit_declaration(context, child)
                elif index == len(expression.children) - 1 and child.kind == "expr":
                    self.emit_expr(context, child.children[0])
                else:
                    self.emit_statement(context, child)
            size_slots = context.vla_blocks.pop()
            self.emit_vla_cleanup(context, size_slots)
            literal_count = context.literal_blocks.pop()
            if literal_count:
                context.release_temp(sum(literal_count))
            return
        if kind == "compound_literal":
            self.emit_compound_literal_address(context, expression)
            typ = self.resolve_type(expression.extra.get("resolved_type", expression.value))
            if typ is None or typ.kind not in {"struct", "union", "array"}:
                self.emit_load_type(typ)
            return
        if kind == "string":
            self.emit_symbol_address(self.emit_string(expression))
            return
        if kind == "constant":
            value = integer_value(expression)
            if value is None and expression.value and "'" in expression.value:
                try:
                    literal = expression.value
                    for prefix in ("u8", "u", "U", "L"):
                        if literal.startswith(prefix) and len(literal) > len(prefix) and literal[len(prefix)] == "'":
                            literal = literal[len(prefix):]
                            break
                    value = ord(python_ast.literal_eval(literal)[0])
                except Exception:
                    value = None
            if value is None:
                text = expression.value
                numeric = re.sub(r"[fFlL]+$", "", text)
                try:
                    if re.search(r"[.eEpP]", numeric) or numeric.lower().startswith("0x"):
                        floating = float.fromhex(numeric) if numeric.lower().startswith("0x") else float(numeric)
                        if self.is_float_type(expression.extra.get("type")):
                            bits = struct.unpack("<I", struct.pack("<f", floating))[0]
                        else:
                            bits = struct.unpack("<Q", struct.pack("<d", floating))[0]
                        b.emit_many(load_immediate(0, bits))
                        return
                except (ValueError, OverflowError):
                    pass
            if value is None:
                self.error("native backend currently supports integer and double constants only", expression)
            b.emit_many(load_immediate(0, value))
            return
        if kind == "name":
            if expression.value in {"__func__", "__FUNCTION__"}:
                string = Expr("string", f'"{context.function.name}"')
                self.emit_symbol_address(self.emit_string(string))
                return
            symbol = expression.extra.get("symbol")
            if symbol is not None and symbol.kind == "function":
                self.emit_function_address(expression.value)
                return
            if symbol is not None and symbol.kind == "enum_constant" and symbol.value is not None:
                b.emit_many(load_immediate(0, symbol.value))
                return
            key = id(symbol) if symbol is not None else None
            typ = self.expression_type(context, expression)
            resolved = self.resolve_type(typ)
            if resolved is not None and resolved.kind in {"struct", "union", "array"}:
                self.emit_lvalue_address(context, expression)
                return
            if symbol is not None:
                if (key in context.symbol_slots or key in context.symbol_static or
                        key in context.external_objects):
                    self.emit_lvalue_address(context, expression)
                    self.emit_load_type(typ)
                    return
                if self.is_global_object(expression.value, symbol):
                    self.emit_global_address(expression.value)
                    self.emit_load_type(typ)
                    return
                if self.is_global_symbol(expression.value, symbol) and expression.value in self.integer_constants:
                    b.emit_many(load_immediate(0, self.integer_constants[expression.value]))
                    return
                if self.is_global_symbol(expression.value, symbol) and expression.value in self.double_constants:
                    bits = struct.unpack("<Q", struct.pack("<d", self.double_constants[expression.value]))[0]
                    b.emit_many(load_immediate(0, bits))
                    return
                self.error(f"native backend cannot resolve variable '{expression.value}'", expression)
                return
            if (expression.value in context.slots or
                    expression.value in context.static_symbols):
                self.emit_lvalue_address(context, expression)
                self.emit_load_type(typ)
                return
            if expression.value in self.global_symbols:
                self.emit_global_address(expression.value)
                self.emit_load_type(typ)
                return
            if expression.value in self.integer_constants:
                b.emit_many(load_immediate(0, self.integer_constants[expression.value]))
                return
            if expression.value in self.double_constants:
                bits = struct.unpack("<Q", struct.pack("<d", self.double_constants[expression.value]))[0]
                b.emit_many(load_immediate(0, bits))
                return
            if expression.value in self.functions or expression.value in self.external_declarations:
                self.emit_function_address(expression.value)
                return
            if self.checker is not None:
                symbol = self.checker.scopes[0].get(expression.value)
                if symbol is not None and symbol.kind == "function":
                    self.external_declarations.add(expression.value)
                    self.emit_function_address(expression.value)
                    return
            self.error(f"native backend cannot resolve variable '{expression.value}'", expression)
            return
        if kind in {"member", "subscript"}:
            bitfield = self.member_bitfield_info(expression, context) if kind == "member" else None
            self.emit_lvalue_address(context, expression)
            if bitfield is not None:
                self.emit_bitfield_load(bitfield)
                return
            typ = self.resolve_type(expression.extra.get("type"))
            if typ is not None and typ.kind in {"struct", "union", "array"}:
                return
            self.emit_load_type(typ)
            return
        if kind == "cast":
            target_type = self.resolve_type(expression.extra.get("resolved_type", expression.value))
            source_type = self.resolve_type(expression.children[0].extra.get("type"))
            if self.is_int128_type(target_type):
                if self.is_int128_type(source_type):
                    self.emit_expr(context, expression.children[0])
                    return
                self.emit_expr(context, expression.children[0])
                if self.is_floating_type(source_type):
                    integer_type = Type("long_long", signed=source_type.signed is not False)
                    self.emit_from_double(integer_type, source_type)
                    signed = integer_type.signed is not False
                else:
                    signed = source_type is not None and source_type.signed is not False and source_type.kind not in {"pointer", "array"}
                temporary = context.alloc_temp(2)
                b.emit(str_reg(0, self.frame_reg, temporary))
                if signed:
                    b.emit_many(load_immediate(1, 63))
                    b.emit(asrv(1, 0, 1))
                else:
                    b.emit_many(load_immediate(1, 0))
                b.emit(str_reg(1, self.frame_reg, temporary + 8))
                self.emit_address_offset(0, self.frame_reg, temporary)
                context.release_temp(2)
                return
            if self.is_int128_type(source_type):
                self.emit_expr(context, expression.children[0])
                b.emit(ldr(0, 0))  # low limb is the modulo-2^64 conversion
                if self.is_double_type(target_type):
                    self.emit_to_double(Type("long_long", signed=source_type.signed is not False))
                elif self.is_float_type(target_type):
                    self.emit_to_float(Type("long_long", signed=source_type.signed is not False))
                else:
                    self.normalize_integer(target_type)
                return
            self.emit_expr(context, expression.children[0])
            if self.is_double_type(target_type) and not self.is_double_type(source_type):
                self.emit_to_double(source_type)
            elif self.is_float_type(target_type) and not self.is_float_type(source_type):
                self.emit_to_float(source_type)
            elif not self.is_floating_type(target_type) and self.is_floating_type(source_type):
                self.emit_from_double(target_type, source_type)
            if self.is_integer_type(target_type):
                self.normalize_integer(target_type)
            return
        if kind == "offsetof":
            offset, _ = self.field_info(expression.extra.get("resolved_type_name", expression.extra["type_name"]), expression.extra.get("member_path", expression.extra["member"]))
            b.emit_many(load_immediate(0, offset))
            return
        if kind == "types_compatible":
            b.emit_many(load_immediate(0, expression.extra.get("constant", 0)))
            return
        if kind == "generic":
            selected = expression.extra.get("selected")
            if selected is None:
                self.error("generic selection has no matching association", expression)
            self.emit_expr(context, selected)
            return
        if kind in {"alignof", "alignof_type"}:
            typ = expression.value if kind == "alignof_type" else expression.children[0].extra.get("type")
            if kind == "alignof_type":
                typ = expression.extra.get("resolved_type", typ)
            b.emit_many(load_immediate(0, self.type_alignment(typ)))
            return
        if kind == "sizeof":
            child = expression.children[0]
            if child.kind == "string":
                b.emit_many(load_immediate(0, len(self.decode_string(child))))
            else:
                typ = child.extra.get("type")
                if self.is_vla_type(typ):
                    # A VLA operand is evaluated, but its instance size is the
                    # size captured by its declaration, not a fresh bound eval.
                    self.emit_expr(context, child)
                    suffix_slot = self.vla_suffix_slot(context, child)
                    if suffix_slot is not None:
                        b.emit(ldr(0, self.frame_reg, suffix_slot))
                    else:
                        self.emit_vla_size(context, typ)
                else:
                    b.emit_many(load_immediate(0, self.type_size(typ)))
            return
        if kind == "sizeof_type":
            if self.is_vla_type(expression.extra.get("resolved_type", expression.value)):
                self.emit_vla_size(context, expression.extra.get("resolved_type", expression.value))
            else:
                b.emit_many(load_immediate(0, self.type_size(expression.extra.get("resolved_type", expression.value))))
            return
        if kind == "unary":
            self.emit_unary(context, expression)
            return
        if kind == "postfix":
            self.emit_inc_dec(context, expression.children[0], 1 if expression.value == "++" else -1, False)
            return
        if kind == "assign":
            self.emit_assignment(context, expression)
            return
        if kind == "binary":
            self.emit_binary(context, expression)
            return
        if kind == "conditional":
            otherwise = b.new_label("conditional_else")
            end = b.new_label("conditional_end")
            result_type = self.resolve_type(expression.extra.get("type"))
            self.emit_truth(context, expression.children[0])
            b.branch("cbz", otherwise, register=0)
            for branch in (expression.children[1], expression.children[2]):
                self.emit_expr(context, branch)
                branch_type = self.resolve_type(branch.extra.get("type"))
                if self.is_double_type(result_type) and not self.is_double_type(branch_type):
                    self.emit_to_double(branch_type)
                elif self.is_float_type(result_type) and not self.is_float_type(branch_type):
                    self.emit_to_float(branch_type)
                elif not self.is_floating_type(result_type) and self.is_floating_type(branch_type):
                    self.emit_from_double(result_type, branch_type)
                if branch is expression.children[1]:
                    b.branch("b", end)
                    b.label(otherwise)
            b.label(end)
            return
        if kind == "call":
            if expression.children[0].kind == "name" and expression.children[0].value == "__builtin_expect":
                self.emit_expr(context, expression.children[1])
                return
            if expression.children[0].kind == "name" and expression.children[0].value in {
                    "__builtin_va_start", "__builtin_va_end", "__builtin_va_copy"}:
                self.emit_va_builtin(context, expression)
            else:
                self.emit_call(context, expression)
            return
        if kind == "va_arg":
            self.emit_va_arg(context, expression)
            return
        self.error(f"native backend does not yet support expression '{kind}'", expression)

    def emit_unary(self, context: FunctionContext, expression: Expr) -> None:
        op = expression.value
        child = expression.children[0]
        b = self.builder
        if op in {"++", "--"}:
            self.emit_inc_dec(context, child, 1 if op == "++" else -1, True)
            return
        if self.is_int128_type(child.extra.get("type")) and op in {"-", "~", "!"}:
            child_type = self.resolve_type(child.extra.get("type"))
            zero = Expr("constant", "0", extra={"type": Type("int")},
                        line=expression.line, column=expression.column)
            zero_cast = Expr("cast", child_type, [zero],
                             extra={"resolved_type": child_type, "type": child_type},
                             line=expression.line, column=expression.column)
            if op == "!":
                comparison = Expr("binary", "==", [child, zero_cast],
                                  extra={"type": Type("int"), "comparison_type": child_type},
                                  line=expression.line, column=expression.column)
                self.emit_binary(context, comparison)
                return
            negative = Expr("binary", "-", [zero_cast, child],
                            extra=dict(expression.extra),
                            line=expression.line, column=expression.column)
            if op == "-":
                self.emit_binary(context, negative)
                return
            one = Expr("constant", "1", extra={"type": Type("int")},
                       line=expression.line, column=expression.column)
            one_cast = Expr("cast", child_type, [one],
                            extra={"resolved_type": child_type, "type": child_type},
                            line=expression.line, column=expression.column)
            complement = Expr("binary", "-", [negative, one_cast],
                              extra=dict(expression.extra),
                              line=expression.line, column=expression.column)
            self.emit_binary(context, complement)
            return
        if op == "&":
            if child.kind in {"name", "member", "subscript", "unary", "compound_literal"}:
                self.emit_lvalue_address(context, child)
                return
            self.error("native backend cannot take this address", expression)
        if op == "*":
            self.emit_expr(context, child)
            pointer_type = self.resolve_type(child.extra.get("type"))
            element_type = self.resolve_type(pointer_type.element) if pointer_type and pointer_type.kind == "pointer" else None
            if element_type is not None and element_type.kind in {"struct", "union", "array", "function"}:
                return
            self.emit_load_type(element_type)
            return
        self.emit_expr(context, child)
        if op == "+":
            if not self.is_double_type(expression.extra.get("type")):
                self.normalize_integer(expression.extra.get("type"))
            return
        if op == "~":
            self.normalize_integer(expression.extra.get("type"))
            b.emit_many(load_immediate(1, (1 << 64) - 1))
            b.emit(eor_reg(0, 0, 1))
            size = self.type_size(expression.extra.get("type"))
            if size < 8:
                b.emit_many(load_immediate(1, (1 << (size * 8)) - 1))
                b.emit(and_reg(0, 0, 1))
            self.normalize_integer(expression.extra.get("type"))
            return
        if op == "-":
            if self.is_float_type(child.extra.get("type")):
                b.emit_many(load_immediate(1, 1 << 31))
                b.emit(eor_reg(0, 0, 1))
                b.emit_many(load_immediate(1, 0xFFFFFFFF))
                b.emit(and_reg(0, 0, 1))
            elif self.is_double_type(child.extra.get("type")):
                b.emit_many(load_immediate(1, 1 << 63))
                b.emit(eor_reg(0, 0, 1))
            else:
                b.emit(sub_reg(0, XZR, 0))
                self.normalize_integer(expression.extra.get("type"))
            return
        if op == "!":
            zero = b.new_label("logical_zero")
            end = b.new_label("logical_end")
            b.branch("cbz", zero, register=0)
            b.emit_many(load_immediate(0, 0))
            b.branch("b", end)
            b.label(zero)
            b.emit_many(load_immediate(0, 1))
            b.label(end)
            return
        self.error(f"native backend does not yet support unary '{op}'", expression)

    def emit_int128_inc_dec(self, context: FunctionContext, expression: Expr, delta: int, prefix: bool) -> None:
        b = self.builder
        address_temp = context.alloc_temp()
        old_data = context.alloc_temp(2)
        self.emit_lvalue_address(context, expression)
        b.emit(str_reg(0, self.frame_reg, address_temp))
        b.emit(ldr(2, self.frame_reg, address_temp))
        if not prefix:
            b.emit(ldr(3, 2))
            b.emit(str_reg(3, self.frame_reg, old_data))
            b.emit(ldr(3, 2, 8))
            b.emit(str_reg(3, self.frame_reg, old_data + 8))
        b.emit(ldr(0, 2))
        b.emit(ldr(1, 2, 8))
        if delta > 0:
            b.emit(add_imm(0, 0, 1))
            no_carry = b.new_label("int128_inc_no_carry")
            b.branch("cbnz", no_carry, register=0)
            b.emit(add_imm(1, 1, 1))
            b.label(no_carry)
        else:
            nonzero = b.new_label("int128_dec_nonzero")
            b.branch("cbnz", nonzero, register=0)
            b.emit(sub_imm(1, 1, 1))
            b.label(nonzero)
            b.emit(sub_imm(0, 0, 1))
        b.emit(str_reg(0, 2))
        b.emit(str_reg(1, 2, 8))
        if prefix:
            b.emit(ldr(0, self.frame_reg, address_temp))
        else:
            self.emit_address_offset(0, self.frame_reg, old_data)
        context.release_temp(3)

    def emit_bitfield_inc_dec(self, context: FunctionContext, expression: Expr,
                              info, delta: int, prefix: bool) -> None:
        """Increment one bitfield without modifying its storage-unit neighbors."""
        b = self.builder
        address_temp = context.alloc_temp()
        old_temp = context.alloc_temp()
        value_temp = context.alloc_temp()
        value_data_temp = context.alloc_temp()

        # Evaluate the member address once.  In particular, r->nchar++ must
        # not turn into an increment of the whole containing uint32_t.
        self.emit_lvalue_address(context, expression)
        b.emit(str_reg(0, self.frame_reg, address_temp))
        b.emit(ldr(0, self.frame_reg, address_temp))
        self.emit_bitfield_load(info)
        b.emit(str_reg(0, self.frame_reg, old_temp))

        b.emit(ldr(0, self.frame_reg, old_temp))
        if delta > 0:
            b.emit(add_imm(0, 0, delta))
        else:
            b.emit(sub_imm(0, 0, -delta))
        b.emit(str_reg(0, self.frame_reg, value_data_temp))
        self.emit_address_offset(0, self.frame_reg, value_data_temp)
        b.emit(str_reg(0, self.frame_reg, value_temp))

        target = Expr("tmp_lvalue", extra={
            "address_temp": address_temp,
            "type": expression.extra.get("type"),
        }, line=expression.line, column=expression.column)
        value = Expr("tmp_value", extra={
            "address_temp": value_temp,
            "type": info[3],
        }, line=expression.line, column=expression.column)
        self.emit_bitfield_store(context, target, value, info,
                                 address_temp=address_temp)
        if not prefix:
            b.emit(ldr(0, self.frame_reg, old_temp))
        context.release_temp()
        context.release_temp()
        context.release_temp()
        context.release_temp()

    def emit_inc_dec(self, context: FunctionContext, expression: Expr, delta: int, prefix: bool) -> None:
        bitfield = self.member_bitfield_info(expression, context)
        if bitfield is not None:
            self.emit_bitfield_inc_dec(context, expression, bitfield, delta, prefix)
            return
        typ = self.resolve_type(expression.extra.get("type"))
        if self.is_int128_type(typ):
            self.emit_int128_inc_dec(context, expression, delta, prefix)
            return
        if typ is not None and typ.kind in {"double", "float"}:
            b = self.builder
            temporary = context.alloc_temp(2)
            self.emit_lvalue_address(context, expression)
            b.emit(str_reg(0, self.frame_reg, temporary))
            self.emit_load_type(typ)
            if not prefix:
                b.emit(str_reg(0, self.frame_reg, temporary + 8))
            if typ.kind == "double":
                b.emit(fmov_d_from_x(1, 0))
                b.emit_many(load_immediate(0, 0x3FF0000000000000))
                b.emit(fmov_d_from_x(0, 0))
                b.emit(fp_register(0x1E602800 if delta > 0 else 0x1E603800, 0, 1, 0))
                b.emit(fmov_x_from_d(0, 0))
            else:
                b.emit(fmov_s_from_w(1, 0))
                b.emit_many(load_immediate(0, 0x3F800000))
                b.emit(fmov_s_from_w(0, 0))
                b.emit(fp_register(0x1E202800 if delta > 0 else 0x1E203800, 0, 1, 0))
                b.emit(fmov_w_from_s(0, 0))
            b.emit(mov_reg(1, 0))
            b.emit(ldr(0, self.frame_reg, temporary))
            self.emit_store_type(typ)
            if prefix:
                b.emit(mov_reg(0, 1))
            else:
                b.emit(ldr(0, self.frame_reg, temporary + 8))
            context.release_temp(2)
            return
        if self.is_double_type(typ):
            self.error("native backend does not yet support floating increment/decrement", expression)
        b = self.builder
        temporary = context.alloc_temp(2)
        self.emit_lvalue_address(context, expression)
        b.emit(str_reg(0, self.frame_reg, temporary))
        self.emit_load_type(expression.extra.get("type"))
        if not prefix:
            b.emit(str_reg(0, self.frame_reg, temporary + 8))
        amount = delta
        typ = self.resolve_type(expression.extra.get("type"))
        dynamic_element = (typ is not None and typ.kind == "pointer" and typ.element is not None and
                           self.is_vla_type(typ.element))
        if dynamic_element:
            address_temp = context.alloc_temp()
            b.emit(str_reg(0, self.frame_reg, address_temp))
            self.emit_vla_size(context, typ.element)
            b.emit_many(load_immediate(1, delta))
            b.emit(mul_reg(0, 0, 1))
            b.emit(ldr(1, self.frame_reg, address_temp))
            b.emit(add_reg(0, 1, 0))
            context.release_temp()
        else:
            if typ is not None and typ.kind == "pointer" and typ.element is not None:
                amount *= self.type_size(typ.element)
            self.emit_address_offset(0, 0, amount)
        b.emit(mov_reg(1, 0))
        b.emit(ldr(0, self.frame_reg, temporary))
        self.emit_store_type(expression.extra.get("type"))
        if prefix:
            b.emit(mov_reg(0, 1))
        else:
            b.emit(ldr(0, self.frame_reg, temporary + 8))
        context.release_temp(2)

    def emit_small_aggregate_argument(self, context: FunctionContext, typ: Type,
                                      destination: int, storage_size: int) -> None:
        """Copy an aggregate value into its aligned outgoing argument slots."""
        b = self.builder
        size = self.type_size(typ)
        # Padding in the final eightbyte is unspecified by the ABI.  Zeroing
        # the whole temporary area keeps partial-register copies deterministic.
        b.emit_many(load_immediate(2, 0))
        for chunk in range(0, storage_size, 8):
            b.emit(str_reg(2, self.frame_reg, destination + chunk))
        b.emit(mov_reg(1, 0))  # aggregate expressions produce an address in x0
        full_chunks = size // 8
        for chunk in range(full_chunks):
            b.emit(ldr(2, 1, chunk * 8))
            b.emit(str_reg(2, self.frame_reg, destination + chunk * 8))
        tail = size - full_chunks * 8
        if tail:
            self.emit_address_offset(3, self.frame_reg, destination + full_chunks * 8)
            for byte in range(tail):
                b.emit(0x39400000 | ((full_chunks * 8 + byte) << 10) | (1 << 5) | 2)
                b.emit(0x39000000 | (byte << 10) | (3 << 5) | 2)

    def emit_aggregate_copy(self, context: FunctionContext, typ: Type, destination: int, source: int) -> None:
        b = self.builder
        b.emit(ldr(1, self.frame_reg, destination))
        b.emit(ldr(2, self.frame_reg, source))
        size = self.type_size(typ)
        offset = 0
        while offset + 8 <= size:
            b.emit(ldr(4, 2, offset))
            b.emit(str_reg(4, 1, offset))
            offset += 8
        while offset < size:
            b.emit(0x39400000 | (offset << 10) | (2 << 5) | 4)  # ldrb w4
            b.emit(0x39000000 | (offset << 10) | (1 << 5) | 4)  # strb w4
            offset += 1
        b.emit(mov_reg(0, 1))

    def emit_assignment(self, context: FunctionContext, expression: Expr) -> None:
        target, value = expression.children
        op = expression.value
        b = self.builder
        if op != "=" and self.member_bitfield_info(target, context) is not None:
            binary = Expr("binary", op[:-1], [target, value],
                          extra=dict(expression.extra), line=expression.line, column=expression.column)
            assignment = Expr("assign", "=", [target, binary],
                              extra=dict(expression.extra), line=expression.line, column=expression.column)
            self.emit_assignment(context, assignment)
            return
        if op != "=":
            # targets such as *p++ have exactly one side effect.
            address_temp = context.alloc_temp()
            self.emit_lvalue_address(context, target)
            b.emit(str_reg(0, self.frame_reg, address_temp))
            target_type = self.expression_type(context, target)
            target_ref = Expr("tmp_lvalue", extra={"address_temp": address_temp, "type": target_type},
                              line=target.line, column=target.column)
            value_ref = Expr("tmp_value", extra={"address_temp": address_temp, "type": target_type},
                             line=target.line, column=target.column)
            binary = Expr("binary", op[:-1], [value_ref, value],
                          extra=dict(expression.extra),
                          line=expression.line, column=expression.column)
            assignment = Expr("assign", "=", [target_ref, binary],
                              extra=dict(expression.extra),
                              line=expression.line, column=expression.column)
            self.emit_assignment(context, assignment)
            context.release_temp()
            return
        target_type = self.resolve_type(self.expression_type(context, target))
        if target_type is not None and target_type.kind in {"struct", "union"}:
            if not self.is_int128_type(target_type) and value.kind not in {"name", "member", "subscript", "unary", "call", "conditional", "assign", "compound_literal", "binary", "cast"}:
                self.error("native backend currently copies aggregates from an lvalue only", expression)
            temporary = context.alloc_temp(2)
            value_expression = value
            if self.is_int128_type(target_type) and not self.is_int128_type(value.extra.get("type")):
                value_expression = Expr("cast", target_type, [value],
                                        extra={"resolved_type": target_type, "type": target_type},
                                        line=value.line, column=value.column)
            self.emit_expr(context, value_expression)
            b.emit(str_reg(0, self.frame_reg, temporary + 8))
            self.emit_lvalue_address(context, target)
            b.emit(str_reg(0, self.frame_reg, temporary))
            self.emit_aggregate_copy(context, target_type, temporary, temporary + 8)
            context.release_temp(2)
            return
        bitfield = self.member_bitfield_info(target, context)
        if bitfield is not None:
            self.emit_bitfield_store(context, target, value, bitfield)
            return
        temporary = context.alloc_temp()
        self.emit_expr(context, value)
        if self.is_int128_type(value.extra.get("type")) and not self.is_int128_type(target_type):
            b.emit(ldr(0, 0))  # implicit conversion uses the low limb
        if self.is_double_type(target_type):
            self.emit_to_double(value.extra.get("type"))
        else:
            self.emit_from_double(target_type, value.extra.get("type"))
        b.emit(str_reg(0, self.frame_reg, temporary))
        self.emit_lvalue_address(context, target)
        b.emit(ldr(1, self.frame_reg, temporary))
        target_type = self.expression_type(context, target)
        self.emit_store_type(target_type)
        b.emit(mov_reg(0, 1))
        self.normalize_integer(target_type)
        context.release_temp()
        return

    def emit_int128_operand(self, context: FunctionContext, expression: Expr, destination: int) -> None:
        """Materialize an integer or __int128 operand as two 64-bit limbs."""
        b = self.builder
        typ = self.resolve_type(expression.extra.get("type"))
        if self.is_int128_type(typ):
            # Aggregate expressions produce an address in x0.
            self.emit_expr(context, expression)
            b.emit(ldr(2, 0))
            b.emit(str_reg(2, self.frame_reg, destination))
            b.emit(ldr(2, 0, 8))
            b.emit(str_reg(2, self.frame_reg, destination + 8))
            return
        self.emit_expr(context, expression)
        if self.is_floating_type(typ):
            integer_type = Type("long_long", signed=typ.signed is not False)
            self.emit_from_double(integer_type, typ)
            signed = integer_type.signed is not False
        else:
            signed = typ is not None and typ.signed is not False and typ.kind not in {"pointer", "array"}
        b.emit(str_reg(0, self.frame_reg, destination))
        if signed:
            b.emit_many(load_immediate(1, 63))
            b.emit(asrv(1, 0, 1))
        else:
            b.emit_many(load_immediate(1, 0))
        b.emit(str_reg(1, self.frame_reg, destination + 8))

    def emit_int128_binary(self, context: FunctionContext, expression: Expr) -> None:
        """Evaluate a 128-bit value in frame storage and return its address."""
        b = self.builder
        left, right = expression.children
        left_data = context.alloc_temp(2)
        right_data = context.alloc_temp(2)
        result_data = context.alloc_temp(2)
        self.emit_int128_operand(context, left, left_data)
        self.emit_int128_operand(context, right, right_data)
        b.emit(ldr(0, self.frame_reg, left_data))
        b.emit(ldr(1, self.frame_reg, left_data + 8))
        b.emit(ldr(2, self.frame_reg, right_data))
        b.emit(ldr(3, self.frame_reg, right_data + 8))
        op = expression.value
        if op in {"+", "-"}:
            carry_done = b.new_label("int128_carry_done")
            no_carry = b.new_label("int128_no_carry")
            if op == "+":
                b.emit(add_reg(4, 0, 2))
                b.emit(cmp_reg(4, 0))
            else:
                b.emit(sub_reg(4, 0, 2))
                b.emit(cmp_reg(0, 2))
            # HS means no unsigned carry for addition and no borrow for
            # subtraction in the comparisons above.
            b.branch("cond", no_carry, condition=2)
            b.emit_many(load_immediate(6, 1))
            b.branch("b", carry_done)
            b.label(no_carry)
            b.emit_many(load_immediate(6, 0))
            b.label(carry_done)
            if op == "+":
                b.emit(add_reg(1, 1, 3))
                b.emit(add_reg(1, 1, 6))
            else:
                b.emit(sub_reg(1, 1, 3))
                b.emit(sub_reg(1, 1, 6))
            b.emit(mov_reg(0, 4))
        elif op == "*":
            # Modulo 2^128, only the low half of the two cross products and
            # the high half of the low 64x64 product contribute to the result.
            b.emit(mul_reg(4, 0, 2))
            b.emit(umulh(5, 0, 2))
            b.emit(mul_reg(6, 0, 3))
            b.emit(mul_reg(7, 1, 2))
            b.emit(add_reg(1, 5, 6))
            b.emit(add_reg(1, 1, 7))
            b.emit(mov_reg(0, 4))
        elif op in {"&", "|", "^"}:
            operation = {"&": and_reg, "|": or_reg, "^": eor_reg}[op]
            b.emit(operation(0, 0, 2))
            b.emit(operation(1, 1, 3))
        elif op in {"<<", ">>"}:
            unsigned = self.resolve_type(expression.extra.get("type")).signed is False
            loop = b.new_label("int128_shift_loop")
            done = b.new_label("int128_shift_done")
            b.label(loop)
            b.branch("cbz", done, register=2)
            b.emit_many(load_immediate(3, 1))
            if op == "<<":
                b.emit(lslv(4, 0, 3))       # new low limb
                b.emit_many(load_immediate(5, 63))
                b.emit(lsrv(6, 0, 5))       # old low limb's top bit
                b.emit(lslv(7, 1, 3))       # high limb shifted left
                b.emit(or_reg(7, 7, 6))
                b.emit(mov_reg(0, 4))
                b.emit(mov_reg(1, 7))
            else:
                if unsigned:
                    b.emit(lsrv(4, 1, 3))
                else:
                    b.emit(asrv(4, 1, 3))
                b.emit_many(load_immediate(5, 63))
                b.emit(lslv(6, 1, 5))
                b.emit(lsrv(7, 0, 3))
                b.emit(or_reg(7, 7, 6))
                b.emit(mov_reg(0, 7))
                b.emit(mov_reg(1, 4))
            b.emit(sub_imm(2, 2, 1))
            b.branch("b", loop)
            b.label(done)
        else:
            self.error(f"native backend does not yet support 128-bit operator '{op}'", expression)
        b.emit(str_reg(0, self.frame_reg, result_data))
        b.emit(str_reg(1, self.frame_reg, result_data + 8))
        self.emit_address_offset(0, self.frame_reg, result_data)
        context.release_temp(6)

    def emit_int128_negate_memory(self, context: FunctionContext, slot: int) -> None:
        b = self.builder
        borrow_zero = b.new_label("int128_borrow_zero")
        borrow_done = b.new_label("int128_borrow_done")
        b.emit(ldr(0, self.frame_reg, slot))
        b.emit(ldr(1, self.frame_reg, slot + 8))
        b.emit(sub_reg(2, XZR, 0))
        b.branch("cbz", borrow_zero, register=0)
        b.emit_many(load_immediate(3, 1))
        b.branch("b", borrow_done)
        b.label(borrow_zero)
        b.emit_many(load_immediate(3, 0))
        b.label(borrow_done)
        b.emit(sub_reg(1, XZR, 1))
        b.emit(sub_reg(1, 1, 3))
        b.emit(str_reg(2, self.frame_reg, slot))
        b.emit(str_reg(1, self.frame_reg, slot + 8))

    def emit_int128_divmod(self, context: FunctionContext, expression: Expr) -> None:
        """Signed truncation and remainder via unsigned 128-bit long division."""
        b = self.builder
        left, right = expression.children
        left_data = context.alloc_temp(2)
        right_data = context.alloc_temp(2)
        result_data = context.alloc_temp(2)
        left_negative = context.alloc_temp()
        right_negative = context.alloc_temp()
        self.emit_int128_operand(context, left, left_data)
        self.emit_int128_operand(context, right, right_data)
        result_type = self.resolve_type(expression.extra.get("type"))
        signed = result_type is not None and result_type.signed is not False
        if signed:
            b.emit_many(load_immediate(1, 63))
            b.emit(ldr(0, self.frame_reg, left_data + 8))
            b.emit(lsrv(0, 0, 1))
            b.emit(str_reg(0, self.frame_reg, left_negative))
            b.emit(ldr(0, self.frame_reg, right_data + 8))
            b.emit(lsrv(0, 0, 1))
            b.emit(str_reg(0, self.frame_reg, right_negative))
        for data, negative in ((left_data, left_negative), (right_data, right_negative)):
            if signed:
                skip = b.new_label("int128_magnitude_done")
                b.emit(ldr(0, self.frame_reg, negative))
                b.branch("cbz", skip, register=0)
                self.emit_int128_negate_memory(context, data)
                b.label(skip)
        # x0/x1 remainder, x2/x3 quotient, x6/x7 dividend work,
        # x8/x9 divisor, x4 remaining input bits.
        for register in (0, 1, 2, 3):
            b.emit_many(load_immediate(register, 0))
        b.emit(ldr(6, self.frame_reg, left_data))
        b.emit(ldr(7, self.frame_reg, left_data + 8))
        b.emit(ldr(8, self.frame_reg, right_data))
        b.emit(ldr(9, self.frame_reg, right_data + 8))
        b.emit_many(load_immediate(4, 128))
        b.emit_many(load_immediate(14, 1))
        b.emit_many(load_immediate(15, 63))
        loop = b.new_label("int128_div_loop")
        done = b.new_label("int128_div_done")
        subtract = b.new_label("int128_div_subtract")
        no_subtract = b.new_label("int128_div_no_subtract")
        no_borrow = b.new_label("int128_div_no_borrow")
        borrow_done = b.new_label("int128_div_borrow_done")
        quotient_done = b.new_label("int128_div_quotient_done")
        b.label(loop)
        b.branch("cbz", done, register=4)
        # Bring the next dividend bit into the remainder and shift quotient.
        b.emit(lsrv(12, 7, 15))
        b.emit(lsrv(10, 6, 15))
        b.emit(lslv(6, 6, 14))
        b.emit(lslv(7, 7, 14))
        b.emit(or_reg(7, 7, 10))
        b.emit(lsrv(13, 0, 15))
        b.emit(lslv(0, 0, 14))
        b.emit(or_reg(0, 0, 12))
        b.emit(lslv(1, 1, 14))
        b.emit(or_reg(1, 1, 13))
        b.emit(cmp_reg(1, 9))
        b.branch("cond", subtract, condition=8)  # unsigned high >
        b.branch("cond", no_subtract, condition=1)
        b.emit(cmp_reg(0, 8))
        b.branch("cond", subtract, condition=2)  # unsigned low >=
        b.branch("b", no_subtract)
        b.label(subtract)
        b.emit(sub_reg(10, 0, 8))
        b.emit(cmp_reg(0, 8))
        b.branch("cond", no_borrow, condition=2)
        b.emit_many(load_immediate(16, 1))
        b.branch("b", borrow_done)
        b.label(no_borrow)
        b.emit_many(load_immediate(16, 0))
        b.label(borrow_done)
        b.emit(sub_reg(1, 1, 9))
        b.emit(sub_reg(1, 1, 16))
        b.emit(mov_reg(0, 10))
        b.emit(lsrv(10, 2, 15))
        b.emit(lslv(2, 2, 14))
        b.emit(lslv(3, 3, 14))
        b.emit(or_reg(3, 3, 10))
        b.emit(add_imm(2, 2, 1))
        b.branch("b", quotient_done)
        b.label(no_subtract)
        b.emit(lsrv(10, 2, 15))
        b.emit(lslv(2, 2, 14))
        b.emit(lslv(3, 3, 14))
        b.emit(or_reg(3, 3, 10))
        b.label(quotient_done)
        b.emit(sub_imm(4, 4, 1))
        b.branch("b", loop)
        b.label(done)
        if expression.value == "/":
            b.emit(mov_reg(0, 2))
            b.emit(mov_reg(1, 3))
        b.emit(str_reg(0, self.frame_reg, result_data))
        b.emit(str_reg(1, self.frame_reg, result_data + 8))
        if signed:
            if expression.value == "/":
                b.emit(ldr(2, self.frame_reg, left_negative))
                b.emit(ldr(3, self.frame_reg, right_negative))
                b.emit(eor_reg(2, 2, 3))
                sign_register = 2
            else:
                b.emit(ldr(0, self.frame_reg, left_negative))
                sign_register = 0
            skip_sign = b.new_label("int128_div_sign_done")
            b.branch("cbz", skip_sign, register=sign_register)
            self.emit_int128_negate_memory(context, result_data)
            b.label(skip_sign)
        self.emit_address_offset(0, self.frame_reg, result_data)
        context.release_temp(8)

    def emit_int128_compare(self, context: FunctionContext, expression: Expr) -> None:
        b = self.builder
        left, right = expression.children
        left_data = context.alloc_temp(2)
        right_data = context.alloc_temp(2)
        self.emit_int128_operand(context, left, left_data)
        self.emit_int128_operand(context, right, right_data)
        b.emit(ldr(0, self.frame_reg, left_data))
        b.emit(ldr(1, self.frame_reg, left_data + 8))
        b.emit(ldr(2, self.frame_reg, right_data))
        b.emit(ldr(3, self.frame_reg, right_data + 8))
        comparison_type = self.resolve_type(expression.extra.get("comparison_type"))
        unsigned = comparison_type is not None and comparison_type.signed is False
        if comparison_type is None:
            unsigned = any(typ is not None and typ.signed is False for typ in
                           (self.resolve_type(left.extra.get("type")), self.resolve_type(right.extra.get("type"))))
        less = b.new_label("int128_compare_less")
        greater = b.new_label("int128_compare_greater")
        equal = b.new_label("int128_compare_equal")
        decided = b.new_label("int128_compare_decided")
        b.emit(cmp_reg(1, 3))
        if unsigned:
            b.branch("cond", less, condition=3)   # unsigned low
            b.branch("cond", greater, condition=8)
        else:
            b.branch("cond", less, condition=11)  # signed high
            b.branch("cond", greater, condition=12)
        b.emit(cmp_reg(0, 2))
        b.branch("cond", less, condition=3)       # low limbs are unsigned
        b.branch("cond", greater, condition=8)
        b.label(equal)
        b.emit_many(load_immediate(4, 0))
        b.branch("b", decided)
        b.label(less)
        b.emit_many(load_immediate(4, -1))
        b.branch("b", decided)
        b.label(greater)
        b.emit_many(load_immediate(4, 1))
        b.label(decided)
        b.emit_many(load_immediate(5, 0))
        b.emit(cmp_reg(4, 5))
        true_label = b.new_label("int128_compare_true")
        end = b.new_label("int128_compare_end")
        conditions = {"==": 0, "!=": 1, "<": 11, "<=": 13, ">": 12, ">=": 10}
        b.branch("cond", true_label, condition=conditions[expression.value])
        b.emit_many(load_immediate(0, 0))
        b.branch("b", end)
        b.label(true_label)
        b.emit_many(load_immediate(0, 1))
        b.label(end)
        context.release_temp(4)

    def emit_binary(self, context: FunctionContext, expression: Expr) -> None:
        op = expression.value
        left, right = expression.children
        b = self.builder
        if op in {"/", "%"} and (
                self.is_int128_type(expression.extra.get("type")) or
                self.is_int128_type(left.extra.get("type")) or
                self.is_int128_type(right.extra.get("type"))):
            self.emit_int128_divmod(context, expression)
            return
        if op in {"==", "!=", "<", "<=", ">", ">="} and (
                self.is_int128_type(left.extra.get("type")) or
                self.is_int128_type(right.extra.get("type"))):
            self.emit_int128_compare(context, expression)
            return
        if op in {"+", "-", "*", "&", "|", "^", "<<", ">>"} and (
                self.is_int128_type(expression.extra.get("type")) or
                self.is_int128_type(left.extra.get("type")) or
                self.is_int128_type(right.extra.get("type"))):
            self.emit_int128_binary(context, expression)
            return
        if self.is_float_expression(expression) and not self.is_double_expression(expression) and op not in {",", "&&", "||"}:
            self.emit_float_binary(context, expression)
            return
        if self.is_double_expression(expression) and op not in {",", "&&", "||"}:
            self.emit_double_binary(context, expression)
            return
        if op == ",":
            self.emit_expr(context, left)
            self.emit_expr(context, right)
            return
        if op in {"&&", "||"}:
            false_label = b.new_label("logical_false")
            true_label = b.new_label("logical_true")
            end = b.new_label("logical_end")
            self.emit_truth(context, left)
            if op == "&&":
                b.branch("cbz", false_label, register=0)
                self.emit_truth(context, right)
                b.branch("cbz", false_label, register=0)
                b.emit_many(load_immediate(0, 1))
                b.branch("b", end)
                b.label(false_label)
                b.emit_many(load_immediate(0, 0))
                b.label(end)
            else:
                b.branch("cbnz", true_label, register=0)
                self.emit_truth(context, right)
                b.branch("cbz", false_label, register=0)
                b.label(true_label)
                b.emit_many(load_immediate(0, 1))
                b.branch("b", end)
                b.label(false_label)
                b.emit_many(load_immediate(0, 0))
                b.label(end)
            return
        temporary = context.alloc_temp()
        comparison_type = self.resolve_type(expression.extra.get("comparison_type")) if op in {
            "==", "!=", "<", "<=", ">", ">="} else None
        self.emit_expr(context, left)
        if comparison_type is not None and self.is_integer_type(comparison_type):
            self.normalize_integer(left.extra.get("type"))
            self.normalize_integer(comparison_type)
        b.emit(str_reg(0, self.frame_reg, temporary))
        self.emit_expr(context, right)
        if comparison_type is not None and self.is_integer_type(comparison_type):
            self.normalize_integer(right.extra.get("type"))
            self.normalize_integer(comparison_type)
        b.emit(ldr(1, self.frame_reg, temporary))
        context.release_temp()

        left_element = self.pointer_element(left)
        right_element = self.pointer_element(right)
        pointer_difference = op == "-" and left_element is not None and right_element is not None
        if op in {"+", "-"}:
            if left_element is not None and right_element is None:
                self.scale_pointer_operand(context, 0, left_element,
                                           self.vla_suffix_slot(context, left, element=True))
            elif op == "+" and right_element is not None and left_element is None:
                self.scale_pointer_operand(context, 1, right_element,
                                           self.vla_suffix_slot(context, right, element=True))

        if op == "+":
            b.emit(add_reg(0, 1, 0))
        elif op == "-":
            b.emit(sub_reg(0, 1, 0))
        elif op == "*":
            b.emit(mul_reg(0, 1, 0))
        elif op == "&":
            b.emit(and_reg(0, 1, 0))
        elif op == "|":
            b.emit(or_reg(0, 1, 0))
        elif op == "^":
            b.emit(eor_reg(0, 1, 0))
        elif op in {"==", "!=", "<", "<=", ">", ">="}:
            left_type = self.resolve_type(left.extra.get("type"))
            right_type = self.resolve_type(right.extra.get("type"))
            if comparison_type is not None and self.is_integer_type(comparison_type):
                unsigned = comparison_type.signed is False
            else:
                unsigned = any(
                    typ is not None and (typ.signed is False or typ.kind in {"pointer", "array"})
                    for typ in (left_type, right_type)
                )
            conditions = ({"==": 0, "!=": 1, "<": 3, "<=": 9, ">": 8, ">=": 2}
                          if unsigned else
                          {"==": 0, "!=": 1, "<": 11, "<=": 13, ">": 12, ">=": 10})
            true_label = b.new_label("compare_true")
            end = b.new_label("compare_end")
            b.emit(cmp_reg(1, 0))
            b.branch("cond", true_label, condition=conditions[op])
            b.emit_many(load_immediate(0, 0))
            b.branch("b", end)
            b.label(true_label)
            b.emit_many(load_immediate(0, 1))
            b.label(end)
        elif op in {"/", "%", "<<", ">>"}:
            result_type = self.resolve_type(expression.extra.get("type"))
            unsigned = result_type is not None and result_type.signed is False
            if op in {"/", "%"}:
                base = 0x9AC00800 if unsigned else 0x9AC00C00
                if op == "/":
                    b.emit(base | (1 << 5))  # sdiv/udiv x0, x1, x0
                else:
                    b.emit(base | (1 << 5) | 2)  # quotient in x2
                    b.emit(mul_reg(2, 2, 0))
                    b.emit(sub_reg(0, 1, 2))
            else:
                if op == "<<":
                    base = 0x9AC02000
                else:
                    base = 0x9AC02400 if unsigned else 0x9AC02800
                b.emit(base | (1 << 5))  # variable shift x0, x1, x0
            self.normalize_integer(result_type)
        else:
            self.error(f"native backend does not yet support binary operator '{op}'", expression)

        if pointer_difference:
            size_slot = self.vla_suffix_slot(context, left, element=True)
            if size_slot is not None:
                b.emit(ldr(2, self.frame_reg, size_slot))
                b.emit(rr(0x9AC00C00, 0, 0, 2))  # sdiv x0, x0, x2
            elif self.is_vla_type(left_element):
                temporary = context.alloc_temp()
                b.emit(str_reg(0, self.frame_reg, temporary))
                self.emit_vla_size(context, left_element)
                b.emit(mov_reg(2, 0))
                b.emit(ldr(0, self.frame_reg, temporary))
                context.release_temp()
                b.emit(rr(0x9AC00C00, 0, 0, 2))
            else:
                size = self.type_size(left_element)
                if size != 1:
                    b.emit_many(load_immediate(2, size))
                    b.emit(rr(0x9AC00C00, 0, 0, 2))  # sdiv x0, x0, x2
        if op in {"+", "-", "*", "&", "|", "^"} and not pointer_difference:
            self.normalize_integer(expression.extra.get("type"))

    def emit_va_builtin(self, context: FunctionContext, expression: Expr) -> None:
        name = expression.children[0].value
        b = self.builder
        if name == "__builtin_va_end":
            return
        if name == "__builtin_va_start":
            if context.va_entry_slot is None:
                self.error("va_start used in a non-variadic native function", expression)
            temporary = context.alloc_temp()
            self.emit_lvalue_address(context, expression.children[1])
            b.emit(str_reg(0, self.frame_reg, temporary))
            b.emit(ldr(1, self.frame_reg, context.va_entry_slot))
            if context.va_stack_offset:
                self.emit_address_offset(1, 1, context.va_stack_offset)
            b.emit(ldr(0, self.frame_reg, temporary))
            b.emit(str_reg(1, 0))
            context.release_temp()
            return
        if name == "__builtin_va_copy":
            temporary = context.alloc_temp()
            self.emit_expr(context, expression.children[2])
            b.emit(str_reg(0, self.frame_reg, temporary))
            self.emit_lvalue_address(context, expression.children[1])
            b.emit(ldr(1, self.frame_reg, temporary))
            b.emit(str_reg(1, 0))
            context.release_temp()
            return
        self.error(f"unsupported native vararg built-in '{name}'", expression)

    def emit_aggregate_copy_registers(self, source: int, destination: int, size: int) -> None:
        b = self.builder
        chunk = 0
        while chunk < size:
            amount = min(2048, size - chunk)
            for offset in range(0, amount, 8):
                if offset + 8 <= amount:
                    b.emit(ldr(3, source, offset))
                    b.emit(str_reg(3, destination, offset))
                else:
                    for byte in range(offset, amount):
                        b.emit(0x39400000 | (byte << 10) | (source << 5) | 3)
                        b.emit(0x39000000 | (byte << 10) | (destination << 5) | 3)
            chunk += amount
            if chunk < size:
                self.emit_address_offset(source, source, amount)
                self.emit_address_offset(destination, destination, amount)

    def emit_aggregate_va_arg(self, context: FunctionContext, expression: Expr, typ: Type) -> None:
        size = self.type_size(typ)
        destination_count = (size + 7) // 8
        temporary = context.alloc_temp(3)
        destination = context.alloc_temp(destination_count)
        b = self.builder
        argument = expression.children[0]
        self.emit_expr(context, argument)
        b.emit(str_reg(0, self.frame_reg, temporary))
        self.emit_lvalue_address(context, argument)
        b.emit(str_reg(0, self.frame_reg, temporary + 8))
        b.emit(ldr(2, self.frame_reg, temporary))
        if size > 16:
            b.emit(ldr(2, 2))
        self.emit_address_offset(1, self.frame_reg, destination)
        chunk = 0
        while chunk < size:
            amount = min(2048, size - chunk)
            for offset in range(0, amount, 8):
                if offset + 8 <= amount:
                    b.emit(ldr(3, 2, offset))
                    b.emit(str_reg(3, 1, offset))
                else:
                    for byte in range(offset, amount):
                        b.emit(0x39400000 | (byte << 10) | (2 << 5) | 3)
                        b.emit(0x39000000 | (byte << 10) | (1 << 5) | 3)
            chunk += amount
            if chunk < size:
                self.emit_address_offset(2, 2, amount)
                self.emit_address_offset(1, 1, amount)
        b.emit(ldr(0, self.frame_reg, temporary))
        self.emit_address_offset(0, 0, 8 if size > 16 else self.align(size, 8))
        b.emit(ldr(2, self.frame_reg, temporary + 8))
        b.emit(str_reg(0, 2))
        self.emit_address_offset(0, self.frame_reg, destination)
        context.release_temp(destination_count)
        context.release_temp(3)

    def emit_va_arg(self, context: FunctionContext, expression: Expr) -> None:
        typ = self.resolve_type(expression.extra.get("resolved_type_name", expression.extra["type_name"]))
        if typ is not None and typ.kind in {"struct", "union", "array"}:
            self.emit_aggregate_va_arg(context, expression, typ)
            return
        argument = expression.children[0]
        b = self.builder
        temporary = context.alloc_temp(3)
        self.emit_expr(context, argument)
        b.emit(str_reg(0, self.frame_reg, temporary))
        self.emit_lvalue_address(context, argument)
        b.emit(str_reg(0, self.frame_reg, temporary + 8))
        b.emit(ldr(0, self.frame_reg, temporary))
        self.emit_load_type(typ)
        b.emit(mov_reg(1, 0))
        b.emit(ldr(0, self.frame_reg, temporary))
        b.emit(add_imm(0, 0, 8))
        b.emit(ldr(2, self.frame_reg, temporary + 8))
        b.emit(str_reg(0, 2))
        b.emit(mov_reg(0, 1))
        context.release_temp(3)

    def emit_atomic_rmw(self, context: FunctionContext, expression: Expr,
                        name: str, target: Type, base: int) -> None:
        b = self.builder
        size = self.type_size(target)
        operation = name.replace("__atomic_", "", 1)
        returns_old = operation == "exchange_n"
        if operation != "exchange_n":
            if operation.startswith("fetch_"):
                returns_old = True
                operation = operation[6:]
            elif operation.endswith("_fetch"):
                operation = operation.removesuffix("_fetch")
            else:
                self.error(f"unsupported atomic operation '{name}'", expression)
        b.emit(ldr(3, self.frame_reg, base))
        if size == 4:
            b.emit(load_w(1, self.frame_reg, base + 8))
        else:
            b.emit(ldr(1, self.frame_reg, base + 8))
        retry = b.new_label("atomic_retry")
        b.label(retry)
        b.emit(ldaxr(0, 3, size))
        if operation == "exchange_n":
            b.emit(mov_reg(4, 1))
        else:
            b.emit(mov_reg(4, 0))
            if operation == "add":
                b.emit(add_reg(4, 4, 1))
            elif operation == "sub":
                b.emit(sub_reg(4, 4, 1))
            elif operation == "or":
                b.emit(or_reg(4, 4, 1))
            elif operation == "xor":
                b.emit(eor_reg(4, 4, 1))
            elif operation == "and":
                b.emit(and_reg(4, 4, 1))
            elif operation == "nand":
                b.emit(and_reg(4, 4, 1))
                b.emit_many(load_immediate(1, -1))
                b.emit(eor_reg(4, 4, 1))
            else:
                self.error(f"unsupported atomic operation '{name}'", expression)
        b.emit(stlxr(2, 4, 3, size))
        b.branch("cbnz", retry, register=2)
        if not returns_old:
            b.emit(mov_reg(0, 4))
        self.normalize_integer(target)
        context.release_temp(len(expression.children) - 1)

    def emit_atomic_compare_exchange(self, context: FunctionContext, expression: Expr,
                                     target: Type, base: int) -> None:
        b = self.builder
        size = self.type_size(target)
        b.emit(ldr(3, self.frame_reg, base))
        b.emit(ldr(5, self.frame_reg, base + 8))
        if size == 4:
            b.emit(load_w(4, self.frame_reg, base + 16))
        else:
            b.emit(ldr(4, self.frame_reg, base + 16))
        self.emit_load_unit(1, 5, size)
        retry = b.new_label("atomic_cas_retry")
        retry_update = b.new_label("atomic_cas_retry_update")
        mismatch = b.new_label("atomic_cas_mismatch")
        end = b.new_label("atomic_cas_end")
        b.label(retry)
        b.emit(ldaxr(0, 3, size))
        b.emit(cmp_reg(0, 1))
        b.branch("cond", mismatch, condition=1)
        b.emit(stlxr(2, 4, 3, size))
        b.branch("cbnz", retry_update, register=2)
        b.emit_many(load_immediate(0, 1))
        b.branch("b", end)
        b.label(retry_update)
        # A failed exclusive store means another processor changed the object.
        # Publish the observed value in *expected and retry the comparison.
        self.emit_store_unit(0, 5, size)
        b.emit(mov_reg(1, 0))
        b.branch("b", retry)
        b.label(mismatch)
        self.emit_store_unit(0, 5, size)
        b.emit_many(load_immediate(0, 0))
        b.label(end)
        context.release_temp(len(expression.children) - 1)

    def emit_atomic_builtin(self, context: FunctionContext, expression: Expr) -> None:
        from .checker import ATOMIC_INT_BUILTINS, ATOMIC_VALUE_BUILTINS, ATOMIC_VOID_BUILTINS
        b = self.builder
        name = expression.children[0].value
        args = expression.children[1:]
        if name == "__sync_synchronize":
            b.emit(0xD5033FBF)  # dmb sy
            return
        if not args:
            self.error("atomic builtin requires an object argument", expression)
        base = context.alloc_temp(len(args))
        for index, arg in enumerate(args):
            self.emit_expr(context, arg)
            b.emit(str_reg(0, self.frame_reg, base + index * 8))
        pointer_type = self.resolve_type(args[0].extra.get("type"))
        target = self.resolve_type(pointer_type.element) if pointer_type is not None and pointer_type.kind == "pointer" else Type("int", signed=True)
        if target is None:
            self.error("atomic builtin requires a scalar object", expression)
        ptr = base
        atomic_name = name
        if atomic_name == "__sync_lock_test_and_set":
            atomic_name = "__atomic_exchange_n"
        elif atomic_name.startswith("__sync_fetch_"):
            atomic_name = atomic_name.replace("__sync_", "__atomic_", 1)
        atomic_size = self.type_size(target)
        if atomic_size in {4, 8}:
            if atomic_name == "__atomic_compare_exchange_n":
                self.emit_atomic_compare_exchange(context, expression, target, ptr)
                return
            if atomic_name in ATOMIC_VALUE_BUILTINS and atomic_name != "__atomic_load_n":
                self.emit_atomic_rmw(context, expression, atomic_name, target, ptr)
                return
        if name == "__atomic_store_n" and target.kind in {"struct", "union"}:
            destination = context.alloc_temp()
            source = context.alloc_temp()
            b.emit(ldr(0, self.frame_reg, ptr))
            b.emit(str_reg(0, self.frame_reg, destination))
            b.emit(ldr(0, self.frame_reg, base + 8))
            b.emit(str_reg(0, self.frame_reg, source))
            self.emit_aggregate_copy(context, target, destination, source)
            context.release_temp()
            context.release_temp()
            context.release_temp(len(args))
            return
        if target.kind in {"struct", "union", "array", "function"}:
            self.error("atomic builtin requires a scalar object", expression)
        if name == "__sync_lock_release":
            b.emit(ldr(0, self.frame_reg, ptr))
            b.emit_many(load_immediate(1, 0))
            if self.type_size(target) in {4, 8}:
                b.emit(stlr(1, 0, self.type_size(target)))
            else:
                self.emit_store_type(target)
            context.release_temp(len(args))
            return
        if name == "__sync_lock_test_and_set":
            name = "__atomic_exchange_n"
        elif name.startswith("__sync_fetch_"):
            name = name.replace("__sync_", "__atomic_", 1)
        if name in ATOMIC_VOID_BUILTINS:
            if name == "__atomic_store_n":
                b.emit(ldr(0, self.frame_reg, ptr))
                b.emit(ldr(1, self.frame_reg, base + 8))
                if self.type_size(target) in {4, 8}:
                    b.emit(stlr(1, 0, self.type_size(target)))
                else:
                    self.emit_store_type(target)
            elif name == "__atomic_thread_fence":
                b.emit(0xD5033FBF)  # dmb sy
            # Signal fences and relaxed operations need no hardware instruction.
            context.release_temp(len(args))
            return
        if name == "__atomic_is_lock_free":
            b.emit_many(load_immediate(0, 1))
            context.release_temp(len(args))
            return
        if name == "__atomic_load_n":
            b.emit(ldr(0, self.frame_reg, ptr))
            if self.type_size(target) in {4, 8}:
                b.emit(ldar(0, 0, self.type_size(target)))
                self.normalize_integer(target)
            else:
                self.emit_load_type(target)
                self.normalize_integer(target)
            context.release_temp(len(args))
            return
        if name == "__atomic_exchange_n":
            old = context.alloc_temp()
            b.emit(ldr(0, self.frame_reg, ptr))
            self.emit_load_type(target)
            b.emit(str_reg(0, self.frame_reg, old))
            b.emit(ldr(0, self.frame_reg, ptr))
            b.emit(ldr(1, self.frame_reg, base + 8))
            self.emit_store_type(target)
            b.emit(ldr(0, self.frame_reg, old))
            self.normalize_integer(target)
            context.release_temp()
            context.release_temp(len(args))
            return
        if name == "__atomic_compare_exchange_n":
            current = context.alloc_temp()
            expected = context.alloc_temp()
            b.emit(ldr(0, self.frame_reg, ptr))
            self.emit_load_type(target)
            b.emit(str_reg(0, self.frame_reg, current))
            b.emit(ldr(0, self.frame_reg, base + 8))
            self.emit_load_type(target)
            b.emit(str_reg(0, self.frame_reg, expected))
            b.emit(ldr(0, self.frame_reg, current))
            b.emit(ldr(1, self.frame_reg, expected))
            b.emit(cmp_reg(0, 1))
            equal = b.new_label("atomic_equal")
            end = b.new_label("atomic_compare_end")
            b.branch("cond", equal, condition=0)
            b.emit(ldr(0, self.frame_reg, base + 8))
            b.emit(ldr(1, self.frame_reg, current))
            self.emit_store_type(target)
            b.emit_many(load_immediate(0, 0))
            b.branch("b", end)
            b.label(equal)
            b.emit(ldr(0, self.frame_reg, ptr))
            b.emit(ldr(1, self.frame_reg, base + 16))
            self.emit_store_type(target)
            b.emit_many(load_immediate(0, 1))
            b.label(end)
            context.release_temp(2)
            context.release_temp(len(args))
            return
        if name in ATOMIC_VALUE_BUILTINS:
            old = context.alloc_temp()
            b.emit(ldr(0, self.frame_reg, ptr))
            self.emit_load_type(target)
            b.emit(str_reg(0, self.frame_reg, old))
            b.emit(ldr(0, self.frame_reg, old))
            b.emit(ldr(1, self.frame_reg, base + 8))
            operation = name.replace("__atomic_", "", 1)
            if operation.startswith("fetch_"):
                operation = operation[6:]
                returns_old = True
            else:
                returns_old = False
                operation = operation.removesuffix("_fetch")
            if operation == "add":
                b.emit(add_reg(0, 0, 1))
            elif operation == "sub":
                b.emit(sub_reg(0, 0, 1))
            elif operation == "or":
                b.emit(or_reg(0, 0, 1))
            elif operation == "xor":
                b.emit(eor_reg(0, 0, 1))
            elif operation == "and":
                b.emit(and_reg(0, 0, 1))
            elif operation == "nand":
                b.emit(and_reg(0, 0, 1))
                b.emit_many(load_immediate(2, -1))
                b.emit(eor_reg(0, 0, 2))
            else:
                self.error(f"unsupported atomic operation '{name}'", expression)
            b.emit(mov_reg(1, 0))
            b.emit(ldr(0, self.frame_reg, ptr))
            self.emit_store_type(target)
            if returns_old:
                b.emit(ldr(0, self.frame_reg, old))
            else:
                b.emit(mov_reg(0, 1))
            self.normalize_integer(target)
            context.release_temp()
            context.release_temp(len(args))
            return
        self.error(f"unsupported atomic builtin '{name}'", expression)

    def emit_call(self, context: FunctionContext, expression: Expr) -> None:
        from .checker import ATOMIC_INT_BUILTINS, ATOMIC_VALUE_BUILTINS, ATOMIC_VOID_BUILTINS
        callee = expression.children[0]
        if callee.kind == "name" and callee.value in \
                ATOMIC_VALUE_BUILTINS | ATOMIC_VOID_BUILTINS | ATOMIC_INT_BUILTINS:
            self.emit_atomic_builtin(context, expression)
            return
        callee_type = self.resolve_type(callee.extra.get("type"))
        callee_symbol = callee.extra.get("symbol") if callee.kind == "name" else None
        if callee_symbol is not None:
            direct = callee.kind == "name" and callee_symbol.kind == "function"
        else:
            direct = (
                callee.kind == "name" and
                (callee.value in self.functions or callee.value in self.external_declarations or
                 callee.value in self.atomic_stub_names) and
                callee.value not in context.slots and callee.value not in context.static_symbols and
                callee.value not in self.global_symbols
            )
        if not direct and callee.kind == "name" and callee_symbol is None and \
                callee.value not in context.slots and callee.value not in context.static_symbols and \
                callee.value not in self.global_symbols and callee.value not in self.functions and \
                callee.value not in self.external_declarations:
            self.error(f"native backend has no declaration for external function '{callee.value}'", expression)
        global_function = (callee_symbol is not None and self.checker is not None and
                           self.checker.scopes[0].get(callee.value) is callee_symbol)
        candidate_function = self.functions.get(callee.value) if direct else None
        local_function = candidate_function if candidate_function is not None and \
            (global_function or candidate_function.old_style) else None
        external_symbol = callee_symbol if direct and callee_symbol is not None else (
            self.checker.scopes[0].get(callee.value) if self.checker is not None and direct else None)
        expected_params = None
        return_type = None
        if local_function is not None:
            expected_params = local_function.params
            return_type = local_function.return_type
        elif direct and external_symbol is not None and external_symbol.type.kind == "function":
            expected_params = [Param(None, param) for param in (external_symbol.type.params or [])]
            return_type = external_symbol.type.return_type
        elif not direct:
            function_type = callee_type.element if callee_type and callee_type.kind == "pointer" else callee_type
            if function_type is not None and function_type.kind == "function":
                expected_params = [Param(None, param) for param in (function_type.params or [])]
                return_type = function_type.return_type
        args = expression.children[1:]
        function_type = None
        if local_function is not None:
            function_type = local_function.declarator.resolved_type
        elif direct and external_symbol is not None:
            function_type = external_symbol.type
        elif not direct and callee_type is not None and callee_type.kind == "pointer":
            function_type = callee_type.element
        variadic = bool(function_type is not None and function_type.variadic)
        named_count = len(expected_params or []) if variadic else len(args)
        argument_offsets: list[int] = []
        argument_sizes: list[int] = []
        cursor = 0
        for index, arg in enumerate(args):
            expected_type = expected_params[index].type if expected_params is not None and index < len(expected_params) else arg.extra.get("type")
            resolved_expected = self.resolve_type(expected_type)
            aggregate = self.is_small_aggregate(resolved_expected)
            size = self.type_size(resolved_expected) if aggregate else 8
            size = self.align(max(size, 8), 8)
            argument_offsets.append(cursor)
            argument_sizes.append(size)
            cursor += size
        temporary_count = cursor // 8 + (0 if direct else 1) or 1
        temporary = context.alloc_temp(temporary_count)
        extra_temp_count = 0
        argument_base = temporary if direct else temporary + 8
        b = self.builder
        if not direct:
            self.emit_expr(context, callee)
            b.emit(str_reg(0, self.frame_reg, temporary))
        for index, arg in enumerate(args):
            expected_type = expected_params[index].type if expected_params is not None and index < len(expected_params) else arg.extra.get("type")
            resolved_expected = self.resolve_type(expected_type)
            aggregate = self.is_small_aggregate(resolved_expected)
            value_expression = arg
            if aggregate and self.is_int128_type(resolved_expected) and not self.is_int128_type(arg.extra.get("type")):
                value_expression = Expr("cast", resolved_expected, [arg],
                                        extra={"resolved_type": resolved_expected, "type": resolved_expected},
                                        line=arg.line, column=arg.column)
            self.emit_expr(context, value_expression)
            large_aggregate = resolved_expected is not None and resolved_expected.kind in {"struct", "union"} and \
                self.type_size(resolved_expected) > 16
            if large_aggregate:
                # Darwin passes a large aggregate by reference, but the C
                # parameter is still a by-value object.  Give the callee a
                # private copy so assignments to it cannot mutate the caller's
                # argument (for example limitrange's range64 input).
                aggregate_size = self.type_size(resolved_expected)
                storage_count = self.align(aggregate_size, 8) // 8
                storage = context.alloc_temp(storage_count)
                extra_temp_count += storage_count
                b.emit(mov_reg(1, 0))
                self.emit_address_offset(0, self.frame_reg, storage)
                # The chunked copy advances its source and destination
                # registers.  Preserve the original destination for the ABI
                # pointer passed to the callee.
                b.emit(mov_reg(5, 0))
                self.emit_aggregate_copy_registers(1, 0, aggregate_size)
                b.emit(mov_reg(0, 5))
                b.emit(str_reg(0, self.frame_reg, argument_base + argument_offsets[index]))
            elif aggregate:
                # The expression produces an address for an aggregate value.
                self.emit_small_aggregate_argument(
                    context, resolved_expected,
                    argument_base + argument_offsets[index], argument_sizes[index])
            else:
                optional = variadic and index >= named_count
                arg_type = arg.extra.get("type")
                if optional and self.is_float_type(arg_type):
                    # C default argument promotions convert float to double.
                    self.emit_to_double(arg_type)
                else:
                    if self.is_float_type(expected_type) and not self.is_float_type(arg_type):
                        self.emit_to_float(arg_type)
                    elif self.is_double_type(expected_type) and not self.is_double_type(arg_type):
                        self.emit_to_double(arg_type)
                    elif not self.is_floating_type(expected_type) and self.is_floating_type(arg_type):
                        self.emit_from_double(expected_type, arg_type)
                b.emit(str_reg(0, self.frame_reg, argument_base + argument_offsets[index]))
        outgoing = 0
        if not direct:
            b.emit(ldr(16, self.frame_reg, temporary))
        integer_argument = 0
        double_argument = 0
        stack_offset = 0
        stack_arguments: list[tuple[int, int, int]] = []
        for index, arg in enumerate(args):
            optional = variadic and index >= named_count
            expected_type = expected_params[index].type if expected_params is not None and index < len(expected_params) else arg.extra.get("type")
            resolved_expected = self.resolve_type(expected_type)
            aggregate = self.is_small_aggregate(resolved_expected)
            promoted_float = optional and self.is_float_type(arg.extra.get("type"))
            float_arg = self.is_float_type(expected_type) and not optional and not aggregate
            large_aggregate = resolved_expected is not None and resolved_expected.kind in {"struct", "union"} and \
                self.type_size(resolved_expected) > 16
            double = (self.is_double_type(expected_type) or promoted_float) and not aggregate
            if optional and large_aggregate:
                stack_arguments.append((index, stack_offset, 8))
                stack_offset += 8
            elif aggregate:
                registers_needed = argument_sizes[index] // 8
                if not optional and integer_argument + registers_needed <= 8:
                    for chunk in range(registers_needed):
                        b.emit(ldr(integer_argument, self.frame_reg, argument_base + argument_offsets[index] + chunk * 8))
                        integer_argument += 1
                else:
                    stack_arguments.append((index, stack_offset, argument_sizes[index]))
                    stack_offset += argument_sizes[index]
            elif not optional and float_arg and double_argument < 8:
                b.emit(load_w(15, self.frame_reg, argument_base + argument_offsets[index]))
                b.emit(fmov_s_from_w(double_argument, 15))
                double_argument += 1
            elif not optional and double and double_argument < 8:
                b.emit(ldr(15, self.frame_reg, argument_base + argument_offsets[index]))
                b.emit(fmov_d_from_x(double_argument, 15))
                double_argument += 1
            elif not optional and not double and not float_arg and integer_argument < 8:
                b.emit(ldr(integer_argument, self.frame_reg, argument_base + argument_offsets[index]))
                integer_argument += 1
            else:
                size = 4 if float_arg else 8
                stack_arguments.append((index, stack_offset, size))
                stack_offset += size
        outgoing = self.align(stack_offset, 16)
        if outgoing:
            self.emit_stack_sub(outgoing)
            for index, offset, size in stack_arguments:
                for chunk_offset in range(0, size, 8):
                    chunk_size = min(8, size - chunk_offset)
                    source_adjust = 0 if context.use_fp else outgoing
                    source = source_adjust + argument_base + argument_offsets[index] + chunk_offset
                    destination = offset + chunk_offset
                    if chunk_size == 8:
                        b.emit(ldr(15, self.frame_reg, source))
                        b.emit(str_reg(15, SP, destination))
                    elif chunk_size == 4:
                        b.emit(load_w(15, self.frame_reg, source))
                        b.emit(store_w(15, SP, destination))
        aggregate_return = self.resolve_type(return_type)
        if aggregate_return is not None and aggregate_return.kind in {"struct", "union"} and \
                self.type_size(aggregate_return) > 16:
            self.emit_address_offset(8, self.frame_reg, context.aggregate_return_slot)
        if not direct:
            b.emit(blr(16))
        elif local_function is not None or callee.value in self.atomic_stub_names:
            b.branch("bl", "func_" + callee.value)
        else:
            b.branch("bl_ext", "_" + callee.value)
        if outgoing:
            self.emit_stack_add(outgoing)
        if aggregate_return is not None and aggregate_return.kind in {"struct", "union"}:
            aggregate_size = self.type_size(aggregate_return)
            if aggregate_size <= 16:
                b.emit(str_reg(0, self.frame_reg, context.aggregate_return_slot))
                if aggregate_size > 8:
                    b.emit(str_reg(1, self.frame_reg, context.aggregate_return_slot + 8))
            self.emit_address_offset(0, self.frame_reg, context.aggregate_return_slot)
        if self.is_integer_type(return_type):
            self.normalize_integer(return_type)
        if extra_temp_count:
            context.release_temp(extra_temp_count)
        context.release_temp(temporary_count)
        if self.is_double_type(return_type):
            b.emit(fmov_x_from_d(0, 0))
        elif self.is_float_type(return_type):
            b.emit(fmov_w_from_s(0, 0))


def generate_scalar_native(program: Program, filename: str, include_start: bool) -> bytes:
    # Temporary slots are allocated while expressions are emitted, so the
    # cheapest safe bound is the actual high-water mark rather than an AST-size
    # estimate.  The probe uses the old estimate only for frame layout and is
    # discarded; allowing it to exceed that layout does not affect the probe's
    # allocation sequence.  The final pass gets a small amount of headroom.
    probe = ScalarCompiler(program, filename, measure_temp=True)
    probe.compile(include_start=include_start)
    capacities = {
        name: max(32, probe.temp_high_water.get(name, 0) + 4)
        for name in probe.functions
    }
    return ScalarCompiler(program, filename, temp_capacities=capacities).compile(
        include_start=include_start)
