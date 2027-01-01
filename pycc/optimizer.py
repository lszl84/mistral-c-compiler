"""Conservative constant folding for the pycc AST.

The folder deliberately avoids implementation-sensitive C arithmetic.  In
particular, it does not model unsigned wrapping or signed overflow in Python,
and it leaves negative right shifts and other implementation-defined cases alone.
"""
from __future__ import annotations

import re

from .ast import Declaration, Expr, FunctionDef, Init, Program, Stmt, Type


INT_MIN = -(1 << 31)
INT_MAX = (1 << 31) - 1


def number_value(text: str):
    """Return an int/float for a C numeric token, or None for other literals."""
    if not text or text[0] in "'\"" or (len(text) > 1 and text[0] in "uUL" and text[1] in "'\""):
        return None
    value = text.replace("'", "")
    is_hex = value.lower().startswith("0x")
    if is_hex:
        value = re.sub(r"[uUlL]+$", "", value)
    else:
        value = re.sub(r"[uUlLfF]+$", "", value)
    try:
        if re.search(r"[.eEpP]", value) and not re.match(r"^0[xX]", value):
            return float(value)
        if re.match(r"^0[xX][0-9a-fA-F]+$", value):
            return int(value, 16)
        if re.match(r"^0[bB][01]+$", value):
            return int(value, 2)
        if len(value) > 1 and value.startswith("0") and re.match(r"^0[0-7]+$", value):
            return int(value, 8)
        return int(value, 10)
    except ValueError:
        return None


def constant_text(value) -> str:
    return repr(value) if isinstance(value, float) else str(value)


def c_division(left: int, right: int) -> int:
    quotient = abs(left) // abs(right)
    return -quotient if (left < 0) != (right < 0) else quotient


