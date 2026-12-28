"""C lexer with source locations and C11/C23 numeric literal support."""
from __future__ import annotations

from dataclasses import dataclass
import re

from .errors import CompileError, SourceLocation


@dataclass(frozen=True)
class Token:
    kind: str
    value: str
    line: int
    column: int
    pos: int
    end: int

    @property
    def location(self) -> SourceLocation:
        return SourceLocation("<input>", self.line, self.column)


class Lexer:
    # Longest first is important for >>=, <<=, ..., and the three-character
    # alternative tokens.
    OPERATORS = [
        ">>=", "<<=", "...", "->", "++", "--", "<<", ">>", "<=", ">=",
        "==", "!=", "&&", "||", "*=", "/=", "%=", "+=", "-=", "&=",
        "^=", "|=", "##", "<:", ":>", "<%", "%>", "%:", "<:", ":>",
        "+", "-", "*", "/", "%", "=", "<", ">", "!", "~", "&", "|",
        "^", "?", ":", ";", ",", ".", "(", ")", "[", "]", "{", "}",
        "#",
    ]

    def __init__(self, source: str, filename: str = "<input>"):
        self.source = source
        self.filename = filename
        self.length = len(source)
        self.pos = 0
        self.line = 1
        self.column = 1

    def error(self, message: str, line: int | None = None, column: int | None = None):
        raise CompileError(message, SourceLocation(
            self.filename, line or self.line, column or self.column))

    def advance(self, count: int = 1) -> str:
        text = self.source[self.pos:self.pos + count]
        for char in text:
            if char == "\n":
                self.line += 1
                self.column = 1
            else:
                self.column += 1
        self.pos += count
        return text

    def skip_space_and_comments(self) -> None:
        while self.pos < self.length:
            char = self.source[self.pos]
            if char.isspace():
                self.advance()
                continue
            if self.source.startswith("//", self.pos):
                end = self.source.find("\n", self.pos)
                self.advance(self.length - self.pos if end < 0 else end - self.pos)
                continue
            if self.source.startswith("/*", self.pos):
                start_line, start_col = self.line, self.column
                end = self.source.find("*/", self.pos + 2)
                if end < 0:
                    self.error("unterminated block comment", start_line, start_col)
                self.advance(end + 2 - self.pos)
                continue
            break

    def number(self) -> Token:
        start, line, col = self.pos, self.line, self.column
        # A pp-number is a little broader than a C numeric constant.  Keeping
        # the broad form here gives the parser a useful error for malformed
        # constants instead of splitting them into unrelated tokens.
        if self.source[self.pos] == ".":
            self.advance()
        while self.pos < self.length:
            c = self.source[self.pos]
            if c.isalnum() or c in "._'":
                self.advance()
                continue
            if (c in "+-" and self.pos > start and
                    self.source[self.pos - 1] in "eEpP"):
                self.advance()
                continue
            break
        return Token("NUMBER", self.source[start:self.pos], line, col, start, self.pos)

    def quoted(self, quote: str, prefix: str = "") -> Token:
        start, line, col = self.pos - len(prefix), self.line, self.column - len(prefix)
        self.advance()  # opening quote
        value_start = self.pos
        escaped = False
        while self.pos < self.length:
            c = self.source[self.pos]
            if escaped:
                escaped = False
                self.advance()
                continue
            if c == "\\":
                escaped = True
                self.advance()
                continue
            if c == quote:
                self.advance()
                raw = self.source[value_start:self.pos - 1]
                return Token("STRING" if quote == '"' else "CHAR",
                             prefix + '"' + raw + '"' if quote == '"' else prefix + "'" + raw + "'",
                             line, col, start, self.pos)
            if c == "\n":
                self.error("newline in literal", line, col)
            self.advance()
        self.error("unterminated literal", line, col)
        raise AssertionError

    def tokenize(self) -> list[Token]:
        result: list[Token] = []
        while True:
            self.skip_space_and_comments()
            if self.pos >= self.length:
                result.append(Token("EOF", "", self.line, self.column,
                                    self.pos, self.pos))
                return result
            start, line, col = self.pos, self.line, self.column
            c = self.source[self.pos]
            if c.isalpha() or c == "_":
                self.advance()
                while self.pos < self.length and (self.source[self.pos].isalnum()
                                                  or self.source[self.pos] == "_"):
                    self.advance()
                value = self.source[start:self.pos]
                # String and character literal prefixes are part of the literal.
                if value in {"u8", "u", "U", "L"} and self.pos < self.length \
                        and self.source[self.pos] in "\"'":
                    quote = self.source[self.pos]
                    result.append(self.quoted(quote, value))
                else:
                    result.append(Token("IDENT", value, line, col, start, self.pos))
                continue
            if c.isdigit() or (c == "." and self.pos + 1 < self.length
                               and self.source[self.pos + 1].isdigit()):
                result.append(self.number())
                continue
            if c in "\"'":
                result.append(self.quoted(c))
                continue
            for op in self.OPERATORS:
                if self.source.startswith(op, self.pos):
                    # Digraphs are accepted as their punctuation equivalents.
                    value = {"<:": "[", ":>": "]", "<%": "{", "%>": "}",
                             "%:": "#"}.get(op, op)
                    self.advance(len(op))
                    result.append(Token("PUNCT", value, line, col, start, self.pos))
                    break
            else:
                self.error(f"unexpected character {c!r}")
        return result


def tokenize(source: str, filename: str = "<input>") -> list[Token]:
    return Lexer(source, filename).tokenize()
