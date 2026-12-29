"""Mach-O 64-bit object writing for pycc's native backend.

The writer supports a text section, an optional writable data section, symbol
tables, and the relocation kinds needed by the initial arm64 backend.
"""
from __future__ import annotations

import struct
from dataclasses import dataclass
from typing import Iterable


@dataclass
class ObjectSymbol:
    name: str
    offset: int
    external: bool = True
    undefined: bool = False
    data: bool = False


@dataclass
class ObjectRelocation:
    address: int
    symbol: str
    kind: str = "branch"  # branch, unsigned, page21, pageoff12
    section: str = "text"  # text or data


def _align(value: int, alignment: int) -> int:
    return (value + alignment - 1) & ~(alignment - 1)


class MachOObject:
    def __init__(self, code: bytes, symbols: Iterable[ObjectSymbol],
                 relocations: Iterable[ObjectRelocation] = (), *,
                 data: bytes = b"", data_symbols: Iterable[ObjectSymbol] = (),
                 data_relocations: Iterable[ObjectRelocation] = (),
                 data_alignment: int = 8):
        if data_alignment <= 0 or data_alignment & (data_alignment - 1):
            raise ValueError("data alignment must be a positive power of two")
        self.data_alignment = data_alignment
        self.code = code + b"\0" * ((-len(code)) % 8)
        self.symbols = list(symbols)
        self.relocations = list(relocations)
        self.data_symbols = list(data_symbols)
        self.data_relocations = list(data_relocations)
        self.has_data = bool(data or any(not symbol.undefined for symbol in self.data_symbols) or self.data_relocations)
        self.data = data + b"\0" * ((-len(data)) % self.data_alignment) if self.has_data else b""

    @staticmethod
    def _relocation_word(index: int, kind: str, symbol: ObjectSymbol | None = None) -> int:
        if kind == "branch":
            pcrel, length, external, reloc_type = 1, 2, 1, 2
        elif kind == "unsigned":
            pcrel, length, external, reloc_type = 0, 3, 1, 0
        elif kind == "page21":
            pcrel, length, external, reloc_type = 1, 2, 1, 3
        elif kind == "pageoff12":
            pcrel, length, external, reloc_type = 0, 2, 1, 4
        elif kind == "got_page21":
            pcrel, length, external, reloc_type = 1, 2, 1, 5
        elif kind == "got_pageoff12":
            pcrel, length, external, reloc_type = 0, 2, 1, 6
        else:
            raise ValueError(f"unknown relocation kind {kind}")
        # Keep symbol-table relocations for defined local symbols too.  A
        # section-ordinal relocation would resolve every reference to the
        # section base unless an additional addend were encoded in the
        # instruction/data.  The assembler uses an external relocation with
        # the local symbol's table index for exactly this reason.
        return index | (pcrel << 24) | (length << 25) | (external << 27) | (reloc_type << 28)

    def write(self) -> bytes:
        text_relocations = sorted((r for r in self.relocations if r.section == "text"),
                                  key=lambda r: r.address)
        data_relocations = sorted((r for r in self.data_relocations if r.section == "data"),
                                  key=lambda r: r.address)
        if not self.has_data:
            code_offset = 232
            reloff = code_offset + len(self.code) if text_relocations else 0
            symoff = code_offset + len(self.code) + 8 * len(text_relocations)
            data_offset = 0
            data_reloff = 0
        else:
            # One segment contains both sections with continuous addresses,
            # matching normal Mach-O object layout and avoiding overlap.
            code_offset = 312
            data_offset = code_offset + _align(len(self.code), self.data_alignment)
            data_padding = data_offset - (code_offset + len(self.code))
            cursor = data_offset + len(self.data)
            reloff = cursor if text_relocations else 0
            cursor += 8 * len(text_relocations)
            data_reloff = cursor if data_relocations else 0
            cursor += 8 * len(data_relocations)
            symoff = cursor

        defined_names = {s.name for s in self.symbols + self.data_symbols}
        undefined_names: list[str] = []
        for relocation in text_relocations + data_relocations:
            if relocation.symbol not in defined_names and relocation.symbol not in undefined_names:
                undefined_names.append(relocation.symbol)
        undefined = [ObjectSymbol(name, 0, external=True, undefined=True) for name in undefined_names]
        all_symbols = self.symbols + self.data_symbols + undefined
        symbol_indices = {symbol.name: index for index, symbol in enumerate(all_symbols)}

        strings = bytearray(b"\0")
        string_offsets: dict[str, int] = {}
        for symbol in all_symbols:
            if symbol.name not in string_offsets:
                string_offsets[symbol.name] = len(strings)
                strings.extend(symbol.name.encode() + b"\0")
        stroff = symoff + 16 * len(all_symbols)
        string_bytes = bytes(strings)

        def encode_relocations(items: list[ObjectRelocation]) -> bytes:
            result = bytearray()
            for relocation in items:
                result.extend(struct.pack(
                    "<iI", relocation.address,
                    self._relocation_word(symbol_indices[relocation.symbol], relocation.kind,
                                          all_symbols[symbol_indices[relocation.symbol]]),
                ))
            return bytes(result)

        text_reloc_bytes = encode_relocations(text_relocations)
        data_reloc_bytes = encode_relocations(data_relocations)
        text_segment = struct.pack(
            "<II16sQQQQIIII", 0x19, 152, b"__TEXT", 0, len(self.code),
            code_offset, len(self.code), 7, 5, 1, 0,
        )
        text_section = struct.pack(
            "<16s16sQQIIIIIIII", b"__text", b"__TEXT", 0, len(self.code),
            code_offset, 2, reloff, len(text_relocations), 0x200 if text_relocations else 0,
            0, 0, 0,
        )
        build_version = struct.pack("<IIIIII", 0x32, 24, 1, 0x000B0000, 0x000B0000, 0)
        if self.has_data:
            combined_segment = struct.pack(
                "<II16sQQQQIIII", 0x19, 232, b"", 0, data_offset - code_offset + len(self.data),
                code_offset, data_offset - code_offset + len(self.data), 7, 7, 2, 0,
            )
            data_section = struct.pack(
                "<16s16sQQIIIIIIII", b"__data", b"__DATA", data_offset - code_offset, len(self.data),
                data_offset, self.data_alignment.bit_length() - 1, data_reloff, len(data_relocations),
                0x200 if data_relocations else 0, 0, 0, 0,
            )
            header = struct.pack(
                "<IiiIIIII", 0xFEEDFACF, 0x0100000C, 0, 1, 3, 280, 0, 0,
            )
            prefix = header + combined_segment + text_section + data_section + build_version
            symtab = struct.pack("<IIIIII", 0x2, 24, symoff, len(all_symbols), stroff, len(string_bytes))
            body = self.code + b"\0" * data_padding + self.data + text_reloc_bytes + data_reloc_bytes
        else:
            header = struct.pack(
                "<IiiIIIII", 0xFEEDFACF, 0x0100000C, 0, 1, 3, 200, 0, 0,
            )
            symtab = struct.pack("<IIIIII", 0x2, 24, symoff, len(all_symbols), stroff, len(string_bytes))
            prefix = header + text_segment + text_section + build_version
            body = self.code + text_reloc_bytes

        entries = []
        for symbol in all_symbols:
            if symbol.undefined:
                symbol_type, section_number, value = 0x01, 0, 0
            else:
                symbol_type = 0x0F if symbol.external else 0x0E
                section_number = 2 if symbol.data else 1
                value = symbol.offset + (data_offset - code_offset if symbol.data and self.has_data else 0)
            entries.append(struct.pack(
                "<IBBHQ", string_offsets[symbol.name], symbol_type, section_number, 0, value,
            ))
        return prefix + symtab + body + b"".join(entries) + string_bytes
