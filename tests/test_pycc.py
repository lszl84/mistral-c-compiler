from __future__ import annotations

import os
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
CJSON_DIR = Path(os.environ.get("CJSON_DIR", str(ROOT.parent / "cJSON")))


def pycc(*args: str, input_text: str | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, "-m", "pycc", *args], cwd=ROOT, input=input_text,
        text=True, capture_output=True,
    )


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

    def test_pointer_access(self):
        self.compile_and_run("native_pointer.c", 8)

    def test_switch_and_goto(self):
        self.compile_and_run("native_switch_goto.c", 4)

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
    def test_generated_declarator_precedence(self):
        source = "int *a[3]; int (*b)[3]; int (*d[4])(double);\n"
        result = pycc("-", "--emit-c", input_text=source)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("int *a[3];", result.stdout)
        self.assertIn("int (*b)[3];", result.stdout)
        self.assertIn("int (*d[4])(double);", result.stdout)

    def test_undeclared_identifier_is_diagnostic(self):
        result = pycc("-", "--frontend-only", input_text="int main(void) { return missing; }\n")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("undeclared identifier", result.stderr)
        self.assertNotIn("Traceback", result.stderr)

    def test_local_include(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "local.h").write_text("typedef int myint;\n")
            (root / "main.c").write_text(
                '#include "local.h"\nint main(void) { myint x = 0; return x; }\n'
            )
            result = pycc(str(root / "main.c"), "--emit-c")
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("typedef int myint;", result.stdout)

    def test_preprocessor_conditional_and_hex(self):
        source = "#if 0x1F == 31 && defined(FOO)\nint x = 1;\n#else\nint x = 0;\n#endif\n"
        result = pycc("-D", "FOO=1", "-", "--emit-c", input_text=source)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("int x = 1;", result.stdout)
        self.assertNotIn("int x = 0;", result.stdout)

    def test_multiple_declarators_share_one_specifier(self):
        source = "struct S { int x; } a, b; int x, *y;\n"
        result = pycc("-", "--emit-c", input_text=source)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("struct S { int x; } a,", result.stdout)
        self.assertIn("int x,", result.stdout)
        self.assertNotIn(", int *y", result.stdout)

    def test_plain_and_signed_char_are_distinct(self):
        result = pycc("-", "--emit-c", input_text="char a; signed char b; unsigned char c;\n")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("char a;", result.stdout)
        self.assertIn("signed char b;", result.stdout)
        self.assertIn("unsigned char c;", result.stdout)

    def test_unspecified_function_parameters(self):
        source = "int f(); int main(void) { return f(1, 2); } int f() { return 0; }\n"
        result = pycc("-", "--frontend-only", input_text=source)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_file_scope_static_assert(self):
        result = pycc("-", "--emit-c", input_text="_Static_assert(sizeof(int) >= 2, \"int\");\n")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("_Static_assert", result.stdout)

    def test_optimizer_preserves_overflow_sensitive_expression(self):
        result = pycc("-", "--emit-c", input_text="int x = 0x7fffffff + 1;\n")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("0x7fffffff + 1", result.stdout)


if __name__ == "__main__":
    unittest.main()
