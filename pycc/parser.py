"""Recursive-descent parser for the C declaration and expression grammar."""
from __future__ import annotations

import re
from typing import Any

from .ast import (DeclSpec, Declaration, Declarator, Expr, Field, FunctionDef,
                  Init, Param, Program, Stmt, Type)
from .errors import CompileError, SourceLocation
from .lexer import Token
from .preprocessor import Preprocessed


STORAGE = {
    "typedef", "extern", "static", "auto", "register", "inline", "_Noreturn",
    "_Thread_local", "constexpr", "_Alignas", "alignas", "__inline__", "__inline",
    "__forceinline",
}
QUALIFIERS = {"const", "volatile", "restrict", "_Atomic", "__const", "__const__",
              "__volatile", "__volatile__", "__restrict", "__restrict__"}
BASE_WORDS = {
    "void", "_Bool", "char", "short", "int", "long", "signed",
    "unsigned", "float", "double", "_Complex", "_Imaginary", "__int128",
}

TYPEOF_WORDS = {"typeof", "__typeof__", "typeof_unqual", "__typeof_unqual__"}

# These names are supplied by commonly included system headers.  Their headers
# remain in the generated translation unit, so the parser must recognize the
# typedef names even though it does not parse the header itself.
BUILTIN_TYPEDEFS = {
    "size_t", "ssize_t", "ptrdiff_t", "intptr_t", "uintptr_t", "intmax_t",
    "bool", "memory_order", "atomic_bool", "atomic_char", "atomic_schar", "atomic_uchar",
    "atomic_short", "atomic_ushort", "atomic_int", "atomic_uint", "atomic_long", "atomic_ulong",
    "atomic_llong", "atomic_ullong", "atomic_size_t",
    "uintmax_t", "int8_t", "int16_t", "int32_t", "int64_t", "uint8_t",
    "uint16_t", "uint32_t", "uint64_t", "int_least8_t", "int_least16_t",
    "int_least32_t", "int_least64_t", "uint_least8_t", "uint_least16_t",
    "uint_least32_t", "uint_least64_t", "int_fast8_t", "int_fast16_t",
    "int_fast32_t", "int_fast64_t", "uint_fast8_t", "uint_fast16_t",
    "uint_fast32_t", "uint_fast64_t", "FILE", "va_list", "__builtin_va_list",
    "time_t", "clock_t", "tm", "off_t", "pid_t", "mode_t", "dev_t", "ino_t",
    "nlink_t", "uid_t", "gid_t", "key_t", "socklen_t", "sa_family_t", "pthread_t",
    "pthread_mutex_t", "pthread_mutexattr_t", "pthread_cond_t",
    "pthread_condattr_t", "pthread_rwlock_t", "pthread_key_t", "pthread_once_t",
    "wchar_t", "wint_t", "mbstate_t", "fpos_t", "div_t", "ldiv_t", "lldiv_t",
    "clockid_t", "locale_t", "nl_item", "wctype_t", "wctrans_t", "sigset_t", "siginfo_t", "ucontext_t", "regmatch_t", "regex_t", "DIR",
    "sig_atomic_t", "in_addr_t", "in_port_t", "rlim_t", "u_char", "u_short",
    "u_int", "u_long", "caddr_t", "glob_t", "wordexp_t", "pthread_attr_t", "sem_t",
    "aio_addr", "aio_cb", "timespec", "timeval", "timezone",
    "jmp_buf", "sigjmp_buf", "fd_set", "char16_t", "char32_t",
}


