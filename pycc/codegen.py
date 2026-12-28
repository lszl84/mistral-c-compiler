"""Optional C code generation from the checked AST.

This emitter is retained for debugging and frontend validation.  Native object
code is generated separately by :mod:`pycc.native` and
:mod:`pycc.native_scalar`; no system C compiler is required for native builds.
"""
from __future__ import annotations

from typing import Any

from .ast import (Declaration, Declarator, Expr, FunctionDef, Init, Param,
                  Program, Stmt, Type)
from .parser import decl_name


class CodeGenerator:
    def __init__(self, program: Program):
        self.program = program
        self.lines: list[str] = []
        self.indent = 0

    def emit(self, text: str = "") -> None:
        self.lines.append("    " * self.indent + text if text else "")

    def generate(self) -> str:
        for include in self.program.includes:
            self.emit(include)
        for pragma in self.program.pragmas:
            # #line is not meaningful in a newly generated file, but other
            # pragmas are safe to preserve.
            if not pragma.startswith("#line"):
                self.emit(pragma)
        if self.program.includes or self.program.pragmas:
            self.emit()
        for external in self.program.externals:
            if isinstance(external, FunctionDef):
                self.emit_function(external)
            elif isinstance(external, Declaration):
                self.emit_declaration(external)
            elif isinstance(external, Stmt):
                self.emit_statement(external)
            else:
                raise TypeError(f"unknown external {external!r}")
            self.emit()
        return "\n".join(self.lines).rstrip() + "\n"

    # ---- declarations and types ---------------------------------------
    def storage_prefix(self, spec) -> str:
        return " ".join(spec.storage)

    def base_type(self, typ: Type) -> str:
        qualifiers = " ".join(typ.qualifiers)
        if typ.kind == "void":
            result = "void"
        elif typ.kind == "bool":
            result = "_Bool"
        elif typ.kind == "char":
            result = "unsigned char" if typ.signed is False else "signed char" if typ.signed is True else "char"
        elif typ.kind == "short":
            result = "unsigned short" if typ.signed is False else "short"
        elif typ.kind == "int":
            result = "unsigned int" if typ.signed is False else "int"
        elif typ.kind == "long":
            result = "unsigned long" if typ.signed is False else "long"
        elif typ.kind == "long_long":
            result = "unsigned long long" if typ.signed is False else "long long"
        elif typ.kind == "float_complex":
            result = "float _Complex"
        elif typ.kind == "double_complex":
            result = "double _Complex"
        elif typ.kind == "long_double_complex":
            result = "long double _Complex"
        elif typ.kind == "float_imaginary":
            result = "float _Imaginary"
        elif typ.kind == "double_imaginary":
            result = "double _Imaginary"
        elif typ.kind == "long_double_imaginary":
            result = "long double _Imaginary"
        elif typ.kind == "float":
            result = "float"
        elif typ.kind == "double":
            result = "double"
        elif typ.kind == "long_double":
            result = "long double"
        elif typ.kind in {"struct", "union"}:
            result = f"{typ.kind}" + (f" {typ.name}" if typ.name else "")
            if typ.definition and typ.fields is not None:
                fields = []
                for field in typ.fields:
                    name = field.name if field.name != "<anonymous>" else ""
                    field_text = self.declaration(field.type, name)
                    if field.declarator and field.declarator.bitfield_width is not None:
                        field_text += " : " + self.expression(field.declarator.bitfield_width)
                    fields.append(field_text + ";")
                result += " { " + " ".join(fields) + " }"
        elif typ.kind == "enum":
            result = "enum" + (f" {typ.name}" if typ.name else "")
            if typ.definition and typ.values is not None:
                values = []
                for name, value in typ.values:
                    values.append(name + (f" = {self.expression(value)}" if value else ""))
                result += " { " + ", ".join(values) + " }"
        elif typ.kind == "typedef":
            result = typ.typedef_name or typ.name or "<unknown-type>"
        else:
            # This branch is only reachable for a malformed internal type.
            result = typ.kind
        return (qualifiers + " " + result).strip()

    def declaration(self, typ: Type, name: str = "", params: list[Param] | None = None,
                    include_base: bool = True) -> str:
        """Render a type and declarator using C's precedence rules."""
        if typ.kind == "pointer":
            pointer_name = "*"
            if typ.qualifiers:
                pointer_name += " " + " ".join(typ.qualifiers) + " "
            pointer_name += name
            if typ.element and typ.element.kind in {"array", "function"}:
                pointer_name = "(" + pointer_name + ")"
            return self.declaration(typ.element, pointer_name, include_base=include_base)
        if typ.kind == "array":
            length = self.expression(typ.length) if typ.length is not None else ""
            return self.declaration(typ.element, f"{name}[{length}]", include_base=include_base)
        if typ.kind == "function":
            param_objects = typ.param_objects if typ.param_objects is not None else params
            if typ.unspecified:
                param_text = ""
            elif param_objects is not None:
                pieces = [self.declaration(p.type, p.name or "") for p in param_objects]
                if typ.variadic:
                    pieces.append("...")
                param_text = ", ".join(pieces) if pieces else "void"
            elif typ.params is None:
                param_text = ""
            else:
                pieces = [self.declaration(p, "") for p in typ.params]
                if typ.variadic:
                    pieces.append("...")
                param_text = ", ".join(pieces) if pieces else "void"
            return self.declaration(typ.return_type, f"{name}({param_text})", include_base=include_base)
        base = self.base_type(typ) if include_base else ""
        return (base + " " + name).rstrip() if name else base

    def emit_function(self, function: FunctionDef) -> None:
        prefix = self.storage_prefix(function.spec)
        declaration = self.declaration(function.declarator.resolved_type,
                                       function.name, function.params)
        if prefix:
            declaration = prefix + " " + declaration
        self.emit(declaration + " ")
        self.emit_statement(function.body)

    def emit_declaration(self, declaration: Declaration) -> None:
        prefix = self.storage_prefix(declaration.spec)
        if not declaration.declarators:
            text = self.base_type(declaration.spec.base)
            self.emit((prefix + " " if prefix else "") + text + ";")
            return
        pieces: list[str] = []
        for index, (declarator, initializer) in enumerate(zip(declaration.declarators, declaration.initializers)):
            name = decl_name(declarator) or ""
            declarator_type = declarator.resolved_type
            text = self.declaration(declarator_type, name, include_base=index == 0)
            if initializer is not None:
                text += " = " + self.initializer(initializer)
            pieces.append(text)
        self.emit((prefix + " " if prefix else "") + ", ".join(pieces) + ";")

    def initializer(self, init: Init) -> str:
        if init.value is not None:
            return self.expression(init.value)
        pieces: list[str] = []
        for child in init.children:
            text = ""
            for designator, value in child.designators:
                if designator == "field":
                    text += "." + str(value)
                else:
                    text += "[" + self.expression(value) + "]"
            if child.value is not None or child.children:
                if child.designators:
                    text += " = "
                text += self.initializer(child)
            pieces.append(text)
        return "{ " + ", ".join(pieces) + " }"

    # ---- expressions ---------------------------------------------------
    def expression(self, expression: Expr | None) -> str:
        if expression is None:
            return ""
        kind = expression.kind
        if kind == "constant" or kind == "name":
            return str(expression.value)
        if kind == "string":
            return str(expression.value)
        if kind == "unary":
            return f"({expression.value}{self.expression(expression.children[0])})"
        if kind == "postfix":
            return f"({self.expression(expression.children[0])}{expression.value})"
        if kind == "binary":
            return f"({self.expression(expression.children[0])} {expression.value} {self.expression(expression.children[1])})"
        if kind == "assign":
            return f"({self.expression(expression.children[0])} {expression.value} {self.expression(expression.children[1])})"
        if kind == "conditional":
            return f"({self.expression(expression.children[0])} ? {self.expression(expression.children[1])} : {self.expression(expression.children[2])})"
        if kind == "call":
            return self.expression(expression.children[0]) + "(" + ", ".join(
                self.expression(arg) for arg in expression.children[1:]) + ")"
        if kind == "subscript":
            return f"{self.expression(expression.children[0])}[{self.expression(expression.children[1])}]"
        if kind == "member":
            op = "->" if expression.extra.get("arrow") else "."
            return f"({self.expression(expression.children[0])}){op}{expression.value}"
        if kind == "cast":
            return f"({self.declaration(expression.value)})({self.expression(expression.children[0])})"
        if kind == "sizeof":
            return f"sizeof({self.expression(expression.children[0])})"
        if kind == "sizeof_type":
            return f"sizeof({self.declaration(expression.value)})"
        if kind == "alignof":
            return f"_Alignof({self.expression(expression.children[0])})"
        if kind == "alignof_type":
            return f"_Alignof({self.declaration(expression.value)})"
        if kind == "compound_literal":
            init = expression.extra.get("initializer")
            return f"({self.declaration(expression.value)}){self.initializer(init) if init else '{ }'}"
        if kind == "offsetof":
            return f"__builtin_offsetof({self.declaration(expression.extra['type_name'])}, {expression.extra['member']})"
        if kind == "va_arg":
            return f"__builtin_va_arg({self.expression(expression.children[0])}, {self.declaration(expression.extra['type_name'])})"
        if kind == "generic":
            associations = expression.extra.get("associations", [])
            pieces = [self.expression(expression.children[0])]
            for index, (assoc_type, _) in enumerate(associations):
                if assoc_type is None:
                    pieces.append("default")
                else:
                    pieces.append(self.declaration(assoc_type))
                pieces.append(": " + self.expression(expression.children[index + 1]))
            # The first item is the controlling expression; subsequent items
            # alternate type/default and association expression.
            controlling = pieces[0]
            rest: list[str] = []
            for index, (assoc_type, _) in enumerate(associations):
                label = "default" if assoc_type is None else self.declaration(assoc_type)
                rest.append(label + ": " + self.expression(expression.children[index + 1]))
            return "_Generic(" + controlling + (", " + ", ".join(rest) if rest else "") + ")"
        if kind == "vla_star":
            return "*"
        raise TypeError(f"cannot generate expression kind {kind}")

    # ---- statements ----------------------------------------------------
    def emit_statement(self, statement: Stmt) -> None:
        kind = statement.kind
        if kind == "empty":
            self.emit(";")
        elif kind == "expr":
            self.emit(self.expression(statement.children[0]) + ";")
        elif kind == "block":
            self.emit("{")
            self.indent += 1
            for child in statement.children:
                if isinstance(child, Declaration):
                    self.emit_declaration(child)
                else:
                    self.emit_statement(child)
            self.indent -= 1
            self.emit("}")
        elif kind == "if":
            self.emit(f"if ({self.expression(statement.children[0])}) ")
            self.emit_statement(statement.children[1])
            if len(statement.children) > 2:
                self.emit("else ")
                self.emit_statement(statement.children[2])
        elif kind == "while":
            self.emit(f"while ({self.expression(statement.children[0])}) ")
            self.emit_statement(statement.children[1])
        elif kind == "do":
            self.emit("do ")
            self.emit_statement(statement.children[0])
            self.emit(f"while ({self.expression(statement.children[1])});")
        elif kind == "for":
            init, condition, increment, body = statement.children
            if isinstance(init, Declaration):
                # A declaration in a for-init cannot be emitted as a standalone
                # statement inside the parentheses.  Render its declarators
                # directly.
                prefix = self.storage_prefix(init.spec)
                declarations = []
                for index, (declarator, initializer) in enumerate(zip(init.declarators, init.initializers)):
                    text = self.declaration(declarator.resolved_type, decl_name(declarator) or "",
                                            include_base=index == 0)
                    if initializer is not None:
                        text += " = " + self.initializer(initializer)
                    declarations.append(text)
                init_text = (prefix + " " if prefix else "") + ", ".join(declarations)
            else:
                init_text = self.expression(init) if init is not None else ""
            condition_text = self.expression(condition) if condition is not None else ""
            increment_text = self.expression(increment) if increment is not None else ""
            self.emit(f"for ({init_text}; {condition_text}; {increment_text}) ")
            self.emit_statement(body)
        elif kind == "switch":
            self.emit(f"switch ({self.expression(statement.children[0])}) ")
            self.emit_statement(statement.children[1])
        elif kind == "case":
            self.emit(f"case {self.expression(statement.children[0])}:")
            self.indent += 1
            self.emit_statement(statement.children[1])
            self.indent -= 1
        elif kind == "default":
            self.emit("default:")
            self.indent += 1
            self.emit_statement(statement.children[0])
            self.indent -= 1
        elif kind == "label":
            self.emit(f"{statement.extra['label']}:")
            self.indent += 1
            self.emit_statement(statement.children[0])
            self.indent -= 1
        elif kind == "goto":
            self.emit(f"goto {statement.extra['label']};")
        elif kind == "return":
            self.emit("return" + (" " + self.expression(statement.children[0]) if statement.children else "") + ";")
        elif kind in {"break", "continue"}:
            self.emit(kind + ";")
        elif kind == "static_assert":
            self.emit(f"_Static_assert({self.expression(statement.children[0])}, {self.expression(statement.children[1])});")
        else:
            raise TypeError(f"cannot generate statement kind {kind}")


def generate(program: Program) -> str:
    return CodeGenerator(program).generate()