class Optimizer:
    def __init__(self):
        self._seen_types: set[int] = set()

    def optimize(self, program: Program) -> Program:
        self._seen_types = set()
        for external in program.externals:
            if isinstance(external, FunctionDef):
                self.statement(external.body)
                self.type(external.return_type)
            elif isinstance(external, Declaration):
                self.declaration(external)
            elif isinstance(external, Stmt):
                self.statement(external)
        return program

    def type(self, typ: Type | None) -> None:
        if typ is None or id(typ) in self._seen_types:
            return
        self._seen_types.add(id(typ))
        if typ.length is not None:
            typ.length = self.expression(typ.length)
        if typ.element is not None:
            self.type(typ.element)
        if typ.return_type is not None:
            self.type(typ.return_type)
        for param in typ.params or []:
            self.type(param)
        for field in typ.fields or []:
            self.type(field.type)
        if typ.values is not None:
            typ.values = [(name, self.expression(value) if value is not None else None)
                          for name, value in typ.values]

    def declaration(self, declaration: Declaration) -> None:
        self.type(declaration.spec.base)
        for declarator, initializer in zip(declaration.declarators, declaration.initializers):
            if declarator.resolved_type:
                self.type(declarator.resolved_type)
            if initializer:
                self.initializer(initializer)

    def initializer(self, init: Init) -> None:
        if init.value is not None:
            init.value = self.expression(init.value)
        for child in init.children:
            self.initializer(child)
            child.designators = [
                (designator, self.expression(value) if designator == "index" and value is not None else value)
                for designator, value in child.designators
            ]

    def statement(self, statement: Stmt) -> None:
        kind = statement.kind
        if kind == "expr":
            statement.children[0] = self.expression(statement.children[0])
        elif kind == "block":
            for child in statement.children:
                if isinstance(child, Declaration):
                    self.declaration(child)
                else:
                    self.statement(child)
        elif kind in {"if", "while"}:
            statement.children[0] = self.expression(statement.children[0])
            self.statement(statement.children[1])
            if len(statement.children) > 2:
                self.statement(statement.children[2])
        elif kind == "do":
            self.statement(statement.children[0])
            statement.children[1] = self.expression(statement.children[1])
        elif kind == "for":
            init, condition, increment, body = statement.children
            if isinstance(init, Declaration):
                self.declaration(init)
            elif init is not None:
                statement.children[0] = self.expression(init)
            if condition is not None:
                statement.children[1] = self.expression(condition)
            if increment is not None:
                statement.children[2] = self.expression(increment)
            self.statement(body)
        elif kind == "switch":
            statement.children[0] = self.expression(statement.children[0])
            self.statement(statement.children[1])
        elif kind in {"case", "default", "label"}:
            if kind == "case":
                statement.children[0] = self.expression(statement.children[0])
            if statement.children and (kind != "case" or len(statement.children) > 1):
                self.statement(statement.children[-1])
        elif kind == "return" and statement.children:
            statement.children[0] = self.expression(statement.children[0])
        elif kind == "static_assert":
            statement.children[0] = self.expression(statement.children[0])
            statement.children[1] = self.expression(statement.children[1])

    @staticmethod
    def _plain_integer(expression: Expr, value) -> bool:
        if not isinstance(value, int) or isinstance(value, bool):
            return False
        if not INT_MIN <= value <= INT_MAX:
            return False
        text = expression.value
        # Suffixes change the C type and potentially the operation's width.
        # F is a hexadecimal digit and is not an integer suffix.
        if text.lower().startswith("0x"):
            return re.search(r"[uUlL]+$", text) is None
        return re.search(r"[uUlL]+$", text) is None

    def _integer_binary(self, op: str, left: int, right: int):
        if op in {"==", "!=", "<", "<=", ">", ">="}:
            return int({"==": left == right, "!=": left != right, "<": left < right,
                        "<=": left <= right, ">": left > right, ">=": left >= right}[op])
        if op == "&&":
            return int(bool(left) and bool(right))
        if op == "||":
            return int(bool(left) or bool(right))
        if op == "+": value = left + right
        elif op == "-": value = left - right
        elif op == "*": value = left * right
        elif op == "/":
            if right == 0 or (left == INT_MIN and right == -1):
                return None
            value = c_division(left, right)
        elif op == "%":
            if right == 0 or (left == INT_MIN and right == -1):
                return None
            value = left - c_division(left, right) * right
        elif op == "&": value = left & right
        elif op == "|": value = left | right
        elif op == "^": value = left ^ right
        elif op == "<<":
            if left < 0 or right < 0 or right >= 32:
                return None
            value = left << right
        elif op == ">>":
            if left < 0 or right < 0 or right >= 32:
                return None
            value = left >> right
        else:
            return None
        return value if INT_MIN <= value <= INT_MAX else None

    def expression(self, expression: Expr) -> Expr:
        if expression.kind == "stmt_expr":
            for index, child in enumerate(expression.children):
                if isinstance(child, Declaration):
                    self.declaration(child)
                elif isinstance(child, Stmt):
                    self.statement(child)
                else:
                    expression.children[index] = self.expression(child)
            return expression
        expression.children = [self.expression(child) for child in expression.children]
        kind = expression.kind
        if kind == "unary":
            operand_expr = expression.children[0]
            operand = number_value(operand_expr.value) if operand_expr.kind == "constant" else None
            if operand is not None:
                op = expression.value
                if op == "!":
                    return self.make_constant(int(not operand), expression)
                if self._plain_integer(operand_expr, operand):
                    if op == "+":
                        return self.make_constant(operand, expression)
                    if op == "-" and operand != INT_MIN:
                        return self.make_constant(-operand, expression)
                    if op == "~":
                        value = ~operand
                        if INT_MIN <= value <= INT_MAX:
                            return self.make_constant(value, expression)
        if kind == "binary":
            left_expr, right_expr = expression.children
            left = number_value(left_expr.value) if left_expr.kind == "constant" else None
            right = number_value(right_expr.value) if right_expr.kind == "constant" else None
            if left is not None and right is not None:
                op = expression.value
                # Logical operators are safe for either integer or floating
                # constants because both operands are side-effect-free literals.
                if op in {"&&", "||"}:
                    return self.make_constant(int(bool(left) and bool(right)) if op == "&&"
                                              else int(bool(left) or bool(right)), expression)
                if self._plain_integer(left_expr, left) and self._plain_integer(right_expr, right):
                    value = self._integer_binary(op, left, right)
                    if value is not None:
                        return self.make_constant(value, expression)
        if kind == "conditional":
            condition_expr = expression.children[0]
            condition = number_value(condition_expr.value) if condition_expr.kind == "constant" else None
            if condition is not None:
                # Only the selected arm is evaluated by a conditional operator.
                return expression.children[1] if condition else expression.children[2]
        return expression

    @staticmethod
    def make_constant(value, old: Expr) -> Expr:
        if isinstance(value, int) and value < 0:
            positive = Expr("constant", str(-value), extra=dict(old.extra),
                            line=old.line, column=old.column)
            return Expr("unary", "-", [positive], extra=dict(old.extra),
                        line=old.line, column=old.column)
        return Expr("constant", constant_text(value), extra=dict(old.extra), line=old.line, column=old.column)


def optimize(program: Program) -> Program:
    return Optimizer().optimize(program)