class Parser:
    def __init__(self, parsed: Preprocessed, filename: str = "<input>"):
        self.tokens = parsed.tokens
        self.filename = filename
        self.includes = parsed.includes
        self.pragmas = parsed.pragmas
        self.i = 0
        # C ordinary identifiers (variables, functions, typedefs, and enum
        # constants) share one namespace.  Each scope records the kind of the
        # nearest declaration so an inner declaration shadows outer ones.
        self.ordinary_scopes: list[dict[str, str]] = [{}]

    # ---- token helpers -------------------------------------------------
    def peek(self, value: str | None = None, kind: str | None = None, offset: int = 0) -> bool:
        index = self.i + offset
        if index >= len(self.tokens):
            return False
        tok = self.tokens[index]
        return (value is None or tok.value == value) and (kind is None or tok.kind == kind)

    def take(self) -> Token:
        if self.i >= len(self.tokens):
            raise CompileError("unexpected end of input", self.location(self.tokens[-1]))
        tok = self.tokens[self.i]
        self.i += 1
        return tok

    def accept(self, value: str) -> Token | None:
        if self.peek(value):
            return self.take()
        return None

    def expect(self, value: str) -> Token:
        if not self.peek(value):
            tok = self.tokens[self.i] if self.i < len(self.tokens) else self.tokens[-1]
            self.error(f"expected '{value}', got '{tok.value or 'end of input'}'", tok)
        return self.take()

    def location(self, tok: Token | None = None) -> SourceLocation:
        tok = tok or (self.tokens[self.i] if self.i < len(self.tokens) else self.tokens[-1])
        return SourceLocation(self.filename, tok.line, tok.column)

    def error(self, message: str, tok: Token | None = None):
        raise CompileError(message, self.location(tok))

    def expr(self, kind: str, value: Any = None, children: list[Expr] | None = None,
             tok: Token | None = None, **extra) -> Expr:
        tok = tok or self.tokens[max(0, self.i - 1)]
        return Expr(kind, value, children or [], extra, tok.line, tok.column)

    def stmt(self, kind: str, children: list[Any] | None = None, tok: Token | None = None,
             **extra) -> Stmt:
        tok = tok or self.tokens[max(0, self.i - 1)]
        return Stmt(kind, children or [], extra, tok.line, tok.column)

    # ---- type and declaration parsing ---------------------------------
    def is_typedef_name(self, offset: int = 0) -> bool:
        if not self.peek(kind="IDENT", offset=offset):
            return False
        name = self.tokens[self.i + offset].value
        # Look through the nearest declaration in C's shared ordinary-
        # identifier namespace.  Built-in typedefs are fallback declarations.
        for scope in reversed(self.ordinary_scopes):
            if name in scope:
                return scope[name] == "typedef"
        return name in BUILTIN_TYPEDEFS

    def is_type_start(self, offset: int = 0) -> bool:
        if offset >= len(self.tokens) - self.i:
            return False
        tok = self.tokens[self.i + offset]
        if tok.value in TYPEOF_WORDS and self.i + offset + 1 < len(self.tokens) and \
                self.tokens[self.i + offset + 1].value == "(":
            return True
        if tok.value in STORAGE or tok.value in QUALIFIERS or tok.value in BASE_WORDS:
            return True
        if tok.value in {"struct", "union", "enum"}:
            return True
        if tok.kind == "IDENT" and self.is_typedef_name(offset):
            next_value = self.tokens[self.i + offset + 1].value if self.i + offset + 1 < len(self.tokens) else ""
            if next_value in {"=", ";", "->", "."}:
                return False
            return True
        return False

    def parse_qualifiers(self) -> list[str]:
        result: list[str] = []
        while self.peek() and self.tokens[self.i].value in QUALIFIERS:
            value = self.take().value
            result.append({
                "__const": "const", "__const__": "const",
                "__volatile": "volatile", "__volatile__": "volatile",
                "__restrict": "restrict", "__restrict__": "restrict",
            }.get(value, value))
            # _Atomic(type-name) is accepted as a qualifier for compatibility;
            # the semantic layer retains the spelling rather than trying to
            # model atomic operations as ordinary scalar types.
            if result[-1] == "_Atomic" and self.accept("("):
                self.parse_type_name()
                self.expect(")")
        return result

    def parse_struct_or_union(self, kind: str) -> Type:
        start = self.take()
        name = None
        if self.peek(kind="IDENT") and self.tokens[self.i].value not in {"const", "volatile"}:
            name = self.take().value
        fields: list[Field] | None = None
        definition = False
        if self.accept("{"):
            definition = True
            fields = []
            while not self.peek("}"):
                if self.peek(kind="EOF"):
                    self.error(f"unterminated {kind} definition", start)
                declaration = self.parse_declaration(allow_bitfields=True, register_names=False)
                if not declaration.declarators and declaration.spec.base.kind in {"struct", "union"}:
                    fields.append(Field("<anonymous>", declaration.spec.base, None,
                                        declaration.line, declaration.column))
                for decl, initializer in zip(declaration.declarators, declaration.initializers):
                    if initializer is not None:
                        self.error("field cannot have an initializer", start)
                    resolved = resolve_declarator(decl, declaration.spec.base,
                                                  declaration.spec.qualifiers,
                                                  alignment=declaration.spec.alignment)
                    decl.resolved_type = resolved
                    fields.append(Field(decl_name(decl) or ("" if decl.bitfield_width else "<anonymous>"), resolved,
                                        decl, start.line, start.column))
            self.expect("}")
        elif not name:
            self.error(f"anonymous {kind} must have a definition", start)
        return Type(kind, name=name, fields=fields, definition=definition)

    def parse_enum(self) -> Type:
        start = self.take()  # enum
        name = None
        if self.peek(kind="IDENT"):
            name = self.take().value
        values: list[tuple[str, Expr | None]] | None = None
        definition = False
        if self.accept("{"):
            definition = True
            values = []
            while not self.peek("}"):
                if not self.peek(kind="IDENT"):
                    self.error("expected enumerator name", self.tokens[self.i])
                enumerator = self.take().value
                self.register_value(enumerator)
                value = None
                if self.accept("="):
                    value = self.parse_conditional()
                values.append((enumerator, value))
                if not self.accept(","):
                    break
            self.expect("}")
        elif not name:
            self.error("anonymous enum must have a definition", start)
        return Type("enum", name=name, values=values, definition=definition)

    def parse_decl_spec(self) -> DeclSpec:
        start = self.tokens[self.i]
        storage: list[str] = []
        qualifiers: list[str] = []
        base: Type | None = None
        saw_base = False
        signed: bool | None = None
        long_count = 0
        short_seen = False
        char_seen = False
        double_seen = False
        float_seen = False
        void_seen = False
        bool_seen = False
        complex_seen = False
        imaginary_seen = False
        int128_seen = False
        alignment = None

        while self.peek():
            value = self.tokens[self.i].value
            if value in TYPEOF_WORDS and self.peek("(", offset=1):
                self.take()
                self.expect("(")
                unqual = value in {"typeof_unqual", "__typeof_unqual__"}
                if self.is_type_start():
                    type_value = self.parse_type_name()
                    base = Type("typeof", element=type_value, typeof_unqual=unqual)
                else:
                    expression = self.parse_conditional()
                    base = Type("typeof", expression=expression, typeof_unqual=unqual)
                self.expect(")")
                saw_base = True
                continue
            if value in {"_Alignas", "alignas"}:
                self.take()
                self.expect("(")
                if self.is_type_start():
                    alignment = ("type", self.parse_type_name())
                else:
                    alignment = ("expr", self.parse_conditional())
                self.expect(")")
                continue
            if value == "__attribute__":
                self.take()
                self.expect("(")
                depth = 1
                parts: list[str] = []
                while depth:
                    if self.peek(kind="EOF"):
                        self.error("unterminated attribute", self.tokens[self.i - 1])
                    token = self.take()
                    if token.value == "(":
                        depth += 1
                    elif token.value == ")":
                        depth -= 1
                        if depth == 0:
                            break
                    parts.append(token.value)
                match = re.search(r"aligned\s*\(\s*([0-9]+)\s*\)", " ".join(parts))
                if match is None:
                    self.error("unsupported GNU attribute", start)
                alignment = ("expr", self.expr("constant", match.group(1), tok=start))
                continue
            if value in STORAGE:
                storage.append(self.take().value)
                continue
            if value == "_Atomic" and self.peek("(", offset=1):
                self.take()
                self.expect("(")
                atomic_base = self.parse_type_name()
                self.expect(")")
                if saw_base:
                    self.error("multiple type specifiers", self.tokens[self.i - 1])
                base = qualify_type(atomic_base, ["_Atomic"])
                saw_base = True
                continue
            if value in QUALIFIERS:
                qualifiers.extend(self.parse_qualifiers())
                continue
            if value in {"struct", "union"}:
                if saw_base:
                    self.error("multiple type specifiers", self.tokens[self.i])
                base = self.parse_struct_or_union(value)
                saw_base = True
                continue
            if value == "enum":
                if saw_base:
                    self.error("multiple type specifiers", self.tokens[self.i])
                base = self.parse_enum()
                saw_base = True
                continue
            if value in BASE_WORDS:
                self.take()
                saw_base = True
                if value in {"signed", "unsigned"}:
                    signed = value == "signed"
                elif value == "long":
                    long_count += 1
                elif value == "short":
                    short_seen = True
                elif value == "char":
                    char_seen = True
                elif value == "double":
                    double_seen = True
                elif value == "float":
                    float_seen = True
                elif value == "void":
                    void_seen = True
                elif value in {"_Bool", "bool"}:
                    bool_seen = True
                elif value in {"_Complex", "_Imaginary"}:
                    complex_seen = True
                    if value == "_Imaginary":
                        imaginary_seen = True
                elif value == "__int128":
                    int128_seen = True
                continue
            if value == "int":
                self.take()
                saw_base = True
                continue
            if value == "_Atomic" and self.peek("(", offset=1):
                # Handled by parse_qualifiers above; this branch is only a
                # fallback for an atomic type specifier.
                qualifiers.extend(self.parse_qualifiers())
                continue
            if not saw_base and self.is_typedef_name():
                tok = self.take()
                base = Type("typedef", name=tok.value, typedef_name=tok.value)
                saw_base = True
                continue
            if saw_base or storage or qualifiers:
                break
            break

        if not saw_base:
            if alignment is not None and self.peek(kind="IDENT") and not self.is_typedef_name():
                base = Type("int", signed=True)
                saw_base = True
            else:
                self.error("expected a type specifier", start)
        if base is not None:
            if any([signed is not None, long_count, short_seen, char_seen,
                    double_seen, float_seen, void_seen, bool_seen, complex_seen]):
                self.error("invalid combination with struct/union/enum/typedef", start)
            return DeclSpec(base, storage, qualifiers, start.line, start.column, alignment=alignment)

        if int128_seen and any([long_count, short_seen, char_seen,
                                double_seen, float_seen, void_seen, bool_seen,
                                complex_seen, imaginary_seen]):
            self.error("invalid type specifier for __int128", start)
        if void_seen and any([signed is not None, long_count, short_seen, char_seen,
                              double_seen, float_seen, bool_seen, complex_seen]):
            self.error("invalid type specifier for void", start)
        if bool_seen and any([signed is not None, long_count, short_seen, char_seen,
                              double_seen, float_seen, void_seen, complex_seen]):
            self.error("invalid type specifier for _Bool", start)
        if float_seen and any([signed is not None, long_count, short_seen, char_seen,
                               double_seen, void_seen, bool_seen]):
            self.error("invalid type specifier for float", start)
        if complex_seen:
            if any([signed is not None, short_seen, char_seen, void_seen, bool_seen]):
                self.error("invalid type specifier for complex floating point", start)
            if not float_seen and not double_seen and long_count:
                self.error("complex type requires float or double", start)
            if long_count > 1:
                self.error("invalid long long floating type", start)
            if float_seen and double_seen:
                self.error("invalid complex type specifier", start)
            if imaginary_seen and ((float_seen and double_seen) or long_count and not double_seen):
                self.error("invalid imaginary type specifier", start)
            base_kind = "float" if float_seen else "long_double" if long_count else "double"
            kind = base_kind + ("_imaginary" if imaginary_seen else "_complex")
            return DeclSpec(Type(kind), storage, qualifiers, start.line, start.column, alignment=alignment)
        if int128_seen:
            if signed is None:
                signed = True
            return DeclSpec(Type("struct", name="__int128", signed=signed, fields=[
                Field("low", Type("long", signed=False)),
                Field("high", Type("long", signed=False)),
            ], definition=True), storage, qualifiers, start.line, start.column,
                alignment=alignment)
        if double_seen:
            if long_count > 1:
                self.error("invalid long long double", start)
            if any([signed is not None, short_seen, char_seen, void_seen, bool_seen]):
                self.error("invalid type specifier for double", start)
            kind = "long_double" if long_count else "double"
        elif float_seen:
            kind = "float"
        elif char_seen:
            if long_count or short_seen or double_seen:
                self.error("invalid type specifier for char", start)
            kind = "char"
        elif short_seen:
            if long_count or double_seen:
                self.error("invalid type specifier for short", start)
            kind = "short"
        elif long_count >= 2:
            if double_seen:
                self.error("invalid long long double", start)
            kind = "long_long"
        elif long_count == 1:
            kind = "long"
        elif void_seen:
            kind = "void"
        elif bool_seen:
            kind = "bool"
        elif complex_seen:
            kind = "double"
        else:
            kind = "int"
        if kind in {"short", "int", "long", "long_long"} and signed is None:
            signed = True
        return DeclSpec(Type(kind, signed=signed), storage, qualifiers, start.line, start.column, alignment=alignment)

    def parse_declarator(self, allow_abstract: bool = False) -> Declarator:
        start = self.tokens[self.i]
        pointers: list[tuple[str, ...]] = []
        while self.accept("*"):
            pointers.append(tuple(self.parse_qualifiers()))
        direct: Any = None
        name: str | None = None
        alignment = None
        if self.peek(kind="IDENT") and self.tokens[self.i].value not in STORAGE | QUALIFIERS | BASE_WORDS:
            name = self.take().value
            direct = name
        elif self.peek("("):
            # In an abstract declarator, `(int)`/`()` is a function suffix,
            # whereas `(*)`/`(name)` is a nested declarator.
            function_suffix = direct is None and allow_abstract and (
                self.peek(")", offset=1) or self.is_type_start(1) or self.peek("...", offset=1))
            if not function_suffix:
                self.take()
                nested = self.parse_declarator(True)
                self.expect(")")
                direct = ("nested", nested)
        elif not allow_abstract:
            self.error("expected declarator name", start)

        while True:
            if self.accept("["):
                length = None
                array_qualifiers: list[str] = []
                if not self.peek("]"):
                    while self.peek() and self.tokens[self.i].value in QUALIFIERS:
                        array_qualifiers.extend(self.parse_qualifiers())
                    if self.accept("static"):
                        while self.peek() and self.tokens[self.i].value in QUALIFIERS:
                            array_qualifiers.extend(self.parse_qualifiers())
                    if self.accept("*"):
                        length = self.expr("vla_star", tok=start)
                    else:
                        length = self.parse_conditional()
                self.expect("]")
                direct = ("suffix", direct, "array", length, array_qualifiers)
                continue
            if self.accept("("):
                params, variadic, unspecified = self.parse_parameter_list()
                direct = ("suffix", direct, "function", params, variadic, unspecified)
                continue
            if self.peek("_Alignas") or self.peek("alignas"):
                self.take()
                self.expect("(")
                if self.is_type_start():
                    alignment = ("type", self.parse_type_name())
                else:
                    alignment = ("expr", self.parse_conditional())
                self.expect(")")
                continue
            break
        return Declarator(name, pointers, direct, line=start.line, column=start.column,
                          alignment=alignment)

    def parse_parameter_list(self) -> tuple[list[Param], bool, bool]:
        # The opening parenthesis has already been consumed.  A function
        # prototype has its own scope, which ends at the closing parenthesis.
        self.ordinary_scopes.append({})
        if self.accept(")"):
            self.ordinary_scopes.pop()
            return [], False, True
        if self.peek("void") and self.peek(")", offset=1):
            self.take()
            self.take()
            self.ordinary_scopes.pop()
            return [], False, False
        params: list[Param] = []
        variadic = False
        while True:
            if self.accept("..."):
                variadic = True
                self.expect(")")
                self.ordinary_scopes.pop()
                break
            # Old-style identifier parameter lists are accepted as int parameters.
            if self.peek(kind="IDENT") and not self.is_type_start() and self.peek(",", offset=1) or \
                    self.peek(kind="IDENT") and not self.is_type_start() and self.peek(")", offset=1):
                name = self.take().value
                self.register_value(name)
                params.append(Param(name, Type("int", signed=True), line=self.tokens[self.i - 1].line))
            else:
                spec = self.parse_decl_spec()
                declarator = self.parse_declarator(True)
                resolved = resolve_declarator(declarator, spec.base, spec.qualifiers, alignment=declarator.alignment or spec.alignment)
                declarator.resolved_type = resolved
                name = decl_name(declarator)
                self.register_value(name)
                params.append(Param(name, resolved, declarator, line=spec.line, column=spec.column))
                if "typedef" in spec.storage:
                    self.error("typedef is not allowed in a parameter declaration", self.tokens[self.i - 1])
            if self.accept(","):
                continue
            self.expect(")")
            self.ordinary_scopes.pop()
            break
        return params, variadic, False

    def parse_type_name(self) -> Type:
        spec = self.parse_decl_spec()
        declarator = self.parse_declarator(True)
        return resolve_declarator(declarator, spec.base, spec.qualifiers, alignment=declarator.alignment or spec.alignment)

    def register_declaration_name(self, declarator: Declarator, spec: DeclSpec,
                                  register_names: bool = True) -> None:
        name = decl_name(declarator)
        if not name or not register_names:
            return
        kind = "typedef" if "typedef" in spec.storage else "value"
        self.ordinary_scopes[-1][name] = kind

    def register_value(self, name: str | None) -> None:
        if name:
            self.ordinary_scopes[-1][name] = "value"

    def parse_initializer(self) -> Init:
        tok = self.tokens[self.i]
        if not self.accept("{"):
            return Init(self.parse_assignment(), line=tok.line, column=tok.column)
        result = Init(line=tok.line, column=tok.column)
        while not self.peek("}"):
            designators: list[tuple[str, Expr | None]] = []
            while True:
                if self.accept("."):
                    if not self.peek(kind="IDENT"):
                        self.error("expected field name after '.'", self.tokens[self.i])
                    designators.append(("field", self.take().value))
                elif self.accept("["):
                    index = self.parse_conditional()
                    self.expect("]")
                    designators.append(("index", index))
                else:
                    break
            if designators:
                self.accept("=")
            if self.accept("{"):
                self.i -= 1
                child = self.parse_initializer()
                child.designators = designators
                result.children.append(child)
            else:
                value = self.parse_assignment()
                if designators:
                    result.children.append(Init(value, designators, line=tok.line, column=tok.column))
                else:
                    result.children.append(Init(value, line=tok.line, column=tok.column))
            if not self.accept(","):
                break
        self.expect("}")
        return result

    def parse_declaration(self, allow_bitfields: bool = False,
                          register_names: bool = True) -> Declaration:
        spec = self.parse_decl_spec()
        start = spec
        if self.accept(";"):
            return Declaration(spec, line=start.line, column=start.column)
        declarators: list[Declarator] = []
        initializers: list[Init | None] = []
        while True:
            if allow_bitfields and self.peek(":"):
                declarator = Declarator(line=start.line, column=start.column)
            else:
                declarator = self.parse_declarator(False)
            declarator.resolved_type = resolve_declarator(declarator, spec.base, spec.qualifiers, alignment=declarator.alignment or spec.alignment)
            self.register_declaration_name(declarator, spec, register_names)
            if allow_bitfields and self.accept(":"):
                if self.peek(";") or self.peek(","):
                    self.error("expected bit-field width", self.tokens[self.i])
                declarator.bitfield_width = self.parse_conditional()
            initializer = None
            if self.accept("="):
                initializer = self.parse_initializer()
            declarators.append(declarator)
            initializers.append(initializer)
            if not self.accept(","):
                break
        self.expect(";")
        return Declaration(spec, declarators, initializers, start.line, start.column)

    # ---- statements ----------------------------------------------------
    def parse_block(self) -> Stmt:
        start = self.expect("{")
        self.ordinary_scopes.append({})
        children: list[Any] = []
        while not self.peek("}"):
            if self.peek(kind="EOF"):
                self.error("unterminated compound statement", start)
            if self.is_type_start():
                children.append(self.parse_declaration())
            else:
                children.append(self.parse_statement())
        self.expect("}")
        self.ordinary_scopes.pop()
        return self.stmt("block", children, start)

    def parse_statement(self) -> Stmt:
        tok = self.tokens[self.i]
        value = tok.value
        if value == "{":
            return self.parse_block()
        if value == ";":
            self.take()
            return self.stmt("empty", tok=tok)
        if value in {"__asm__", "__asm", "asm"}:
            # PostgreSQL's generic compiler barrier uses an empty asm statement
            # with a memory clobber.  Accept only that no-code form and the
            # architecture's explicit no-code barrier/delay instructions;
            # other assembly remains an explicit unsupported construct.
            self.take()
            if self.peek("__volatile__") or self.peek("volatile"):
                self.take()
            self.expect("(")
            if not self.peek(kind="STRING"):
                self.error("only empty compiler-barrier asm is supported", self.tokens[self.i])
            literal = self.take().value
            normalized = " ".join(literal[1:-1].replace("\\n", " ").replace(";", " ").split())
            if normalized not in {"", "isb", "nop", "pause", "rep nop", "dmb", "dsb"}:
                self.error("only empty or barrier asm is supported", self.tokens[self.i - 1])
            if self.peek(":"):
                while not self.peek(")"):
                    self.take()
            self.expect(")")
            if self.accept(":"):
                while not self.peek(";"):
                    self.take()
            self.expect(";")
            return self.stmt("empty", tok=tok)
        if value == "if":
            self.take()
            self.expect("(")
            condition = self.parse_expression()
            self.expect(")")
            yes = self.parse_statement()
            no = self.parse_statement() if self.accept("else") else None
            return self.stmt("if", [condition, yes] + ([no] if no else []), tok)
        if value == "while":
            self.take()
            self.expect("(")
            condition = self.parse_expression()
            self.expect(")")
            return self.stmt("while", [condition, self.parse_statement()], tok)
        if value == "do":
            self.take()
            body = self.parse_statement()
            self.expect("while")
            self.expect("(")
            condition = self.parse_expression()
            self.expect(")")
            self.expect(";")
            return self.stmt("do", [body, condition], tok)
        if value == "for":
            self.take()
            self.expect("(")
            self.ordinary_scopes.append({})
            if self.is_type_start():
                init: Any = self.parse_declaration()
            else:
                init = None
                if not self.accept(";"):
                    init = self.parse_expression()
                    self.expect(";")
            condition = None
            if not self.accept(";"):
                condition = self.parse_expression()
                self.expect(";")
            increment = None if self.peek(")") else self.parse_expression()
            self.expect(")")
            body = self.parse_statement()
            self.ordinary_scopes.pop()
            return self.stmt("for", [init, condition, increment, body], tok)
        if value == "switch":
            self.take()
            self.expect("(")
            expression = self.parse_expression()
            self.expect(")")
            return self.stmt("switch", [expression, self.parse_statement()], tok)
        if value == "case":
            self.take()
            expression = self.parse_conditional()
            self.expect(":")
            return self.stmt("case", [expression, self.parse_statement()], tok)
        if value == "default":
            self.take()
            self.expect(":")
            return self.stmt("default", [self.parse_statement()], tok)
        if value == "goto":
            self.take()
            if not self.peek(kind="IDENT"):
                self.error("expected label after goto", self.tokens[self.i])
            label = self.take().value
            self.expect(";")
            return self.stmt("goto", tok=tok, label=label)
        if value == "return":
            self.take()
            expression = None if self.accept(";") else self.parse_expression()
            if expression is not None:
                self.expect(";")
            return self.stmt("return", [expression] if expression else [], tok)
        if value in {"break", "continue"}:
            self.take()
            self.expect(";")
            return self.stmt(value, tok=tok)
        if value == "_Static_assert" or value == "static_assert":
            self.take()
            self.expect("(")
            expression = self.parse_conditional()
            self.expect(",")
            message = self.parse_assignment()
            self.expect(")")
            self.expect(";")
            return self.stmt("static_assert", [expression, message], tok)
        # A label is an identifier followed by a colon.
        if tok.kind == "IDENT" and self.peek(":", offset=1):
            name = self.take().value
            self.expect(":")
            return self.stmt("label", [self.parse_statement()], tok, label=name)
        expression = self.parse_expression()
        self.expect(";")
        return self.stmt("expr", [expression], tok)

    # ---- expressions ---------------------------------------------------
    def parse_expression(self) -> Expr:
        expression = self.parse_assignment()
        while self.accept(","):
            expression = self.expr("binary", ",", [expression, self.parse_assignment()])
        return expression

    def parse_assignment(self) -> Expr:
        left = self.parse_conditional()
        if self.peek() and self.tokens[self.i].value in {
            "=", "+=", "-=", "*=", "/=", "%=", "<<=", ">>=", "&=", "^=", "|="
        }:
            op = self.take().value
            return self.expr("assign", op, [left, self.parse_assignment()])
        return left

    def parse_conditional(self) -> Expr:
        condition = self.parse_binary(1)
        if self.accept("?"):
            yes = self.parse_expression()
            self.expect(":")
            no = self.parse_conditional()
            return self.expr("conditional", children=[condition, yes, no])
        return condition

    BINARY_PRECEDENCE = {
        "||": 2, "&&": 3, "|": 4, "^": 5, "&": 6,
        "==": 7, "!=": 7, "<": 8, "<=": 8, ">": 8, ">=": 8,
        "<<": 9, ">>": 9, "+": 10, "-": 10, "*": 11, "/": 11, "%": 11,
    }

    def parse_binary(self, min_precedence: int) -> Expr:
        left = self.parse_unary()
        while self.peek() and self.tokens[self.i].value in self.BINARY_PRECEDENCE:
            op = self.tokens[self.i].value
            precedence = self.BINARY_PRECEDENCE[op]
            if precedence < min_precedence:
                break
            self.take()
            right = self.parse_binary(precedence + 1)
            left = self.expr("binary", op, [left, right])
        return left

    def is_type_name_ahead(self) -> bool:
        return self.peek("(") and self.is_type_start(1)

    def parse_unary(self) -> Expr:
        tok = self.tokens[self.i]
        if tok.value in {"++", "--", "+", "-", "!", "~", "*", "&"}:
            self.take()
            return self.expr("unary", tok.value, [self.parse_unary()], tok)
        if tok.value in {"sizeof", "_Alignof", "alignof", "__alignof__", "__alignof"}:
            self.take()
            if self.is_type_name_ahead():
                self.expect("(")
                type_value = self.parse_type_name()
                self.expect(")")
                return self.expr("sizeof_type" if tok.value == "sizeof" else "alignof_type",
                                 type_value, tok=tok)
            operand = self.parse_unary()
            return self.expr("sizeof" if tok.value == "sizeof" else "alignof",
                             children=[operand], tok=tok)
        if self.is_type_name_ahead():
            self.expect("(")
            type_value = self.parse_type_name()
            self.expect(")")
            if self.peek("{"):
                initializer = self.parse_initializer()
                return self.expr("compound_literal", type_value, tok=tok, initializer=initializer)
            return self.expr("cast", type_value, [self.parse_unary()], tok)
        return self.parse_postfix()

    def parse_postfix(self) -> Expr:
        expression = self.parse_primary()
        while True:
            tok = self.tokens[self.i]
            if self.accept("["):
                index = self.parse_expression()
                self.expect("]")
                expression = self.expr("subscript", children=[expression, index], tok=tok)
            elif self.accept("("):
                args: list[Expr] = []
                if not self.peek(")"):
                    while True:
                        args.append(self.parse_assignment())
                        if not self.accept(","):
                            break
                self.expect(")")
                expression = self.expr("call", children=[expression] + args, tok=tok)
            elif self.accept(".") or self.accept("->"):
                # accept() consumed one of the two tokens; recover which one
                # from the preceding token.
                op = self.tokens[self.i - 1].value
                if not self.peek(kind="IDENT"):
                    self.error("expected member name", self.tokens[self.i])
                member = self.take().value
                expression = self.expr("member", member, [expression], tok, arrow=op == "->")
            elif self.peek("++") or self.peek("--"):
                op = self.take().value
                expression = self.expr("postfix", op, [expression], tok)
            else:
                break
        return expression

    def parse_primary(self) -> Expr:
        tok = self.take()
        if tok.kind in {"NUMBER", "CHAR"}:
            return self.expr("constant", tok.value, tok=tok)
        if tok.kind == "STRING":
            parts = [tok.value]
            while self.peek(kind="STRING"):
                parts.append(self.take().value)
            return self.expr("string", " ".join(parts), tok=tok)
        if tok.kind == "IDENT":
            if tok.value == "__builtin_types_compatible_p" and self.peek("("):
                self.expect("(")
                left = self.parse_type_name()
                self.expect(",")
                right = self.parse_type_name()
                self.expect(")")
                return self.expr("types_compatible", tok=tok, types=(left, right))
            if tok.value == "_Generic":
                return self.parse_generic(tok)
            if tok.value == "__builtin_va_arg" and self.peek("("):
                self.take()
                argument = self.parse_assignment()
                self.expect(",")
                type_value = self.parse_type_name()
                self.expect(")")
                return self.expr("va_arg", children=[argument], tok=tok, type_name=type_value)
            if tok.value == "__builtin_offsetof" and self.peek("("):
                self.take()
                type_value = self.parse_type_name()
                self.expect(",")
                if not self.peek(kind="IDENT"):
                    self.error("expected member name in offsetof", self.tokens[self.i])
                first_member = self.take().value
                member = first_member
                member_path = [("field", first_member)]
                while True:
                    if self.accept("."):
                        if not self.peek(kind="IDENT"):
                            self.error("expected member name in offsetof", self.tokens[self.i])
                        component = self.take().value
                        member += "." + component
                        member_path.append(("field", component))
                        continue
                    if self.accept("["):
                        index = self.parse_conditional()
                        self.expect("]")
                        member_path.append(("index", index))
                        member += "[]"
                        continue
                    break
                self.expect(")")
                return self.expr("offsetof", tok=tok, type_name=type_value, member=member,
                                 member_path=member_path)
            return self.expr("name", tok.value, tok=tok)
        if tok.value == "(":
            if self.accept("{"):
                statements: list[Stmt] = []
                while not self.peek("}"):
                    if self.peek(kind="EOF"):
                        self.error("unterminated statement expression", tok)
                    if self.is_type_start():
                        statements.append(self.parse_declaration())
                    else:
                        statements.append(self.parse_statement())
                self.expect("}")
                self.expect(")")
                return self.expr("stmt_expr", children=statements, tok=tok)
            expression = self.parse_expression()
            self.expect(")")
            return expression
        self.error(f"expected expression, got '{tok.value or 'end of input'}'", tok)
        raise AssertionError

    def parse_generic(self, tok: Token) -> Expr:
        self.expect("(")
        controlling = self.parse_assignment()
        associations: list[tuple[Type | None, Expr]] = []
        while self.accept(","):
            if self.accept("default"):
                type_value = None
            else:
                type_value = self.parse_type_name()
            self.expect(":")
            associations.append((type_value, self.parse_assignment()))
        self.expect(")")
        return self.expr("generic", children=[controlling] + [item[1] for item in associations],
                         tok=tok, associations=associations)

    # ---- top level -----------------------------------------------------
    def parse_external(self):
        if self.peek("_Static_assert") or self.peek("static_assert"):
            return self.parse_statement()
        spec = self.parse_decl_spec()
        if self.accept(";"):
            return Declaration(spec, line=spec.line, column=spec.column)
        first = self.parse_declarator(False)
        first.resolved_type = resolve_declarator(first, spec.base, spec.qualifiers, alignment=spec.alignment)
        self.register_declaration_name(first, spec)
        old_style_params = False
        if first.resolved_type.kind == "function":
            old_suffix = find_function_suffix(first.direct)
            old_style_params = bool(old_suffix and old_suffix[3] and
                                    all(param.declarator is None for param in old_suffix[3]))
        if first.resolved_type.kind == "function" and (
                self.peek("{") or (old_style_params and self.is_type_start())):
            # Parameters of a function definition remain visible in its body.
            self.ordinary_scopes.append({})
            suffix = find_function_suffix(first.direct)
            definition_params = suffix[3] if suffix is not None else []
            for param in definition_params:
                self.register_value(param.name)
            # K&R-style parameter declarations may occur between the
            # declarator and the opening brace.
            if not self.peek("{"):
                suffix = find_function_suffix(first.direct)
                params = suffix[3] if suffix is not None else []
                while not self.peek("{"):
                    parameter_declaration = self.parse_declaration()
                    for parameter_declarator in parameter_declaration.declarators:
                        parameter_name = decl_name(parameter_declarator)
                        parameter_type = parameter_declarator.resolved_type
                        for param in params:
                            if param.name == parameter_name:
                                param.type = parameter_type
                                param.declarator = parameter_declarator
                                if first.resolved_type.params is not None:
                                    for index, candidate in enumerate(first.resolved_type.params):
                                        if index < len(params) and params[index] is param:
                                            first.resolved_type.params[index] = parameter_type
                    if self.peek(kind="EOF"):
                        self.error("unterminated function parameter declarations", first)
            body = self.parse_block()
            function_type = first.resolved_type
            params: list[Param] = []
            # Recover parameter objects from the outer function suffix.  The
            # resolved type contains the same types, but Param objects retain
            # names and source locations for code generation.
            suffix = find_function_suffix(first.direct)
            if suffix is not None:
                params = suffix[3]
                variadic = suffix[4]
            else:
                variadic = False
            name = decl_name(first) or "<anonymous>"
            self.ordinary_scopes.pop()
            return FunctionDef(name, function_type.return_type, params, body, spec,
                               first, variadic, spec.line, spec.column, old_style_params)
        declarators = [first]
        initializers: list[Init | None] = []
        if self.accept("="):
            initializers.append(self.parse_initializer())
        else:
            initializers.append(None)
        while self.accept(","):
            declarator = self.parse_declarator(False)
            declarator.resolved_type = resolve_declarator(declarator, spec.base, spec.qualifiers, alignment=declarator.alignment or spec.alignment)
            self.register_declaration_name(declarator, spec)
            initializer = None
            if self.accept("="):
                initializer = self.parse_initializer()
            declarators.append(declarator)
            initializers.append(initializer)
        self.expect(";")
        return Declaration(spec, declarators, initializers, spec.line, spec.column)

    def parse(self) -> Program:
        externals = []
        while not self.peek(kind="EOF"):
            if self.accept(";"):
                continue
            # C++ linkage guards may occur in public headers even when a C
            # preprocessor is being used for a generated compatibility pass.
            if self.peek("extern") and self.peek(kind="STRING", offset=1) and \
                    self.tokens[self.i + 1].value in {'"C"', '"C++"'}:
                self.take()
                self.take()
                if self.accept("{"):
                    while not self.peek("}") and not self.peek(kind="EOF"):
                        externals.append(self.parse_external())
                    self.expect("}")
                else:
                    externals.append(self.parse_external())
                continue
            externals.append(self.parse_external())
        return Program(externals, self.includes, self.pragmas)


