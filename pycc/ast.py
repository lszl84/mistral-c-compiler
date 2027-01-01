"""Small, dependency-free AST used by the pycc front end.

Expressions and statements intentionally use a compact node representation.  This
keeps the parser readable while retaining source locations for diagnostics.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass
class Expr:
    kind: str
    value: Any = None
    children: list["Expr"] = field(default_factory=list)
    extra: dict[str, Any] = field(default_factory=dict)
    line: int = 1
    column: int = 1


@dataclass
class Stmt:
    kind: str
    children: list[Any] = field(default_factory=list)
    extra: dict[str, Any] = field(default_factory=dict)
    line: int = 1
    column: int = 1


@dataclass
class Type:
    """A C type.

    kind is one of void, bool, char, short, int, long, long_long, float,
    double, long_double, pointer, array, function, struct, union, enum, or
    typedef.  The fields are deliberately public: the code generator uses them
    to reconstruct declarations without going through the system compiler's
    parser.
    """
    kind: str
    name: str | None = None
    signed: bool | None = None
    qualifiers: tuple[str, ...] = ()
    element: "Type | None" = None
    length: "Expr | None" = None
    fields: list["Field"] | None = None
    values: list[tuple[str, "Expr | None"]] | None = None
    return_type: "Type | None" = None
    params: list["Type"] | None = None
    param_objects: list[Param] | None = None
    variadic: bool = False
    unspecified: bool = False
    typedef_name: str | None = None
    definition: bool = False
    alignment: Any = None
    expression: Any = None
    typeof_unqual: bool = False

    def copy(self) -> "Type":
        # Types are treated as immutable by the checker.  This shallow copy is
        # enough when adding qualifiers to a declaration.
        import copy
        return copy.copy(self)

    def __str__(self) -> str:
        if self.kind == "pointer":
            return f"pointer to {self.element}"
        if self.kind == "array":
            return f"array of {self.element}"
        if self.kind == "function":
            return f"function returning {self.return_type}"
        if self.kind == "typedef":
            return self.typedef_name or self.name or "typedef"
        return self.name or self.kind


@dataclass
class Field:
    name: str
    type: Type
    declarator: "Declarator | None" = None
    line: int = 1
    column: int = 1


@dataclass
class Declarator:
    """A C declarator, including its pointer and suffix structure."""
    name: str | None = None
    pointers: list[tuple[str, ...]] = field(default_factory=list)
    direct: Any = None  # str name, ("nested", Declarator), or ("suffix", ...)
    resolved_type: Type | None = None
    bitfield_width: Expr | None = None
    line: int = 1
    column: int = 1
    alignment: Any = None


@dataclass
class DeclSpec:
    base: Type
    storage: list[str] = field(default_factory=list)
    qualifiers: list[str] = field(default_factory=list)
    line: int = 1
    column: int = 1
    alignment: Any = None


@dataclass
class Init:
    value: Expr | None = None
    designators: list[tuple[str, Expr | None]] = field(default_factory=list)
    children: list["Init"] = field(default_factory=list)
    line: int = 1
    column: int = 1
    extra: dict[str, Any] = field(default_factory=dict)


@dataclass
class Param:
    name: str | None
    type: Type
    declarator: Declarator | None = None
    variadic: bool = False
    line: int = 1
    column: int = 1


@dataclass
class Declaration:
    spec: DeclSpec
    declarators: list[Declarator] = field(default_factory=list)
    initializers: list[Init | None] = field(default_factory=list)
    line: int = 1
    column: int = 1


@dataclass
class FunctionDef:
    name: str
    return_type: Type
    params: list[Param]
    body: Stmt
    spec: DeclSpec
    declarator: Declarator
    variadic: bool = False
    line: int = 1
    column: int = 1
    old_style: bool = False


@dataclass
class Program:
    externals: list[Any] = field(default_factory=list)
    includes: list[str] = field(default_factory=list)
    pragmas: list[str] = field(default_factory=list)
