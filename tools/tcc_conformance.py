#!/usr/bin/env python3
"""Run TinyCC C tests using only pycc and the system linker.

The TCC sources and .expect files are data for this runner; no TCC, GCC,
Clang, or other C compiler is invoked.
"""
from __future__ import annotations

import argparse
import concurrent.futures
import json
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_TESTS = ROOT.parent / "tinycc" / "tests" / "tests2"
DIAGNOSTIC = re.compile(r"^.*?:\d+(?::\d+)?: (?:warning|error|note):")

# Tests which need TCC-specific driver options, multiple inputs, arguments,
# assembly, or platform-specific runtime support are kept out of the initial
# portable execution corpus.  They can still be inspected individually.
SPECIAL = {
    r"^(?:03_struct|33_ternary_op|34_array_assignment|39_typedef|70_floating_point_literals|73_arm64|31_args|46_grep|60_errors_and_warnings|76_dollars_in_identifiers|85_asm-outside-function|94_generic|95_bitfields|95_bitfields_ms|96_nodata_wanted|98_al_ax_extend|99_fastcall|104_inline|104\+_inline|106_versym|108_constructor|112_backtrace|113_btdll|114_bound_signal|115_bound_setjmp|116_bound_setjmp2|117_builtins|120_alias|120\+_alias|127_asm_goto|139_arm64_errors|140_arm64_extasm|141_riscv_asm|144_tls|145_winarm64_interlocked|146_tls_extern|147_tls_shared|148_linker_symbols|159_eh_frame_dwarf|160_r_eh_frame)_",
}


def diagnostic_free(text: str) -> str:
    lines = [line for line in text.splitlines() if not DIAGNOSTIC.match(line)]
    return "\n".join(re.sub(r"\s+", " ", line).strip() for line in lines)


def run_one(source: Path, tests_dir: Path, timeout: float, compile_timeout: float) -> dict:
    name = source.name
    expected_path = source.with_suffix(".expect")
    expected = expected_path.read_text(errors="replace") if expected_path.exists() else None
    result = {"file": name, "expected": expected is not None, "expected_text": expected}
    started = time.monotonic()
    try:
        with tempfile.TemporaryDirectory(prefix="pycc-tcc-") as directory:
            executable = Path(directory) / "program"
            compile_result = subprocess.run(
                [sys.executable, "-m", "pycc", str(source), "-I", str(tests_dir), "-o", str(executable)],
                cwd=ROOT, text=True, capture_output=True, timeout=compile_timeout,
            )
            result["compile_returncode"] = compile_result.returncode
            result["compile_stderr"] = compile_result.stderr
            if compile_result.returncode:
                result["status"] = "COMPILE_ERROR"
                return result
            try:
                run_result = subprocess.run(
                    [str(executable)], text=True, capture_output=True, timeout=timeout,
                )
                result.update(
                    status="RUN", returncode=run_result.returncode,
                    stdout=run_result.stdout, stderr=run_result.stderr,
                )
                if expected is not None:
                    actual_normalized = diagnostic_free(run_result.stdout)
                    expected_normalized = diagnostic_free(expected)
                    result["output_match"] = actual_normalized == expected_normalized
                    if not result["output_match"]:
                        result["status"] = "OUTPUT_MISMATCH"
                if run_result.returncode < 0:
                    result["status"] = "CRASH"
            except subprocess.TimeoutExpired as error:
                def text(value):
                    return value.decode(errors="replace") if isinstance(value, bytes) else (value or "")
                result.update(status="TIMEOUT", stdout=text(error.stdout), stderr=text(error.stderr))
    except subprocess.TimeoutExpired:
        result["status"] = "COMPILE_TIMEOUT"
    except Exception as error:  # keep the corpus running after a bad test
        result.update(status="ERROR", error=repr(error))
    result["seconds"] = round(time.monotonic() - started, 3)
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tests-dir", type=Path, default=DEFAULT_TESTS)
    parser.add_argument("--include", help="regular expression for source filenames")
    parser.add_argument("--exclude", help="regular expression for source filenames to skip")
    parser.add_argument("--timeout", type=float, default=3.0, help="execution timeout in seconds")
    parser.add_argument("--compile-timeout", type=float, default=30.0)
    parser.add_argument("--jobs", type=int, default=4)
    parser.add_argument("--list", action="store_true")
    parser.add_argument("--output", type=Path, help="write full JSON results here")
    args = parser.parse_args(argv)

    include = re.compile(args.include) if args.include else None
    exclude = re.compile(args.exclude) if args.exclude else None
    special = re.compile(next(iter(SPECIAL)).removesuffix("_"))
    sources = []
    for source in sorted(args.tests_dir.glob("*.c")):
        if not source.with_suffix(".expect").exists():
            continue
        if include and not include.search(source.name):
            continue
        if exclude and exclude.search(source.name):
            continue
        if special.search(source.name):
            continue
        sources.append(source)
    if args.list:
        for source in sources:
            print(source.name)
        return 0

    results = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, args.jobs)) as executor:
        futures = [executor.submit(run_one, source, args.tests_dir, args.timeout, args.compile_timeout)
                   for source in sources]
        for future in concurrent.futures.as_completed(futures):
            result = future.result()
            results.append(result)
            print(f"{result['status']:16} {result['file']}")
    results.sort(key=lambda item: item["file"])
    counts: dict[str, int] = {}
    for result in results:
        counts[result["status"]] = counts.get(result["status"], 0) + 1
    print("SUMMARY", json.dumps(counts, sort_keys=True))
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(results, indent=2, sort_keys=True))
    return 1 if any(result["status"] not in {"RUN"} and not result.get("output_match") for result in results) else 0


if __name__ == "__main__":
    raise SystemExit(main())
