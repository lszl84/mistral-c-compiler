"""A compact C preprocessor.

System headers are deliberately left as #include directives in the generated C
translation unit.  The pycc parser handles the source translation unit itself;
the system compiler remains responsible for the declarations in those headers.
Object-like and function-like macros, conditional inclusion, and the usual
built-in macros are implemented here.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import datetime as _datetime
from bisect import bisect_right
import os
import re
import sys
from typing import Iterable

from .errors import CompileError, Diagnostic, SourceLocation
from .darwin_constants import ERRNO_CONSTANTS, POSIX_CONSTANTS, STDINT_CONSTANTS, ZLIB_CONSTANTS
from .lexer import Lexer, Token


@dataclass
class Macro:
    name: str
    params: list[str] | None = None  # None means object-like
    variadic: bool = False
    variadic_name: str | None = None
    replacement: list[Token] = field(default_factory=list)
    line: int = 1


@dataclass
class Preprocessed:
    tokens: list[Token]
    includes: list[str]
    pragmas: list[str]
    source: str
    diagnostics: list[Diagnostic] = field(default_factory=list)


class Preprocessor:
    def __init__(self, source: str, filename: str = "<input>",
                 include_dirs: Iterable[str] = (), defines: Iterable[str] = (),
                 std: str = "c11"):
        self.source = source
        self.filename = filename
        self.include_dirs = list(include_dirs)
        self.macros: dict[str, Macro] = {}
        self.counter = [0]
        self.includes: list[str] = []
        self.pragmas: list[str] = []
        self.diagnostics: list[Diagnostic] = []
        self.include_stack: list[str] = []
        self.once_files: set[str] = set()
        self.macro_stack: dict[str, list[Macro | None]] = {}
        if not filename.startswith("<"):
            self.include_stack.append(os.path.abspath(filename))
        self._install_builtins()
        versions = {
            "c99": "199901L", "c11": "201112L", "c17": "201712L", "c23": "202311L",
        }
        if std in {"c89", "c90"}:
            self.macros.pop("__STDC_VERSION__", None)
        else:
            self.macros["__STDC_VERSION__"] = self._object_macro(
                "__STDC_VERSION__", versions.get(std, "201112L"))
        for definition in defines:
            self.define_from_text(definition, "<command-line>")
        if "NDEBUG" in self.macros:
            self._set_assert_macro()

    def _install_builtins(self) -> None:
        self.macros["__STDC__"] = self._object_macro("__STDC__", "1")
        self.macros["__STDC_HOSTED__"] = self._object_macro("__STDC_HOSTED__", "1")
        for name in ("__APPLE__", "__arm64__", "__aarch64__", "__LP64__"):
            self.macros[name] = self._object_macro(name, "1")
        for name in ("__has_include", "__has_include_next"):
            self.macros[name] = self._object_macro(name, "1")
        self.macros["__STDC_VERSION__"] = self._object_macro("__STDC_VERSION__", "202311L")
        # __cplusplus is intentionally not defined in a C translation unit.
        # Defining it to 0 would still make #ifdef __cplusplus true.
        # Common macros whose definitions would otherwise be hidden inside a
        # system header which pycc intentionally leaves for the C backend.
        for name, text in {
            "NULL": "((void *)0)", "EXIT_SUCCESS": "0", "EXIT_FAILURE": "1",
            "EOF": "(-1)", "SEEK_SET": "0", "SEEK_CUR": "1", "SEEK_END": "2",
            "RAND_MAX": "2147483647", "true": "1", "false": "0",
            "DBL_MAX": "1.7976931348623157e+308",
            "DBL_MIN": "2.2250738585072014e-308",
            "DBL_EPSILON": "2.220446049250313e-16",
            "FLT_MAX": "3.402823466e+38F",
            "FLT_MIN": "1.175494351e-38F",
            "FLT_EPSILON": "1.192092896e-7F",
            "NAN": "(0.0/0.0)", "INFINITY": "(1.0/0.0)",
            "HUGE_VAL": "(1.0/0.0)", "HUGE_VALF": "(1.0F/0.0F)",
            "HUGE_VALL": "(1.0L/0.0L)",
            "errno": "(*(__error()))",
        }.items():
            self.macros[name] = self._object_macro(name, text)
        for name, text in {
            "CHAR_BIT": "8", "SCHAR_MAX": "127", "SCHAR_MIN": "-128", "UCHAR_MAX": "255",
            "SHRT_MAX": "32767", "SHRT_MIN": "-32768", "USHRT_MAX": "65535",
            "INT_MAX": "2147483647", "INT_MIN": "-2147483648", "UINT_MAX": "4294967295",
            "INT32_MAX": "2147483647", "INT32_MIN": "(-2147483647-1)", "UINT32_MAX": "4294967295U",
            "LONG_MAX": "9223372036854775807", "LONG_MIN": "-9223372036854775808",
            "ULONG_MAX": "18446744073709551615", "LLONG_MAX": "9223372036854775807",
            "LLONG_MIN": "-9223372036854775808", "ULLONG_MAX": "18446744073709551615",
            "SIZE_MAX": "18446744073709551615", "PTRDIFF_MAX": "9223372036854775807",
            "PTRDIFF_MIN": "-9223372036854775808", "INTPTR_MAX": "9223372036854775807",
            "INTPTR_MIN": "-9223372036854775808", "UINTPTR_MAX": "18446744073709551615",
            "INTMAX_MAX": "9223372036854775807", "INTMAX_MIN": "-9223372036854775808",
            "UINTMAX_MAX": "18446744073709551615", "SIZEOF_CHAR": "1", "SIZEOF_SHORT": "2",
            "SIZEOF_INT": "4", "SIZEOF_LONG": "8", "SIZEOF_LONG_LONG": "8",
            "SIZEOF_VOID_P": "8", "SIZEOF_SIZE_T": "8", "SIZEOF_OFF_T": "8",
            "SIZEOF_TIME_T": "8", "SIZEOF_CURL_OFF_T": "8", "SIZEOF_FLOAT": "4",
            "SIZEOF_DOUBLE": "8", "SIZEOF_LONG_DOUBLE": "16",
            "__WCHAR_TYPE__": "int", "__WCHAR_MAX__": "2147483647", "__WCHAR_MIN__": "(-2147483647-1)",
            "__SIZE_TYPE__": "unsigned long",
        }.items():
            self.macros[name] = self._object_macro(name, text)
        for bits, modifier in ((8, "hh"), (16, "h"), (32, ""), (64, "ll")):
            for name, conversion in (("d", "d"), ("i", "i"), ("o", "o"),
                                     ("u", "u"), ("x", "x"), ("X", "X")):
                text = f'"{modifier}{conversion}"'
                self.macros[f"PRI{name}{bits}"] = self._object_macro(f"PRI{name}{bits}", text)
                self.macros[f"SCN{name}{bits}"] = self._object_macro(f"SCN{name}{bits}", text)
                for family in ("LEAST", "FAST"):
                    alias = f"PRI{name}{family}{bits}"
                    self.macros[alias] = self._object_macro(alias, text)
                    alias = f"SCN{name}{family}{bits}"
                    self.macros[alias] = self._object_macro(alias, text)
        for name, conversion in (("d", "d"), ("i", "i"), ("o", "o"),
                                 ("u", "u"), ("x", "x"), ("X", "X")):
            for prefix, modifier in (("PTR", "l"), ("MAX", "j")):
                text = f'"{modifier}{conversion}"'
                self.macros[f"PRI{name}{prefix}"] = self._object_macro(f"PRI{name}{prefix}", text)
                self.macros[f"SCN{name}{prefix}"] = self._object_macro(f"SCN{name}{prefix}", text)
        for name, text in {
            "UINT32_MAX": "4294967295U", "UINT16_MAX": "65535U",
            "INT64_MAX": "9223372036854775807L", "UINT64_MAX": "18446744073709551615UL",
            "INT64_MIN": "(-9223372036854775807L-1)",
            "AF_UNSPEC": "0", "AF_UNIX": "1", "AF_INET": "2", "AF_INET6": "30",
            "PF_UNSPEC": "0", "PF_UNIX": "1", "PF_INET": "2", "PF_INET6": "30",
            "SOCK_STREAM": "1", "SOCK_DGRAM": "2", "SOCK_RAW": "3",
            "SOL_SOCKET": "0xffff", "SO_REUSEADDR": "0x0004", "SO_NOSIGPIPE": "0x1022",
            "SO_KEEPALIVE": "0x0008", "O_EXCL": "0x00000800",
            "SIGPIPE": "13", "SIG_DFL": "((void (*)(int))0)", "SIG_IGN": "((void (*)(int))1)",
            "SIG_ERR": "((void (*)(int))-1)", "SIG_HOLD": "((void (*)(int))5)",
            "EINVAL": "22", "EAGAIN": "35", "EWOULDBLOCK": "35", "EINTR": "4", "ENOMEM": "12",
            "EINPROGRESS": "36", "EALREADY": "37", "ECONNRESET": "54",
            "ENOTCONN": "57", "EPIPE": "32", "EBADF": "9", "ENOENT": "2",
            "EACCES": "13", "EEXIST": "17", "ENOSPC": "28", "EMFILE": "24",
            "ENFILE": "23", "EISCONN": "56", "ESHUTDOWN": "58",
            "ETOOMANYREFS": "59", "ETIMEDOUT": "60", "ECONNREFUSED": "61",
            "EHOSTUNREACH": "65", "ENOBUFS": "55", "EADDRINUSE": "48",
            "EADDRNOTAVAIL": "49", "ENETDOWN": "50", "ENETUNREACH": "51",
            "ENETRESET": "52", "ECONNABORTED": "53", "EOPNOTSUPP": "102",
            "EPROTONOSUPPORT": "43", "EAFNOSUPPORT": "47", "ENOTSOCK": "88",
            "EDESTADDRREQ": "39", "EMSGSIZE": "40", "EPROTOTYPE": "41",
            "ENOPROTOOPT": "42", "EISDIR": "21", "ENOTDIR": "20", "ENOTEMPTY": "66",
            "FIONBIO": "0x8004667e", "FIONREAD": "0x4004667f",
            "O_NONBLOCK": "0x00000004", "O_CLOEXEC": "0x01000000",
            "F_DUPFD": "0", "F_GETFD": "1", "F_SETFD": "2", "F_GETFL": "3",
            "F_OK": "0", "X_OK": "1", "W_OK": "2", "R_OK": "4",
            "F_GETLK": "7", "F_SETLK": "8", "F_SETLKW": "9",
            "F_RDLCK": "1", "F_UNLCK": "2", "F_WRLCK": "3", "F_FULLFSYNC": "51",
            "RTLD_LAZY": "0x1", "RTLD_NOW": "0x2", "RTLD_LOCAL": "0x4",
            "RTLD_GLOBAL": "0x8", "RTLD_NOLOAD": "0x10", "RTLD_NODELETE": "0x80",
            "RTLD_FIRST": "0x100", "_SC_PAGESIZE": "29", "_SC_PAGE_SIZE": "29",
            "PROT_NONE": "0x0", "PROT_READ": "0x1", "PROT_WRITE": "0x2", "PROT_EXEC": "0x4",
            "MAP_SHARED": "0x0001", "MAP_PRIVATE": "0x0002", "MAP_FIXED": "0x0010",
            "MAP_FILE": "0x0000", "MAP_ANON": "0x1000", "MAP_ANONYMOUS": "0x1000",
            "MAP_FAILED": "((void *)-1)", "FILENAME_MAX": "1024",
            "PATH_MAX": "1024", "MAXPATHLEN": "1024",
            "F_SETFL": "4", "F_GETOWN": "5", "F_SETOWN": "6", "FD_CLOEXEC": "1",
            "MSG_NOSIGNAL": "0x80000", "TCP_NODELAY": "0x01", "FD_SETSIZE": "1024",
            "S_IRUSR": "0400", "S_IWUSR": "0200", "S_IXUSR": "0100",
            "S_IRGRP": "0040", "S_IWGRP": "0020", "S_IXGRP": "0010",
            "S_IROTH": "0004", "S_IWOTH": "0002", "S_IXOTH": "0001",
            "INADDR_ANY": "0", "INADDR_BROADCAST": "0xffffffff", "INADDR_NONE": "0xffffffff",
            "st_atime": "st_atimespec.tv_sec", "st_mtime": "st_mtimespec.tv_sec",
            "st_ctime": "st_ctimespec.tv_sec", "st_birthtime": "st_birthtimespec.tv_sec",
            "IPPROTO_IP": "0", "IPPROTO_TCP": "6", "IPPROTO_UDP": "17", "SOL_TCP": "6",
        }.items():
            self.macros[name] = self._object_macro(name, text)
        for name, value in ERRNO_CONSTANTS.items():
            self.macros[name] = self._object_macro(name, str(value))
        for name, value in POSIX_CONSTANTS.items():
            self.macros[name] = self._object_macro(name, str(value))
        for name, value in STDINT_CONSTANTS.items():
            if name in self.macros:
                continue
            text = str(value)
            if name.startswith("UINT") and value > 0x7fffffff:
                text += "U" if value <= 0xffffffff else "UL"
            elif name.startswith("INT64"):
                text += "L"
            self.macros[name] = self._object_macro(name, text)
        for name, value in ZLIB_CONSTANTS.items():
            if name not in self.macros:
                text = str(value) if value >= 0 else f"({value})"
                self.macros[name] = self._object_macro(name, text)
        for name in ("HUGE_VAL", "HUGE_VALF", "HUGE_VALL"):
            self.macros[name] = self._object_macro(name, "INFINITY")
        self.macros["sa_handler"] = self._object_macro("sa_handler", "__sigaction_u.__sa_handler")
        self.macros["sa_sigaction"] = self._object_macro("sa_sigaction", "__sigaction_u.__sa_sigaction")
        self.define_directive("va_start(ap, last) __builtin_va_start(ap, last)", 1)
        self.define_directive("va_end(ap) __builtin_va_end(ap)", 1)
        self.define_directive("va_arg(ap, type) __builtin_va_arg(ap, type)", 1)
        self.define_directive("va_copy(dest, src) __builtin_va_copy(dest, src)", 1)
        self.define_directive(
            "IN6_IS_ADDR_V4MAPPED(a) ((a)->s6_addr[0] == 0 && (a)->s6_addr[1] == 0 && "
            "(a)->s6_addr[2] == 0 && (a)->s6_addr[3] == 0 && (a)->s6_addr[4] == 0 && "
            "(a)->s6_addr[5] == 0 && (a)->s6_addr[6] == 0 && (a)->s6_addr[7] == 0 && "
            "(a)->s6_addr[8] == 0 && (a)->s6_addr[9] == 0 && (a)->s6_addr[10] == 0xff && "
            "(a)->s6_addr[11] == 0xff)", 1)
        self.define_directive(
            "IN6_IS_ADDR_UNSPECIFIED(a) (((a)->s6_addr[0] | (a)->s6_addr[1] | "
            "(a)->s6_addr[2] | (a)->s6_addr[3] | (a)->s6_addr[4] | (a)->s6_addr[5] | "
            "(a)->s6_addr[6] | (a)->s6_addr[7] | (a)->s6_addr[8] | (a)->s6_addr[9] | "
            "(a)->s6_addr[10] | (a)->s6_addr[11] | (a)->s6_addr[12] | (a)->s6_addr[13] | "
            "(a)->s6_addr[14] | (a)->s6_addr[15]) == 0)", 1)
        self.define_directive("_W_INT(w) (w)", 1)
        self.define_directive("S_ISBLK(m) (((m) & S_IFMT) == S_IFBLK)", 1)
        self.define_directive("S_ISCHR(m) (((m) & S_IFMT) == S_IFCHR)", 1)
        self.define_directive("S_ISDIR(m) (((m) & S_IFMT) == S_IFDIR)", 1)
        self.define_directive("S_ISFIFO(m) (((m) & S_IFMT) == S_IFIFO)", 1)
        self.define_directive("S_ISREG(m) (((m) & S_IFMT) == S_IFREG)", 1)
        self.define_directive("S_ISLNK(m) (((m) & S_IFMT) == S_IFLNK)", 1)
        self.define_directive("S_ISSOCK(m) (((m) & S_IFMT) == S_IFSOCK)", 1)
        self.define_directive("S_ISWHT(m) (((m) & S_IFMT) == S_IFWHT)", 1)
        self.define_directive("WTERMSIG(x) ((x) & 127)", 1)
        self.define_directive("WEXITSTATUS(x) (((x) >> 8) & 0xff)", 1)
        self.define_directive("WSTOPSIG(x) ((x) >> 8)", 1)
        self.define_directive("WIFEXITED(x) (((x) & 127) == 0)", 1)
        self.define_directive("WIFSIGNALED(x) (((x) & 127) != 0 && ((x) & 127) != 127)", 1)
        self.define_directive("WIFSTOPPED(x) (((x) & 127) == 127 && ((x) >> 8) != 0x13)", 1)
        self.define_directive("WIFCONTINUED(x) (((x) & 127) == 127 && ((x) >> 8) == 0x13)", 1)
        self.define_directive("WCOREDUMP(x) ((x) & 0x80)", 1)
        self.define_directive("CMSG_SPACE(l) (12 + (((l) + 3) & ~3))", 1)
        self.define_directive("CMSG_LEN(l) (12 + (l))", 1)
        self.define_directive("CMSG_DATA(cmsg) ((unsigned char *)(cmsg) + 12)", 1)
        self.define_directive(
            "CMSG_FIRSTHDR(mhdr) ((mhdr)->msg_controllen >= 12 ? "
            "(struct cmsghdr *)(mhdr)->msg_control : (struct cmsghdr *)0)", 1)
        self.define_directive(
            "CMSG_NXTHDR(mhdr, cmsg) ((char *)(cmsg) == (char *)0 ? CMSG_FIRSTHDR(mhdr) : "
            "((((unsigned char *)(cmsg) + (((cmsg)->cmsg_len + 3) & ~3) + 12) > "
            "((unsigned char *)(mhdr)->msg_control + (mhdr)->msg_controllen)) ? "
            "(struct cmsghdr *)0 : (struct cmsghdr *)(void *)((unsigned char *)(cmsg) + "
            "(((cmsg)->cmsg_len + 3) & ~3))))", 1)
        self.define_directive(
            "EV_SET(kevp, a, b, c, d, e, f) ((kevp)->ident = (a), (kevp)->filter = (b), "
            "(kevp)->flags = (c), (kevp)->fflags = (d), (kevp)->data = (e), (kevp)->udata = (f))", 1)
        self.define_directive("pg_attribute_aligned(a) _Alignas(a)", 1)
        self.define_directive("pg_attribute_packed()", "", 1)
        self.define_directive("signbit(X) ((X)<0 || ((X)==0 && 1.0/(X)<0))", 1)
        self.define_directive("isnan(X) ((X)!=(X))", 1)
        for name, suffix in {
            "INT8_C": "", "UINT8_C": "", "INT16_C": "", "UINT16_C": "",
            "INT32_C": "", "UINT32_C": "U", "INT64_C": "L", "UINT64_C": "UL",
            "INTMAX_C": "L", "UINTMAX_C": "UL",
        }.items():
            directive = f"{name}(value) value##{suffix}" if suffix else f"{name}(value) value"
            self.define_directive(directive, 1)
        self.macros["_PTHREAD_MUTEX_SIG_init"] = self._object_macro(
            "_PTHREAD_MUTEX_SIG_init", "0x32AAABA7")
        self.macros["PTHREAD_MUTEX_INITIALIZER"] = self._object_macro(
            "PTHREAD_MUTEX_INITIALIZER", "{_PTHREAD_MUTEX_SIG_init, {0}}")
        self.macros["_PTHREAD_ONCE_SIG_init"] = self._object_macro(
            "_PTHREAD_ONCE_SIG_init", "0x30B1BCBA")
        self.macros["PTHREAD_ONCE_INIT"] = self._object_macro(
            "PTHREAD_ONCE_INIT", "{_PTHREAD_ONCE_SIG_init, {0}}")
        for name, text in {
            "PTHREAD_MUTEX_RECURSIVE": "2", "PTHREAD_CREATE_JOINABLE": "1",
            "PTHREAD_CREATE_DETACHED": "2",
        }.items():
            self.macros[name] = self._object_macro(name, text)
        for name, value in {
            "__ATOMIC_RELAXED": "0", "__ATOMIC_CONSUME": "1", "__ATOMIC_ACQUIRE": "2",
            "__ATOMIC_RELEASE": "3", "__ATOMIC_ACQ_REL": "4", "__ATOMIC_SEQ_CST": "5",
        }.items():
            self.macros[name] = self._object_macro(name, value)
        for directive in (
            "atomic_init(object, desired) __atomic_store_n((object), (desired), __ATOMIC_RELAXED)",
            "atomic_store_explicit(object, desired, order) __atomic_store_n((object), (desired), (order))",
            "atomic_store(object, desired) __atomic_store_n((object), (desired), __ATOMIC_SEQ_CST)",
            "atomic_load_explicit(object, order) __atomic_load_n((object), (order))",
            "atomic_load(object) __atomic_load_n((object), __ATOMIC_SEQ_CST)",
            "atomic_exchange_explicit(object, desired, order) __atomic_exchange_n((object), (desired), (order))",
            "atomic_exchange(object, desired) __atomic_exchange_n((object), (desired), __ATOMIC_SEQ_CST)",
            "atomic_compare_exchange_strong_explicit(object, expected, desired, success, failure) __atomic_compare_exchange_n((object), (expected), (desired), 0, (success), (failure))",
            "atomic_compare_exchange_strong(object, expected, desired) __atomic_compare_exchange_n((object), (expected), (desired), 0, __ATOMIC_SEQ_CST, __ATOMIC_SEQ_CST)",
            "atomic_compare_exchange_weak_explicit(object, expected, desired, success, failure) __atomic_compare_exchange_n((object), (expected), (desired), 1, (success), (failure))",
            "atomic_compare_exchange_weak(object, expected, desired) __atomic_compare_exchange_n((object), (expected), (desired), 1, __ATOMIC_SEQ_CST, __ATOMIC_SEQ_CST)",
            "atomic_fetch_add(object, operand) __atomic_fetch_add((object), (operand), __ATOMIC_SEQ_CST)",
            "atomic_fetch_sub(object, operand) __atomic_fetch_sub((object), (operand), __ATOMIC_SEQ_CST)",
            "atomic_fetch_or(object, operand) __atomic_fetch_or((object), (operand), __ATOMIC_SEQ_CST)",
            "atomic_fetch_xor(object, operand) __atomic_fetch_xor((object), (operand), __ATOMIC_SEQ_CST)",
            "atomic_fetch_and(object, operand) __atomic_fetch_and((object), (operand), __ATOMIC_SEQ_CST)",
            "atomic_thread_fence(order) __atomic_thread_fence(order)",
            "atomic_signal_fence(order) __atomic_signal_fence(order)",
            "atomic_is_lock_free(OBJ) __atomic_is_lock_free(sizeof(*(OBJ)), (OBJ))",
        ):
            self.define_directive(directive, 1)
        for name, replacement in {
            "atomic_fetch_add_explicit": "__atomic_fetch_add",
            "atomic_fetch_sub_explicit": "__atomic_fetch_sub",
            "atomic_fetch_or_explicit": "__atomic_fetch_or",
            "atomic_fetch_xor_explicit": "__atomic_fetch_xor",
            "atomic_fetch_and_explicit": "__atomic_fetch_and",
        }.items():
            self.macros[name] = self._object_macro(name, replacement)
        self._set_assert_macro()
        self.define_directive("offsetof(type, member) __builtin_offsetof(type, member)", 1)
        self.define_directive("FD_ZERO(p) memset((p), 0, sizeof(*(p)))", 1)
        self.define_directive("FD_SET(fd, p) ((p)->fds_bits[(fd) / 32] |= (1U << ((fd) % 32)))", 1)
        self.define_directive("FD_CLR(fd, p) ((p)->fds_bits[(fd) / 32] &= ~(1U << ((fd) % 32)))", 1)
        self.define_directive("FD_ISSET(fd, p) ((p)->fds_bits[(fd) / 32] & (1U << ((fd) % 32)))", 1)
        for name, value in {
            "S_IFMT": "0170000", "S_IFSOCK": "0140000", "S_IFLNK": "0120000",
            "S_IFREG": "0100000", "S_IFBLK": "0060000", "S_IFDIR": "0040000",
            "S_IFCHR": "0020000", "S_IFIFO": "0010000",
        }.items():
            self.macros[name] = self._object_macro(name, value)
        for name, value in {
            "S_ISBLK": "S_IFBLK", "S_ISCHR": "S_IFCHR", "S_ISDIR": "S_IFDIR",
            "S_ISFIFO": "S_IFIFO", "S_ISREG": "S_IFREG", "S_ISLNK": "S_IFLNK",
            "S_ISSOCK": "S_IFSOCK",
        }.items():
            self.define_directive(f"{name}(m) (((m) & S_IFMT) == {value})", 1)

    def _set_assert_macro(self) -> None:
        if "NDEBUG" in self.macros:
            self.define_directive("assert(expr) ((void)0)", 1)
        else:
            assert_function = "__assert_rtn" if sys.platform == "darwin" else "__assert_fail"
            self.define_directive(f"assert(expr) ((expr) ? (void)0 : {assert_function}(#expr, __FILE__, __LINE__, __func__))", 1)

    def _object_macro(self, name: str, text: str) -> Macro:
        toks = Lexer(text, self.filename).tokenize()[:-1]
        return Macro(name, replacement=toks)

    def error(self, message: str, line: int, column: int = 1):
        raise CompileError(message, SourceLocation(self.filename, line, column))

    def define_from_text(self, text: str, filename: str = "<command-line>") -> None:
        # Command-line definitions use the same grammar as #define, without the
        # leading '#define'.
        toks = Lexer(text, filename).tokenize()[:-1]
        if not toks or toks[0].kind != "IDENT":
            raise CompileError("invalid macro definition", SourceLocation(filename, 1, 1))
        name = toks[0].value
        if len(toks) > 1 and toks[1].value == "(":
            # Parse as a function-like macro by reconstructing a directive.
            # A command-line '=' separates the parameter list from the
            # replacement; it is not part of the macro body.
            equals = text.find("=")
            directive = text if equals < 0 else text[:equals] + " " + text[equals + 1:]
            self.define_directive(directive, 1, filename)
        else:
            replacement = toks[2:] if len(toks) > 1 and toks[1].value == "=" else toks[1:]
            self.macros[name] = Macro(name, replacement=replacement)

    @staticmethod
    def _split_logical_lines(source: str):
        """Yield (first_line_number, text) with continuations and comments joined."""
        physical = source.splitlines(keepends=True)
        i = 0
        number = 1
        in_comment = False
        while i < len(physical):
            first = number
            text = physical[i]
            number += 1
            i += 1
            in_comment = Preprocessor._comment_state(text, in_comment)
            while i < len(physical) and (text.rstrip("\r\n").endswith("\\") or in_comment):
                next_text = physical[i]
                if text.rstrip("\r\n").endswith("\\"):
                    text = text.rstrip("\r\n")[:-1] + next_text
                else:
                    text += next_text
                number += 1
                i += 1
                in_comment = Preprocessor._comment_state(next_text, in_comment)
            yield first, text

    @staticmethod
    def _directive(line: str):
        """Return (hash position, directive text), or None for ordinary code."""
        # A # only starts a directive at the beginning of a logical line,
        # ignoring horizontal whitespace.  Comments are handled by the lexer;
        # this conservative check avoids most false positives in block comments.
        m = re.match(r"[ \t]*#", line)
        if not m:
            return None
        rest = line[m.end():].lstrip(" \t")
        m2 = re.match(r"([A-Za-z_][A-Za-z0-9_]*)?", rest)
        word = m2.group(1) or ""
        return m.start(), word, rest[m2.end():]

    @staticmethod
    def _comment_state(line: str, in_comment: bool) -> bool:
        """Track enough comment state to avoid treating commented-out # as a directive."""
        i = 0
        quote = None
        escaped = False
        while i < len(line):
            if in_comment:
                end = line.find("*/", i)
                if end < 0:
                    return True
                in_comment = False
                i = end + 2
                continue
            c = line[i]
            if quote:
                if escaped:
                    escaped = False
                elif c == "\\":
                    escaped = True
                elif c == quote:
                    quote = None
                i += 1
                continue
            if c in "\"'":
                quote = c
                i += 1
                continue
            if line.startswith("//", i):
                break
            if line.startswith("/*", i):
                in_comment = True
                i += 2
                continue
            i += 1
        return in_comment

    def _resolve_include(self, rest: str, line: int):
        """Return (path, quoted) for a local include, or (None, quoted)."""
        rest = rest.strip()
        quoted = rest.startswith('"')
        if quoted:
            match = re.match(r'"([^"]+)"', rest)
            name = match.group(1) if match else None
        elif rest.startswith("<"):
            match = re.match(r"<([^>]+)>", rest)
            name = match.group(1) if match else None
            quoted = False
        else:
            return None, False
        if not name:
            self.error("malformed #include directive", line)
            return None, quoted
        candidates: list[str] = []
        if quoted:
            base = os.path.dirname(os.path.abspath(self.filename)) if not self.filename.startswith("<") else os.getcwd()
            candidates.append(os.path.join(base, name))
        candidates.extend(os.path.join(directory, name) for directory in self.include_dirs)
        for candidate in candidates:
            if os.path.isfile(candidate):
                return os.path.abspath(candidate), quoted
        return None, quoted

    def _resolve_include_next(self, name: str) -> str | None:
        for directory in self.include_dirs:
            candidate = os.path.join(directory, name)
            if os.path.isfile(candidate):
                return os.path.abspath(candidate)
        return None

    def _inline_local_include(self, path: str) -> Preprocessed:
        if path in self.once_files:
            return Preprocessed([], [], [], "", [])
        if path in self.include_stack:
            try:
                with open(path, encoding="utf-8") as handle:
                    source = handle.read()
            except OSError as error:
                self.error(str(error), 1)
            prefix = source[:20000]
            guard = re.search(r'#\s*ifndef\s+([A-Za-z_][A-Za-z0-9_]*)', prefix)
            if guard is None:
                guard = re.search(r'#\s*if\s+!\s*defined\s*\(\s*([A-Za-z_][A-Za-z0-9_]*)\s*\)', prefix)
            if (guard is not None and guard.group(1) in self.macros) or \
                    re.search(r'#\s*pragma\s+once', prefix):
                return Preprocessed([], [], [], "", [])
            self.error(f"recursive include of '{path}'", 1)
        try:
            with open(path, encoding="utf-8") as handle:
                source = handle.read()
        except OSError as error:
            self.error(str(error), 1)
        if re.search(r'#\s*pragma\s+once', source[:20000]):
            self.once_files.add(path)
        child = Preprocessor(source, path, self.include_dirs)
        # Macros, include guards, diagnostics, and collected system headers are
        # shared across the include boundary.
        child.macros = self.macros
        child.once_files = self.once_files
        child.macro_stack = self.macro_stack
        child.includes = self.includes
        child.pragmas = self.pragmas
        child.diagnostics = self.diagnostics
        child.include_stack = self.include_stack
        child.counter = self.counter
        self.include_stack.append(path)
        try:
            return child.preprocess()
        finally:
            self.include_stack.pop()

    def preprocess(self) -> Preprocessed:
        raw_parts: list[str] = []
        # (start, end, macro generation, macro snapshot)
        regions: list[tuple[int, int, int, dict[str, Macro]]] = []
        output_tokens: list[Token] = []
        raw_length = 0
        macro_generation = 0
        # frame: [parent_active, this_branch_active, any_branch_taken, saw_else]
        conditions: list[list[bool]] = []
        in_comment = False

        def is_active() -> bool:
            return all(frame[1] for frame in conditions)

        def append_raw(text: str, snapshot: bool) -> None:
            nonlocal raw_length
            start = raw_length
            raw_parts.append(text)
            raw_length += len(text)
            if snapshot:
                regions.append((start, raw_length, macro_generation, dict(self.macros)))

        def flush() -> None:
            nonlocal raw_parts, regions, raw_length
            if not raw_parts:
                return
            text = "".join(raw_parts)
            tokens = Lexer(text, self.filename).tokenize()
            if not regions:
                expanded = self.expand_tokens(tokens)
            else:
                starts = [region[0] for region in regions]

                def snapshot_for(position: int):
                    index = bisect_right(starts, position) - 1
                    if index < 0:
                        return macro_generation, self.macros
                    return regions[index][2], regions[index][3]

                def function_macro_at(index: int, macros: dict[str, Macro]):
                    if index >= len(tokens) or tokens[index].kind != "IDENT":
                        return None
                    macro = macros.get(tokens[index].value)
                    if macro is not None and macro.params is not None and \
                            index + 1 < len(tokens) and tokens[index + 1].value == "(":
                        return macro
                    return None

                expanded = []
                i = 0
                while i < len(tokens):
                    token = tokens[i]
                    if token.kind == "EOF":
                        expanded.append(token)
                        break
                    generation, macros = snapshot_for(token.pos)
                    j = i + 1
                    # Keep a group within one macro generation.  If a
                    # function-like invocation crosses a source-line boundary,
                    # include its complete argument list in the group.
                    while j < len(tokens) and tokens[j].kind != "EOF":
                        next_generation, _ = snapshot_for(tokens[j].pos)
                        if next_generation != generation:
                            break
                        if function_macro_at(j, macros) is not None:
                            _, next_i = self._function_arguments(tokens, j + 1)
                            j = max(j + 1, next_i)
                        else:
                            j += 1
                    current_macro = function_macro_at(i, macros)
                    if current_macro is not None:
                        _, next_i = self._function_arguments(tokens, i + 1)
                        j = max(j, next_i)
                    previous_macros = self.macros
                    self.macros = macros
                    try:
                        expanded.extend(self.expand_tokens(tokens[i:j]))
                    finally:
                        self.macros = previous_macros
                    i = j
            output_tokens.extend(token for token in expanded if token.kind != "EOF")
            raw_parts = []
            regions = []
            raw_length = 0

        for line_number, raw in self._split_logical_lines(self.source):
            at_comment = in_comment
            directive = None if at_comment else self._directive(raw)
            in_comment = self._comment_state(raw, in_comment)
            if directive is None:
                if is_active():
                    append_raw(raw, True)
                else:
                    append_raw("\n" if raw.endswith("\n") else "", False)
                continue

            _, word, rest = directive
            word = word or ""
            rest = rest.strip()

            if word == "if":
                parent = is_active()
                value = self.eval_condition(rest, line_number) if parent else False
                conditions.append([parent, parent and value, parent and value, False])
                append_raw("\n" if raw.endswith("\n") else "", False)
                continue
            if word in {"ifdef", "ifndef"}:
                parent = is_active()
                name = rest.split()[0] if rest.split() else ""
                if not re.match(r"^[A-Za-z_][A-Za-z0-9_]*$", name):
                    self.error(f"#${word} expects a macro name", line_number)
                value = name in self.macros
                if word == "ifndef":
                    value = not value
                conditions.append([parent, parent and value, parent and value, False])
                append_raw("\n" if raw.endswith("\n") else "", False)
                continue
            if word == "elif":
                if not conditions or conditions[-1][3]:
                    self.error("#elif without a matching #if", line_number)
                frame = conditions[-1]
                parent = frame[0]
                value = self.eval_condition(rest, line_number) if parent and not frame[2] else False
                frame[1] = parent and not frame[2] and value
                frame[2] = frame[2] or frame[1]
                append_raw("\n" if raw.endswith("\n") else "", False)
                continue
            if word == "else":
                if not conditions or conditions[-1][3]:
                    self.error("#else without a matching #if", line_number)
                frame = conditions[-1]
                frame[1] = frame[0] and not frame[2]
                frame[2] = True
                frame[3] = True
                append_raw("\n" if raw.endswith("\n") else "", False)
                continue
            if word == "endif":
                if not conditions:
                    self.error("#endif without a matching #if", line_number)
                conditions.pop()
                append_raw("\n" if raw.endswith("\n") else "", False)
                continue

            if not is_active():
                append_raw("\n" if raw.endswith("\n") else "", False)
                continue
            if word == "include":
                path, quoted = self._resolve_include(rest, line_number)
                if path is not None:
                    flush()
                    included = self._inline_local_include(path)
                    output_tokens.extend(token for token in included.tokens if token.kind != "EOF")
                    # The included file may have changed the shared macro table.
                    macro_generation += 1
                else:
                    self.includes.append("#include " + rest)
            elif word == "define":
                self.define_directive(rest, line_number)
                macro_generation += 1
                if rest.split(None, 1)[0].split("(", 1)[0] == "NDEBUG":
                    self._set_assert_macro()
            elif word == "undef":
                name = rest.split()[0] if rest.split() else ""
                if not name:
                    self.error("#undef expects a macro name", line_number)
                self.macros.pop(name, None)
                macro_generation += 1
                if name == "NDEBUG":
                    self._set_assert_macro()
            elif word == "error":
                self.error(rest or "#error", line_number)
            elif word == "warning":
                self.diagnostics.append(Diagnostic(rest or "#warning",
                                                   SourceLocation(self.filename, line_number), "warning"))
            elif word == "pragma":
                push = re.fullmatch(r'push_macro\s*\(\s*"([^"]+)"\s*\)\s*', rest)
                pop = re.fullmatch(r'pop_macro\s*\(\s*"([^"]+)"\s*\)\s*', rest)
                if push:
                    name = push.group(1)
                    self.macro_stack.setdefault(name, []).append(self.macros.get(name))
                elif pop:
                    name = pop.group(1)
                    stack = self.macro_stack.get(name, [])
                    if not stack:
                        self.error(f"#pragma pop_macro without a matching push_macro for '{name}'", line_number)
                    macro = stack.pop()
                    if macro is None:
                        self.macros.pop(name, None)
                    else:
                        self.macros[name] = macro
                    macro_generation += 1
                else:
                    self.pragmas.append("#pragma " + rest)
            elif word == "line":
                self.pragmas.append("#line " + rest)
            elif not word:
                pass
            else:
                self.error(f"unsupported preprocessor directive '#{word}'", line_number)
            append_raw("\n" if raw.endswith("\n") else "", False)

        if conditions:
            self.error("unterminated conditional inclusion directive", len(self.source.splitlines()) or 1)

        flush()
        eof = Token("EOF", "", len(self.source.splitlines()) + 1, 1, 0, 0)
        tokens = output_tokens + [eof]
        rendered = self.render_tokens(tokens)
        return Preprocessed(tokens, self.includes, self.pragmas, rendered, self.diagnostics)

    def define_directive(self, text: str, line: int, filename: str | None = None) -> None:
        filename = filename or self.filename
        toks = Lexer(text, filename).tokenize()[:-1]
        if not toks or toks[0].kind != "IDENT":
            self.error("expected macro name after #define", line)
        name = toks[0].value
        pos = 1
        params: list[str] | None = None
        variadic = False
        variadic_name: str | None = None
        if pos < len(toks) and toks[pos].value == "(" and toks[pos].pos == toks[pos - 1].end:
            pos += 1
            params = []
            if pos < len(toks) and toks[pos].value == ")":
                pos += 1
            else:
                while pos < len(toks):
                    if toks[pos].value == "...":
                        variadic = True
                        pos += 1
                        if pos < len(toks) and toks[pos].value == ")":
                            pos += 1
                            break
                        self.error("expected ')' after '...'", line)
                    if toks[pos].kind != "IDENT":
                        self.error("expected macro parameter name", line)
                    params.append(toks[pos].value)
                    pos += 1
                    if pos < len(toks) and toks[pos].value == "...":
                        # GNU/named variadic parameter: args...
                        variadic = True
                        variadic_name = params.pop()
                        pos += 1
                        if pos < len(toks) and toks[pos].value == ")":
                            pos += 1
                            break
                        self.error("expected ')' after named variadic parameter", line)
                    if pos < len(toks) and toks[pos].value == ",":
                        pos += 1
                        continue
                    if pos < len(toks) and toks[pos].value == ")":
                        pos += 1
                        break
                    self.error("expected ',' or ')' in macro parameter list", line)
        replacement = toks[pos:]
        self.macros[name] = Macro(name=name, params=params, variadic=variadic,
                                  variadic_name=variadic_name, replacement=replacement, line=line)

    @staticmethod
    def _clone_token(tok: Token, line: int | None = None) -> Token:
        return Token(tok.kind, tok.value, line or tok.line, tok.column, tok.pos, tok.end)

    def _stringify(self, tokens: Iterable[Token]) -> str:
        word_kinds = {"IDENT", "NUMBER", "STRING", "CHAR"}
        pieces: list[str] = []
        previous: Token | None = None
        for tok in tokens:
            if previous is not None:
                separated = False
                if previous.end and tok.pos and previous.end <= tok.pos:
                    separated = previous.end < tok.pos
                else:
                    separated = previous.kind in word_kinds and tok.kind in word_kinds
                if separated:
                    pieces.append(" ")
            pieces.append(tok.value)
            previous = tok
        text = "".join(pieces)
        return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'

    def _paste(self, left: Token, right: Token) -> list[Token]:
        text = left.value + right.value
        try:
            toks = Lexer(text, self.filename).tokenize()[:-1]
            if len(toks) == 1:
                return [self._clone_token(toks[0], left.line)]
        except CompileError:
            pass
        # Invalid paste is a constraint violation, but retaining the tokens gives
        # the parser a more useful subsequent diagnostic.
        return [self._clone_token(left, left.line), self._clone_token(right, right.line)]

    def _function_arguments(self, tokens: list[Token], open_index: int):
        """Return (arguments, index after closing parenthesis)."""
        args: list[list[Token]] = []
        current: list[Token] = []
        depth = 0
        i = open_index + 1
        if i < len(tokens) and tokens[i].value == ")":
            return [[]], i + 1
        while i < len(tokens):
            value = tokens[i].value
            if value == "(":
                depth += 1
            elif value == ")":
                if depth == 0:
                    args.append(current)
                    return args, i + 1
                depth -= 1
            if value == "," and depth == 0:
                args.append(current)
                current = []
            else:
                current.append(tokens[i])
            i += 1
        raise CompileError("unterminated macro invocation")

    def _substitute(self, macro: Macro, args: list[list[Token]], invocation_line: int,
                    disabled: frozenset[str] = frozenset()) -> list[Token]:
        params = macro.params or []
        mapping: dict[str, list[Token]] = {}
        for i, param in enumerate(params):
            mapping[param] = args[i] if i < len(args) else []
        if macro.variadic:
            fixed_count = len(params)
            combined: list[Token] = []
            for index, arg in enumerate(args[fixed_count:]):
                if index:
                    combined.append(Token("PUNCT", ",", invocation_line, 1, 0, 0))
                combined.extend(arg)
            mapping["__VA_ARGS__"] = combined
            if macro.variadic_name:
                mapping[macro.variadic_name] = combined
        result: list[Token] = []
        i = 0
        repl = macro.replacement
        while i < len(repl):
            tok = repl[i]
            # # parameter
            if tok.value == "#" and i + 1 < len(repl) and repl[i + 1].value in mapping:
                value = self._stringify(mapping[repl[i + 1].value])
                result.append(Token("STRING", value, invocation_line, tok.column, tok.pos, tok.end))
                i += 2
                continue
            # token paste, including a parameter on either side
            if tok.value == "##":
                next_tok = repl[i + 1] if i + 1 < len(repl) else None
                right_tokens = mapping.get(next_tok.value, [next_tok]) if next_tok else []
                if result:
                    left = result.pop()
                    if right_tokens:
                        pasted = self._paste(left, right_tokens[0])
                        result.extend(pasted)
                        result.extend(right_tokens[1:])
                    else:
                        # GNU C's `, ##__VA_ARGS__` extension removes the
                        # comma when the variadic argument list is empty.
                        # Other empty pastes retain the left token.
                        if left.value != ",":
                            result.append(left)
                    i += 2
                    continue
                if right_tokens:
                    result.extend(right_tokens)
                    i += 2
                    continue
                i += 2
                continue
            if tok.value in mapping:
                values = mapping[tok.value]
                # If adjacent to ##, leave the parameter for the paste logic.
                if (i > 0 and repl[i - 1].value == "##") or (i + 1 < len(repl) and repl[i + 1].value == "##"):
                    result.extend(self._clone_token(t, invocation_line) for t in values)
                else:
                    # Arguments used by ordinary substitution are prescanned as
                    # a complete token sequence.  Expanding each token separately
                    # loses a nested macro's following '(' and also incorrectly
                    # disables the macro currently being substituted.
                    expanded = self.expand_tokens(values, disabled)
                    result.extend(self._clone_token(t, invocation_line) for t in expanded)
                i += 1
                continue
            result.append(self._clone_token(tok, invocation_line))
            i += 1
        # A second pass handles ## produced by parameter substitution and any
        # remaining pasted pairs.
        if any(t.value == "##" for t in result):
            cleaned: list[Token] = []
            i = 0
            while i < len(result):
                if result[i].value == "##" and cleaned and i + 1 < len(result):
                    right = result[i + 1]
                    cleaned.extend(self._paste(cleaned.pop(), right))
                    i += 2
                else:
                    cleaned.append(result[i])
                    i += 1
            result = cleaned
        return result

    def _expand_replacement_with_lookahead(self, replacement: list[Token], tokens: list[Token],
                                           next_i: int, disabled: frozenset[str], name: str):
        expanded = self.expand_tokens(replacement, disabled | {name})
        if expanded and next_i < len(tokens) and tokens[next_i].value == "(" and expanded[-1].kind == "IDENT":
            tail_name = expanded[-1].value
            tail_macro = self.macros.get(tail_name)
            if (tail_macro is not None and tail_macro.params is not None
                    and tail_name not in disabled and tail_name != name):
                _, after = self._function_arguments(tokens, next_i)
                combined = expanded + tokens[next_i:after]
                return self.expand_tokens(combined, disabled), after
        return expanded, next_i

    def expand_tokens(self, tokens: list[Token], disabled: frozenset[str] = frozenset()) -> list[Token]:
        result: list[Token] = []
        i = 0
        while i < len(tokens):
            tok = tokens[i]
            if tok.kind == "EOF":
                result.append(tok)
                i += 1
                continue
            if tok.kind == "IDENT":
                name = tok.value
                if name == "__FILE__":
                    result.append(Token("STRING", '"' + self.filename.replace("\\", "\\\\").replace('"', '\\"') + '"',
                                        tok.line, tok.column, tok.pos, tok.end))
                    i += 1
                    continue
                if name == "__LINE__":
                    result.append(Token("NUMBER", str(tok.line), tok.line, tok.column, tok.pos, tok.end))
                    i += 1
                    continue
                if name in {"__DATE__", "__TIME__"}:
                    now = _datetime.datetime.now()
                    value = now.strftime('%b %d %Y' if name == "__DATE__" else '%H:%M:%S')
                    result.append(Token("STRING", f'"{value}"', tok.line, tok.column, tok.pos, tok.end))
                    i += 1
                    continue
                if name == "__COUNTER__":
                    value = self.counter[0]
                    self.counter[0] += 1
                    result.append(Token("NUMBER", str(value), tok.line, tok.column, tok.pos, tok.end))
                    i += 1
                    continue
                macro = self.macros.get(name)
                if macro is not None and name not in disabled:
                    if macro.params is None:
                        replacement = [self._clone_token(t, tok.line) for t in macro.replacement]
                        expanded, next_i = self._expand_replacement_with_lookahead(
                            replacement, tokens, i + 1, disabled, name)
                        result.extend(expanded)
                        i = next_i
                        continue
                    if i + 1 < len(tokens) and tokens[i + 1].value == "(":
                        args, next_i = self._function_arguments(tokens, i + 1)
                        expected = len(macro.params or [])
                        if expected == 0 and len(args) == 1 and not args[0]:
                            args = []
                        if not macro.variadic and len(args) != expected:
                            self.error(f"macro '{name}' expects {expected} argument(s), got {len(args)}", tok.line, tok.column)
                        if macro.variadic and len(args) < expected:
                            self.error(f"macro '{name}' expects at least {expected} argument(s)", tok.line, tok.column)
                        replacement = self._substitute(macro, args, tok.line, disabled)
                        expanded, next_i = self._expand_replacement_with_lookahead(
                            replacement, tokens, next_i, disabled, name)
                        result.extend(expanded)
                        i = next_i
                        continue
            result.append(tok)
            i += 1
        return result

    @staticmethod
    def render_tokens(tokens: list[Token]) -> str:
        out: list[str] = []
        previous_line = 1
        for tok in tokens:
            if tok.kind == "EOF":
                break
            while previous_line < tok.line:
                out.append("\n")
                previous_line += 1
            if out and not out[-1].endswith("\n") and tok.kind in {"IDENT", "NUMBER", "STRING", "CHAR"}:
                out.append(" ")
            out.append(tok.value)
            previous_line = tok.line
        return "".join(out) + "\n"

    # ---- Conditional expression evaluator -------------------------------
    def _eval_include_builtin(self, toks: list[Token], index: int, line: int):
        name = toks[index].value
        index += 1
        if index >= len(toks) or toks[index].value != "(":
            self.error(f"{name} expects a parenthesized filename", line)
        index += 1
        arguments: list[Token] = []
        depth = 0
        while index < len(toks):
            tok = toks[index]
            if tok.value == "(":
                depth += 1
            elif tok.value == ")":
                if depth == 0:
                    index += 1
                    break
                depth -= 1
            arguments.append(tok)
            index += 1
        expanded = self.expand_tokens(arguments)
        if len(expanded) != 1 or expanded[0].kind != "STRING":
            self.error(f"{name} expects a string literal or macro expanding to one", line)
        import ast
        text = expanded[0].value
        quote = text.find('"')
        if quote >= 0:
            text = text[quote:]
        try:
            filename = ast.literal_eval(text)
        except (ValueError, SyntaxError):
            self.error(f"invalid filename in {name}", line)
        if name == "__has_include":
            path = self._resolve_include('"' + filename + '"', line)[0]
        else:
            path = self._resolve_include_next(filename)
        return int(path is not None), index

    def eval_condition(self, text: str, line: int):
        toks = Lexer(text, self.filename).tokenize()[:-1]
        # Protect defined operands before macro expansion, then perform the
        # normal macro expansion pass so function-like macros work in #if too.
        protected: list[Token] = []
        i = 0
        while i < len(toks):
            if toks[i].value in {"__has_include", "__has_include_next"} and \
                    i + 1 < len(toks) and toks[i + 1].value == "(":
                value, i = self._eval_include_builtin(toks, i, line)
                protected.append(Token("NUMBER", str(value), toks[i - 1].line,
                                       toks[i - 1].column, toks[i - 1].pos, toks[i - 1].end))
                continue
            if toks[i].value == "defined":
                i += 1
                parenthesized = i < len(toks) and toks[i].value == "("
                if parenthesized:
                    i += 1
                if i >= len(toks) or toks[i].kind != "IDENT":
                    self.error("defined expects an identifier", line)
                value = int(toks[i].value in self.macros)
                protected.append(Token("NUMBER", str(value), toks[i].line, toks[i].column,
                                       toks[i].pos, toks[i].end))
                i += 1
                if parenthesized and i < len(toks) and toks[i].value == ")":
                    i += 1
                continue
            protected.append(toks[i])
            i += 1
        expanded = self.expand_tokens(protected)
        parser = _PPExpression(self, expanded[:-1] if expanded and expanded[-1].kind == "EOF" else expanded, line)
        value = parser.parse()
        return bool(value)