def decl_name(declarator: Declarator | None) -> str | None:
    if declarator is None:
        return None
    if declarator.name:
        return declarator.name
    direct = declarator.direct
    if isinstance(direct, str):
        return direct
    if isinstance(direct, tuple) and direct:
        if direct[0] == "nested":
            return decl_name(direct[1])
        if direct[0] == "suffix":
            return decl_name_direct(direct[1])
    return None


def decl_name_direct(direct: Any) -> str | None:
    if isinstance(direct, str):
        return direct
    if direct is None:
        return None
    if isinstance(direct, tuple):
        if direct[0] == "nested":
            return decl_name(direct[1])
        if direct[0] == "suffix":
            return decl_name_direct(direct[1])
    return None


def find_function_suffix(direct: Any):
    if not isinstance(direct, tuple) or not direct:
        return None
    if direct[0] in {"suffix", "nested"}:
        # For a function returning a pointer/array, the outer suffix belongs
        # to the return type; the innermost suffix is the function definition's
        # own parameter list (int (*h(int))(char), for example).
        if direct[0] == "nested":
            found = find_function_suffix_decl(direct[1])
            if found is not None:
                return found
        else:
            found = find_function_suffix(direct[1])
            if found is not None:
                return found
            if direct[2] == "function":
                return direct
    return None


