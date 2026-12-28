"""Diagnostics and source locations for pycc."""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class SourceLocation:
    file: str
    line: int = 1
    column: int = 1

    def __str__(self) -> str:
        return f"{self.file}:{self.line}:{self.column}"


class CompileError(Exception):
    """An error which should be shown to the user without a traceback."""

    def __init__(self, message: str, location: SourceLocation | None = None):
        super().__init__(message)
        self.message = message
        self.location = location

    def format(self) -> str:
        if self.location is None:
            return f"error: {self.message}"
        return f"{self.location}: error: {self.message}"


class Diagnostic:
    def __init__(self, message: str, location: SourceLocation | None = None,
                 kind: str = "error"):
        self.message = message
        self.location = location
        self.kind = kind

    def format(self) -> str:
        prefix = f"{self.location}: " if self.location else ""
        return f"{prefix}{self.kind}: {self.message}"


def location_of(node, filename: str) -> SourceLocation | None:
    line = getattr(node, "line", None)
    if line is None:
        return None
    return SourceLocation(filename, line, getattr(node, "column", 1))