class _PPInt(int):
    """Integer value with the C signedness/width needed by #if unary ops."""
    def __new__(cls, value: int, unsigned: bool = False, bits: int = 32):
        result = int.__new__(cls, value)
        result.unsigned = unsigned
        result.bits = bits
        return result


class _PPExpression:
    PRECEDENCE = {
        "||": 1, "&&": 2, "|": 3, "^": 4, "&": 5,
        "==": 6, "!=": 6, "<": 7, "<=": 7, ">": 7, ">=": 7,
        "<<": 8, ">>": 8, "+": 9, "-": 9, "*": 10, "/": 10, "%": 10,
    }

    def __init__(self, pp: Preprocessor, tokens: list[Token], line: int):
        self.pp = pp
        self.tokens = tokens
        self.i = 0
        self.line = line
        self.suppress = 0

    def peek(self, value: str | None = None) -> bool:
        if self.i >= len(self.tokens):
            return False
        return value is None or self.tokens[self.i].value == value

    def take(self, value: str | None = None) -> Token:
        if not self.peek(value):
            got = self.tokens[self.i].value if self.i < len(self.tokens) else "end of expression"
            self.pp.error(f"expected {value or 'expression'}, got {got}", self.line)
        tok = self.tokens[self.i]
        self.i += 1
        return tok

    @staticmethod
    def number_value(text: str) -> int:
        original = text
        unsigned = bool(re.search(r"[uU]", original))
        bits = 64 if re.search(r"[lL]", original) else 32
        text = text.replace("'", "")
        if text.lower().startswith("0x"):
            text = re.sub(r"[uUlL]+$", "", text)
        else:
            text = re.sub(r"[uUlLfF]+$", "", text)
        try:
            if re.match(r"^0[xX][0-9a-fA-F]+$", text):
                value = int(text, 16)
            elif re.match(r"^0[bB][01]+$", text):
                value = int(text, 2)
            elif len(text) > 1 and text.startswith("0") and re.match(r"^0[0-7]+$", text):
                value = int(text, 8)
            else:
                value = int(text, 10)
            if unsigned:
                value &= (1 << bits) - 1
            return _PPInt(value, unsigned, bits)
        except ValueError:
            raise ValueError(text)

    @staticmethod
    def divide(left: int, right: int) -> int:
        quotient = abs(left) // abs(right)
        return -quotient if (left < 0) != (right < 0) else quotient

    def primary(self) -> int:
        if self.peek("("):
            self.take("(")
            value = self.expression()
            self.take(")")
            return value
        if self.peek("defined"):
            self.take()
            parenthesized = self.peek("(")
            if parenthesized:
                self.take("(")
            tok = self.take()
            if tok.kind != "IDENT":
                self.pp.error("defined expects an identifier", self.line)
            if parenthesized:
                self.take(")")
            return int(tok.value in self.pp.macros)
        tok = self.take()
        if tok.kind == "NUMBER":
            try:
                return self.number_value(tok.value)
            except ValueError:
                self.pp.error(f"invalid integer constant '{tok.value}' in #if", self.line, tok.column)
        if tok.kind == "CHAR":
            try:
                import ast
                literal = tok.value
                for prefix in ("u8", "u", "U", "L"):
                    if literal.startswith(prefix) and len(literal) > len(prefix) and literal[len(prefix)] in "'\"":
                        literal = literal[len(prefix):]
                        break
                value = ast.literal_eval(literal)
                if isinstance(value, bytes):
                    value = value[0] if value else 0
                elif isinstance(value, str):
                    value = ord(value[0]) if value else 0
                return int(value)
            except Exception:
                self.pp.error("invalid character constant in #if", self.line, tok.column)
        if tok.kind == "IDENT":
            if tok.value in {"true", "false"}:
                return int(tok.value == "true")
            macro = self.pp.macros.get(tok.value)
            if macro is not None and macro.params is None:
                nested = _PPExpression(self.pp, macro.replacement, self.line)
                return nested.parse()
            return 0  # C preprocessor undefined identifiers have value zero.
        self.pp.error(f"unexpected token '{tok.value}' in #if", self.line, tok.column)
        return 0

    def unary(self) -> int:
        if self.peek("!") or self.peek("~") or self.peek("-") or self.peek("+"):
            op = self.take().value
            value = self.unary()
            if op == "~" and isinstance(value, _PPInt) and value.unsigned:
                return _PPInt((~int(value)) & ((1 << value.bits) - 1), True, value.bits)
            if op == "-" and isinstance(value, _PPInt) and value.unsigned:
                return _PPInt((-int(value)) & ((1 << value.bits) - 1), True, value.bits)
            return {"!": int(not value), "~": ~value, "-": -value, "+": value}[op]
        return self.primary()

    def expression(self, min_precedence: int = 1) -> int:
        left = self.unary()
        while self.i < len(self.tokens):
            op = self.tokens[self.i].value
            precedence = self.PRECEDENCE.get(op)
            if precedence is None or precedence < min_precedence:
                break
            self.take()
            short_circuit = (op == "&&" and not left) or (op == "||" and bool(left))
            if short_circuit:
                self.suppress += 1
            try:
                right = self.expression(precedence + 1)
            finally:
                if short_circuit:
                    self.suppress -= 1
            if op == "+": left = left + right
            elif op == "-": left = left - right
            elif op == "*": left = left * right
            elif op == "/":
                if right == 0:
                    if self.suppress:
                        left = 0
                    else:
                        self.pp.error("division by zero in #if", self.line)
                else:
                    left = self.divide(left, right)
            elif op == "%":
                if right == 0:
                    if self.suppress:
                        left = 0
                    else:
                        self.pp.error("division by zero in #if", self.line)
                else:
                    left = left - self.divide(left, right) * right
            elif op == "<<": left = left << right
            elif op == ">>": left = left >> right
            elif op == "<": left = int(left < right)
            elif op == "<=": left = int(left <= right)
            elif op == ">": left = int(left > right)
            elif op == ">=": left = int(left >= right)
            elif op == "==": left = int(left == right)
            elif op == "!=": left = int(left != right)
            elif op == "&": left = left & right
            elif op == "^": left = left ^ right
            elif op == "|": left = left | right
            elif op == "&&": left = int(bool(left) and bool(right))
            elif op == "||": left = int(bool(left) or bool(right))
        # Conditional operator has lower precedence than all binary operators.
        if min_precedence == 1 and self.peek("?"):
            self.take("?")
            if left:
                yes = self.expression()
                self.suppress += 1
                try:
                    self.take(":")
                    no = self.expression()
                finally:
                    self.suppress -= 1
            else:
                self.suppress += 1
                try:
                    yes = self.expression()
                    self.take(":")
                finally:
                    self.suppress -= 1
                no = self.expression()
            left = yes if left else no
        return left

    def parse(self) -> int:
        value = self.expression()
        if self.i != len(self.tokens):
            self.pp.error(f"unexpected token '{self.tokens[self.i].value}' in #if", self.line)
        return value


def preprocess(source: str, filename: str = "<input>", **kwargs) -> Preprocessed:
    return Preprocessor(source, filename, **kwargs).preprocess()
