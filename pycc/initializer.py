"""Depth-first C aggregate initializer planning.

The frontend and native backend both need the same answer to a tricky C
question: after a designator, which subobject does the next initializer apply
to?  This module produces leaf paths for that order.  Paths contain integer
array indices and integer field indices, so they also work for anonymous
fields and for the backend's layout code.
"""
from __future__ import annotations

from typing import Any, Callable

from .ast import Init, Type


Path = tuple[tuple[str, int], ...]


class InitializerFlattener:
    def __init__(self, resolve: Callable[[Type | None], Type | None],
                 constant: Callable[[Any], int],
                 value_type: Callable[[Any], Type | None] | None = None,
                 compatible: Callable[[Type | None, Type | None], bool] | None = None,
                 error: Callable[[str, Any], None] | None = None):
        self.resolve = resolve
        self.constant = constant
        self.value_type = value_type
        self.compatible = compatible or (lambda _left, _right: True)
        self.error = error or (lambda message, node: (_ for _ in ()).throw(ValueError(message)))
        self.ops: list[tuple[Path, Init]] = []
        self.requirements: dict[Path, int] = {}

    @staticmethod
    def aggregate(typ: Type | None) -> bool:
        return (typ is not None and typ.kind in {"struct", "union", "array"} and
                not (typ.kind == "struct" and typ.name == "__int128"))

    @staticmethod
    def int128(typ: Type | None) -> bool:
        return typ is not None and typ.kind == "struct" and typ.name == "__int128"

    def type_at_path(self, typ: Type | None, path: Path) -> Type | None:
        typ = self.resolve(typ)
        for kind, value in path:
            typ = self.resolve(typ)
            if typ is None or self.int128(typ):
                return None
            if kind == "index":
                if typ.kind != "array":
                    return None
                typ = typ.element
            else:
                if typ.kind not in {"struct", "union"} or not typ.fields or value >= len(typ.fields):
                    return None
                typ = typ.fields[value].type
        return self.resolve(typ)

    def array_length(self, typ: Type) -> int | None:
        if typ.length is None:
            return None
        try:
            value = self.constant(typ.length)
            return value if value >= 0 else None
        except Exception:
            return None

    def first_leaf(self, typ: Type | None, path: Path = ()) -> Path | None:
        typ = self.resolve(typ)
        if typ is None:
            return None
        if self.int128(typ):
            return path
        if typ.kind == "array":
            length = self.array_length(typ)
            if length == 0:
                return None
            return self.first_leaf(typ.element, path + (("index", 0),))
        if typ.kind in {"struct", "union"}:
            fields = typ.fields or []
            if not fields:
                return None
            indices = range(len(fields)) if typ.kind == "struct" else (0,)
            for index in indices:
                field_type = self.resolve(fields[index].type)
                if typ.kind == "struct" and index == len(fields) - 1 and \
                        field_type is not None and field_type.kind == "array" and field_type.length is None:
                    continue
                leaf = self.first_leaf(field_type, path + (("field", index),))
                if leaf is not None:
                    return leaf
            return None
        return path

    def next_after(self, typ: Type | None, path: Path) -> Path | None:
        """Return the next leaf after a subobject, or None at this list's end."""
        if not path:
            return None
        typ = self.resolve(typ)
        if typ is None:
            return None
        (kind, value), rest = path[0], path[1:]
        if typ.kind == "array" and kind == "index":
            element = typ.element

            def following_element() -> Path | None:
                length = self.array_length(typ)
                next_index = value + 1
                if length is not None and next_index >= length:
                    return None
                return self.first_leaf(element, (("index", next_index),))

            if not rest:
                return following_element()
            inner = self.next_after(element, rest)
            if inner is not None:
                return (("index", value),) + inner
            return following_element()
        if typ.kind in {"struct", "union"} and kind == "field":
            fields = typ.fields or []
            if typ.kind == "union":
                return None
            next_path = (("field", value + 1),)
            if not rest:
                if value + 1 >= len(fields):
                    return None
                return self.first_leaf(fields[value + 1].type, next_path)
            field_type = self.resolve(fields[value].type)
            flexible = value == len(fields) - 1 and field_type is not None and \
                field_type.kind == "array" and field_type.length is None
            inner = None if flexible else self.next_after(field_type, rest)
            if inner is not None:
                return (("field", value),) + inner
            if value + 1 < len(fields):
                return self.first_leaf(fields[value + 1].type, next_path)
            return None
        return None

    def field_path(self, typ: Type | None, name: str) -> tuple[int, ...] | None:
        typ = self.resolve(typ)
        if typ is None or self.int128(typ) or typ.kind not in {"struct", "union"}:
            return None
        fields = typ.fields or []
        for index, field in enumerate(fields):
            if field.name == name:
                return (index,)
        for index, field in enumerate(fields):
            if field.name == "<anonymous>":
                nested = self.field_path(field.type, name)
                if nested is not None:
                    return (index,) + nested
        return None

    def resolve_designators(self, typ: Type, designators) -> tuple[Path, Type | None]:
        path: Path = ()
        for kind, value in designators:
            current = self.type_at_path(typ, path)
            if kind == "index":
                current = self.resolve(current)
                if current is None or current.kind != "array":
                    self.error("array designator requires an array type", value)
                index = self.constant(value)
                if index < 0:
                    self.error("array designator index must be nonnegative", value)
                path += (("index", index),)
            elif kind == "field":
                current = self.resolve(current)
                if current is None or current.kind not in {"struct", "union"}:
                    self.error("field designator requires a struct or union", value)
                fields = self.field_path(current, value)
                if fields is None:
                    self.error(f"no field named '{value}' in {current}", value)
                path += tuple(("field", index) for index in fields)
            else:
                self.error("unsupported initializer designator", value)
        return path, self.type_at_path(typ, path)

    def record_requirements(self, path: Path) -> None:
        for index, (kind, value) in enumerate(path):
            if kind == "index":
                array_path = path[:index]
                self.requirements[array_path] = max(self.requirements.get(array_path, 0), value + 1)

    @staticmethod
    def strip(child: Init) -> Init:
        return Init(value=child.value, children=child.children,
                    line=child.line, column=child.column)

    def scalar_child(self, child: Init) -> Init:
        while child.value is None and child.children:
            if child.designators:
                self.error("designator in a scalar initializer", child)
            child = child.children[0]
        return Init(value=child.value, line=child.line, column=child.column)

    def add_op(self, path: Path, child: Init) -> None:
        self.ops.append((path, child))
        self.record_requirements(path)

    def is_string_array(self, typ: Type | None, expression) -> bool:
        typ = self.resolve(typ)
        if typ is None or typ.kind != "array" or typ.element is None or expression is None or expression.kind != "string":
            return False
        text = expression.value.lstrip()
        if text.startswith(("L\"", "u\"", "U\"")):
            return typ.element.kind in {"bool", "char", "short", "int", "long", "long_long"}
        return typ.element.kind in {"char", "bool"}

    def expression_type(self, expression) -> Type | None:
        if expression is None:
            return None
        existing = getattr(expression, "extra", {}).get("type")
        if existing is not None:
            return existing
        if self.value_type is not None:
            return self.value_type(expression)
        return None

    def explicit_target(self, typ: Type, current: Path) -> Path:
        # Braces apply to the direct subobject only when the cursor is at its
        # first leaf.  If brace elision is already part-way through that
        # subobject, they apply to the current leaf instead.
        if not current:
            return current
        direct = current[:1]
        direct_type = self.type_at_path(typ, direct)
        if self.aggregate(direct_type) and self.first_leaf(direct_type, direct) == current:
            return direct
        return current

    def whole_target(self, typ: Type, current: Path, expression, value_type: Type | None) -> Path | None:
        if not current:
            return None
        direct = current[:1]
        direct_type = self.type_at_path(typ, direct)
        if not self.aggregate(direct_type) or self.first_leaf(direct_type, direct) != current:
            return None
        if self.is_string_array(direct_type, expression):
            return direct
        if self.aggregate(direct_type) and value_type is not None and value_type.kind in {"struct", "union", "array"}:
            if self.compatible(direct_type, value_type):
                return direct
        return None

    def target_for_child(self, typ: Type, current: Path, child: Init) -> Path:
        if child.children:
            return self.explicit_target(typ, current)
        if child.value is not None:
            value_type = self.expression_type(child.value)
            target = self.whole_target(typ, current, child.value, value_type)
            if target is not None:
                return target
        return current

    def process_child(self, typ: Type, child: Init, target: Path, prefix: Path) -> Path | None:
        target_type = self.type_at_path(typ, target)
        if child.value is not None:
            value_type = self.expression_type(child.value)
            if self.is_string_array(target_type, child.value):
                self.add_op(prefix + target, self.strip(child))
                return self.next_after(typ, target)
            if self.aggregate(target_type) and value_type is not None and \
                    value_type.kind in {"struct", "union", "array"} and self.compatible(target_type, value_type):
                self.add_op(prefix + target, self.strip(child))
                return self.next_after(typ, target)
            if self.aggregate(target_type):
                leaf = self.first_leaf(target_type, target)
                if leaf is None:
                    self.record_requirements(prefix + target)
                    return self.next_after(typ, target)
                self.add_op(prefix + leaf, self.scalar_child(child))
                return self.next_after(typ, leaf)
            self.add_op(prefix + target, self.scalar_child(child))
            return self.next_after(typ, target)
        if child.children:
            if self.aggregate(target_type):
                self.flatten_list(target_type, child, prefix + target)
                self.record_requirements(prefix + target)
                return self.next_after(typ, target)
            # A brace-enclosed scalar initializer uses its first value.
            if child.children:
                scalar = self.scalar_child(child.children[0])
                if scalar.value is not None:
                    self.add_op(prefix + target, scalar)
            return self.next_after(typ, target)
        self.record_requirements(prefix + target)
        return self.next_after(typ, target)

    def flatten_list(self, typ: Type, initializer: Init, prefix: Path = ()) -> None:
        typ = self.resolve(typ)
        if typ is None:
            return
        if initializer.value is not None:
            self.add_op(prefix, self.strip(initializer))
            return
        if not initializer.children:
            return
        current = self.first_leaf(typ)
        for original in initializer.children:
            child = self.strip(original)
            if original.designators:
                target, _target_type = self.resolve_designators(typ, original.designators)
                self.record_requirements(prefix + target)
                current = self.process_child(typ, child, target, prefix)
            else:
                if current is None:
                    self.error("excess elements in aggregate initializer", original)
                target = self.target_for_child(typ, current, child)
                current = self.process_child(typ, child, target, prefix)

    def flatten(self, typ: Type, initializer: Init) -> dict[str, Any]:
        self.ops = []
        self.requirements = {}
        self.flatten_list(typ, initializer)
        return {"ops": self.ops, "requirements": self.requirements}
