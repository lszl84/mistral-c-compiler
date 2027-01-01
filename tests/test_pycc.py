from __future__ import annotations

import os
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from pycc.preprocessor import preprocess
from pycc.parser import Parser
from pycc.checker import Checker
from pycc.optimizer import optimize


ROOT = Path(__file__).resolve().parents[1]
CJSON_DIR = Path(os.environ.get("CJSON_DIR", str(ROOT.parent / "cJSON")))


def pycc(*args: str, input_text: str | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, "-m", "pycc", *args], cwd=ROOT, input=input_text,
        text=True, capture_output=True,
    )


def parse_source(source: str, filename: str = "<test>", defines=None):
    parsed = preprocess(source, filename, defines=defines or [])
    return Parser(parsed, filename).parse()


@unittest.skipUnless(sys.platform == "darwin" and shutil.which("ld"),
                     "the native arm64 backend and standard linker are required")
class NativeEndToEndTests(unittest.TestCase):
    def compile_and_run(self, source: str, expected_code: int,
                        expected_stdout: str | None = ""):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "program"
            result = pycc(str(ROOT / "tests" / source), "-o", str(output))
            self.assertEqual(result.returncode, 0, result.stderr)
            run = subprocess.run([str(output)], text=True, capture_output=True)
            if expected_stdout is not None:
                self.assertEqual(run.stdout, expected_stdout)
            self.assertEqual(run.returncode, expected_code, run.stderr)

    def test_return_constant(self):
        self.compile_and_run("native_return.c", 42)

    def test_arithmetic_and_internal_call(self):
        self.compile_and_run("native_arithmetic.c", 21)

    def test_control_flow(self):
        self.compile_and_run("native_control.c", 8)

    def test_expressions_and_loops(self):
        self.compile_and_run("native_expressions.c", 11)

    def test_conditional_pointer_type(self):
        self.compile_and_run("native_conditional_pointer.c", 0)

    def test_conditional_array_bounds(self):
        self.compile_and_run("native_conditional_bounds.c", 0)

    def test_pointer_access(self):
        self.compile_and_run("native_pointer.c", 8)

    def test_integer_pointer_relocation_and_varargs_semantics(self):
        self.compile_and_run("native_semantics.c", 0)

    def test_bitfield_layout_and_access(self):
        self.compile_and_run("native_bitfields.c", 0)

    def test_bitfield_increment_and_decrement(self):
        self.compile_and_run("native_bitfield_inc_dec.c", 0)

    def test_bitfield_integer_promotions(self):
        self.compile_and_run("native_bitfield_promotions.c", 0)

    def test_integer_to_double_conversion(self):
        self.compile_and_run("native_double_convert.c", 0)

    def test_float_nan_and_conditional(self):
        self.compile_and_run("native_float_semantics.c", 0)

    def test_int64_literal_and_division(self):
        self.compile_and_run("native_int64.c", 0)

    def test_integer_constant_macros(self):
        self.compile_and_run("native_int_constants.c", 0)

    def test_sizeof_array_layout(self):
        self.compile_and_run("native_sizeof.c", 0)

    def test_darwin_passwd_layout(self):
        self.compile_and_run("native_passwd.c", 0)

    def test_compound_literal_array_length(self):
        self.compile_and_run("native_compound_literal.c", 0)

    def test_atomic_threads(self):
        self.compile_and_run("native_atomic_threads.c", 0)

    def test_int128_arithmetic(self):
        self.compile_and_run("native_int128.c", 0)

    def test_unsigned_conversions(self):
        self.compile_and_run("native_unsigned_convert.c", 0)

    def test_float_constants(self):
        self.compile_and_run("native_float_constants.c", 0)

    def test_small_aggregate_abi(self):
        self.compile_and_run("native_aggregate_abi.c", 0)

    def test_large_aggregate_abi(self):
        self.compile_and_run("native_large_aggregate.c", 0)

    def test_large_argument_copy(self):
        self.compile_and_run("native_large_argument_copy.c", 0)

    def test_aggregate_varargs(self):
        self.compile_and_run("native_va_aggregate.c", 0)

    def test_wide_string(self):
        self.compile_and_run("native_wide_string.c", 0)

    def test_integer_promotions(self):
        self.compile_and_run("native_promotions.c", 0)

    def test_old_style_function_parameters(self):
        self.compile_and_run("native_old_style.c", 0)

    def test_builtin_expect(self):
        self.compile_and_run("native_builtin_expect.c", 0)

    def test_comparison_promotions(self):
        self.compile_and_run("native_comparison_promotions.c", 0)

    def test_brace_elision(self):
        self.compile_and_run("native_brace_elision.c", 0)

    def test_chained_designators(self):
        self.compile_and_run("native_designators.c", 0)

    def test_alignment_specifiers(self):
        self.compile_and_run("native_alignas.c", 0)

    def test_type_queries_and_qualifiers(self):
        self.compile_and_run("native_type_queries.c", 0)

    def test_atomic_builtins(self):
        self.compile_and_run("native_atomic.c", 0)

    def test_variable_length_arrays(self):
        self.compile_and_run("native_vla.c", 0)

    def test_vla_abi_and_control_flow(self):
        self.compile_and_run("native_vla_abi.c", 0)

    def test_nginx_compatibility_regressions(self):
        self.compile_and_run("native_nginx_compat.c", 0)

    def test_identifier_scopes(self):
        self.compile_and_run("native_identifier_scopes.c", 0)

    def test_symbol_shadowing(self):
        self.compile_and_run("native_symbol_shadowing.c", 0)

    def test_macro_expansion_and_stack(self):
        self.compile_and_run("native_macros.c", 0)

    def test_sizeof_array_lengths(self):
        self.compile_and_run("native_array_length_sizeof.c", 0)

    def test_extern_array_redeclaration(self):
        self.compile_and_run("native_extern_array.c", 0)

    def test_float_arithmetic(self):
        self.compile_and_run("native_float_basic.c", 0)

    def test_bool_conversion(self):
        self.compile_and_run("native_bool.c", 0)

    def test_data_only_object(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "data.c"
            output = Path(directory) / "data.o"
            source.write_text("int value = 1;\n")
            result = pycc(str(source), "-c", "-o", str(output))
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(output.read_bytes()[:4], struct.pack("<I", 0xFEEDFACF))

    def test_switch_and_goto(self):
        self.compile_and_run("native_switch_goto.c", 4)

    def test_nested_switch_labels(self):
        self.compile_and_run("native_nested_switch.c", 0)

    def test_static_data_addresses(self):
        self.compile_and_run("native_data_address.c", 0)

    def test_function_address_relocation(self):
        self.compile_and_run("native_function_address.c", 0)

    def test_pthread_abi(self):
        self.compile_and_run("native_pthread.c", 0, expected_stdout="pthread ok\n")

    def test_arithmetic_operators(self):
        self.compile_and_run("native_operators.c", 121)

    def test_external_call_relocation(self):
        # putchar returns the character written; stdio need not be flushed
        # because this test exits through the native _start syscall stub.
        self.compile_and_run("native_external.c", 65, expected_stdout=None)

    def test_object_is_macho_and_can_be_written(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "native.o"
            result = pycc(str(ROOT / "tests/native_return.c"), "-c", "-o", str(output))
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(output.read_bytes()[:4], struct.pack("<I", 0xFEEDFACF))


@unittest.skipUnless(sys.platform == "darwin" and shutil.which("ld") and CJSON_DIR.is_dir(),
                     "requires the cJSON source, native arm64 backend, and standard linker")
class CJsonNativeTests(unittest.TestCase):
    def test_cjson_objects_link_and_test_program_runs(self):
        from pycc.native import linker_command
        with tempfile.TemporaryDirectory() as directory:
            objects = []
            for name in ("cJSON.c", "cJSON_Utils.c", "test.c"):
                output = Path(directory) / (name + ".o")
                result = pycc(str(CJSON_DIR / name), "-c", "-o", str(output))
                self.assertEqual(result.returncode, 0, result.stderr)
                objects.append(output)
            executable = Path(directory) / "cjson_test"
            linked = subprocess.run(linker_command(executable, objects, entry=False),
                                    cwd=ROOT, text=True, capture_output=True)
            self.assertEqual(linked.returncode, 0, linked.stderr)
            run = subprocess.run([str(executable)], text=True, capture_output=True, timeout=30)
            self.assertEqual(run.returncode, 0, run.stderr)
            self.assertIn("Version: 1.7.19", run.stdout)
            self.assertIn("Sunday", run.stdout)


@unittest.skipUnless(sys.platform == "darwin" and shutil.which("ld"),
                     "requires the native arm64 backend and standard linker")
class RoguelikeTests(unittest.TestCase):
    def test_roguelike_compiles_and_combat_runs(self):
        with tempfile.TemporaryDirectory() as directory:
            executable = Path(directory) / "roguelike"
            result = pycc(str(ROOT / "tests/roguelike.c"), "-o", str(executable))
            self.assertEqual(result.returncode, 0, result.stderr)
            run = subprocess.run([str(executable)], input="ddq", text=True,
                                 capture_output=True, timeout=15)
            self.assertEqual(run.returncode, 0, run.stderr)
            self.assertIn("Event:", run.stdout)
            self.assertIn("You hit goblin", run.stdout)
            self.assertIn("The goblin hits you", run.stdout)
            self.assertIn("The goblin is defeated", run.stdout)


class CorpusFrontendTests(unittest.TestCase):
    def test_real_world_c_corpus_frontend(self):
        names = [
            "hello.c", "basic.c", "macros.c", "macro_nested.c", "conditionals.c",
            "features.c", "types.c", "comprehensive.c", "declarators.c",
        ]
        for name in names:
            with self.subTest(name=name):
                result = pycc(str(ROOT / "tests" / name), "--frontend-only")
                self.assertEqual(result.returncode, 0, result.stderr)


class FrontendTests(unittest.TestCase):
    def test_declarator_precedence(self):
        program = parse_source("int *a[3]; int (*b)[3]; int (*d[4])(double);\n")
        types = [d.resolved_type for external in program.externals for d in external.declarators]
        self.assertEqual(types[0].kind, "array")
        self.assertEqual(types[0].element.kind, "pointer")
        self.assertEqual(types[1].kind, "pointer")
        self.assertEqual(types[1].element.kind, "array")
        self.assertEqual(types[2].kind, "array")
        self.assertEqual(types[2].element.kind, "pointer")
        self.assertEqual(types[2].element.element.kind, "function")

    def test_undeclared_identifier_is_diagnostic(self):
        result = pycc("-", "--frontend-only", input_text="int main(void) { return missing; }\n")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("undeclared identifier", result.stderr)
        self.assertNotIn("Traceback", result.stderr)

    def test_local_include(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "local.h").write_text("typedef int myint;\n")
            main = root / "main.c"
            main.write_text('#include "local.h"\nint main(void) { myint x = 0; return x; }\n')
            parsed = preprocess(main.read_text(), str(main))
            compact = "".join(parsed.source.split())
            self.assertIn("typedefintmyint;", compact)
            Parser(parsed, str(main)).parse()

    def test_preprocessor_conditional_and_hex(self):
        source = "#if 0x1F == 31 && defined(FOO)\nint x = 1;\n#else\nint x = 0;\n#endif\n"
        parsed = preprocess(source, "<test>", defines=["FOO=1"])
        compact = "".join(parsed.source.split())
        self.assertIn("intx=1;", compact)
        self.assertNotIn("intx=0;", compact)

    def test_nested_macro_alias_and_argument_prescan(self):
        source = (
            "#define INNER(x) ((x) + 1)\n"
            "#define OUTER(x) INNER(x)\n"
            "#define ALIAS OUTER\n"
            "int value = ALIAS(INNER(2));\n"
        )
        parsed = preprocess(source, "<test>")
        compact = "".join(parsed.source.split())
        self.assertNotIn("INNER", compact)
        self.assertNotIn("OUTER", compact)
        self.assertNotIn("ALIAS", compact)
        Parser(parsed, "<test>").parse()

    def test_command_line_definition_with_value(self):
        result = pycc("-DANSWER=42", "-", "--frontend-only",
                      input_text="int value = ANSWER;\n")
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_forward_declaration_then_definition(self):
        result = pycc("-", "--frontend-only", input_text=(
            "struct S; int g(struct S *); struct S { int x; };\n"
            "int f(struct S *p) { return p->x; }\n"))
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_nested_enum_and_recursive_optimizer(self):
        result = pycc("-", "--frontend-only", input_text=(
            "struct Node { struct Node *next; enum { VALUE = 7 } value; };\n"
            "int f(void) { return VALUE; }\n"))
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_standard_version_selection(self):
        result = pycc("--std", "c99", "-", "--frontend-only", input_text=(
            "#if __STDC_VERSION__ != 199901L\n#error wrong standard\n#endif\n"
            "int value;\n"))
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_longjmp_builtin_has_status_argument(self):
        result = pycc("-", "--frontend-only",
                      input_text="void f(jmp_buf buffer) { longjmp(buffer, 1); }\n")
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_multiple_declarators_share_one_specifier(self):
        program = parse_source("struct S { int x; } a, b; int x, *y;\n")
        self.assertEqual(len(program.externals), 2)
        self.assertEqual(len(program.externals[0].declarators), 2)
        self.assertEqual(len(program.externals[1].declarators), 2)
        self.assertEqual(program.externals[0].declarators[0].resolved_type.kind, "struct")
        self.assertEqual(program.externals[1].declarators[1].resolved_type.kind, "pointer")

    def test_plain_and_signed_char_are_distinct(self):
        program = parse_source("char a; signed char b; unsigned char c;\n")
        types = [external.declarators[0].resolved_type for external in program.externals]
        self.assertIsNone(types[0].signed)
        self.assertTrue(types[1].signed)
        self.assertFalse(types[2].signed)

    def test_unspecified_function_parameters(self):
        source = "int f(); int main(void) { return f(1, 2); } int f() { return 0; }\n"
        result = pycc("-", "--frontend-only", input_text=source)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_file_scope_static_assert(self):
        program = parse_source("_Static_assert(sizeof(int) >= 2, \"int\");\n")
        self.assertEqual(program.externals[0].kind, "static_assert")

    def test_optimizer_preserves_overflow_sensitive_expression(self):
        parsed = preprocess("int x = 0x7fffffff + 1;\n", "<test>")
        program = Parser(parsed, "<test>").parse()
        checker = Checker(program, "<test>")
        checker.check()
        program.checker = checker
        optimize(program)
        initializer = program.externals[0].initializers[0].value
        self.assertEqual(initializer.kind, "binary")
        self.assertEqual(initializer.value, "+")


if __name__ == "__main__":
    unittest.main()