def find_function_suffix_decl(declarator: Declarator):
    return find_function_suffix(declarator.direct)


def qualify_type(base: Type, qualifiers) -> Type:
    if not qualifiers:
        return base
    result = base.copy()
    result.qualifiers = tuple(dict.fromkeys(tuple(base.qualifiers) + tuple(qualifiers)))
    return result


def resolve_declarator(declarator: Declarator | None, base: Type, qualifiers=(), alignment=None) -> Type:
    """Resolve C's tricky pointer/array/function declarator precedence.

    The recursive rule is: pointers wrap the base first, then suffixes wrap the
    result of their inner declarator.  Thus *a[3] is an array of pointers,
    while (*a)[3] is a pointer to an array.
    """
    if declarator is None:
        result = qualify_type(base, qualifiers)
    else:
        current = qualify_type(base, qualifiers)
        for pointer_qualifiers in declarator.pointers:
            current = Type("pointer", element=current, qualifiers=tuple(pointer_qualifiers))
        result = resolve_direct(declarator.direct, current)
    if alignment is not None:
        result = result.copy()
        result.alignment = alignment
    return result


def resolve_direct(direct: Any, base: Type) -> Type:
    if direct is None or isinstance(direct, str):
        return base
    if not isinstance(direct, tuple) or not direct:
        return base
    if direct[0] == "nested":
        # Nested declarators must not reapply the outer spec qualifiers.
        return resolve_declarator_inner(direct[1], base)
    if direct[0] == "suffix":
        inner, suffix_kind = direct[1], direct[2]
        if suffix_kind == "array":
            array_qualifiers = direct[4] if len(direct) > 4 else ()
            wrapped = Type("array", element=base, length=direct[3],
                           qualifiers=tuple(array_qualifiers))
        else:
            params = direct[3]
            wrapped = Type("function", return_type=base,
                           params=[p.type for p in params], param_objects=params,
                           variadic=direct[4], unspecified=direct[5])
        return resolve_direct(inner, wrapped)
    return base


def resolve_declarator_inner(declarator: Declarator, base: Type) -> Type:
    current = base
    for pointer_qualifiers in declarator.pointers:
        current = Type("pointer", element=current, qualifiers=tuple(pointer_qualifiers))
    return resolve_direct(declarator.direct, current)
