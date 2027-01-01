"""Semantic analysis: scopes, types, declarations, and expression checking."""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from .ast import (Declaration, Expr, Field, FunctionDef, Init, Param, Program,
                  Stmt, Type)
from .errors import CompileError, SourceLocation
from .initializer import InitializerFlattener
from .darwin_constants import POSIX_CONSTANTS, STDINT_CONSTANTS
from .parser import decl_name


INTEGER_KINDS = {"bool", "char", "short", "int", "long", "long_long", "enum"}
ARITHMETIC_KINDS = INTEGER_KINDS | {"float", "double", "long_double",
                                      "float_complex", "double_complex", "long_double_complex",
                                      "float_imaginary", "double_imaginary", "long_double_imaginary"}

ATOMIC_VALUE_BUILTINS = {
    "__atomic_load_n", "__atomic_exchange_n", "__atomic_fetch_add", "__atomic_fetch_sub",
    "__atomic_fetch_or", "__atomic_fetch_xor", "__atomic_fetch_and", "__atomic_fetch_nand",
    "__atomic_add_fetch", "__atomic_sub_fetch", "__atomic_or_fetch", "__atomic_xor_fetch",
    "__atomic_and_fetch", "__atomic_nand_fetch",
    "__sync_lock_test_and_set", "__sync_fetch_and_add", "__sync_fetch_and_sub",
    "__sync_fetch_and_or", "__sync_fetch_and_xor", "__sync_fetch_and_and",
    "__sync_fetch_and_nand",
}
ATOMIC_VOID_BUILTINS = {"__atomic_store_n", "__atomic_thread_fence", "__atomic_signal_fence",
                        "__sync_lock_release", "__sync_synchronize"}
ATOMIC_INT_BUILTINS = {"__atomic_compare_exchange_n", "__atomic_is_lock_free"}


def pointer_to(element: Type, qualifiers=()) -> Type:
    return Type("pointer", element=element, qualifiers=tuple(qualifiers))


def function_type(return_type: Type, params: list[Type] | None = None,
                  variadic: bool = False, unspecified: bool = False) -> Type:
    return Type("function", return_type=return_type,
                params=params if params is not None else ([] if not unspecified else None),
                variadic=variadic, unspecified=unspecified)


@dataclass
class Symbol:
    name: str
    type: Type
    kind: str = "variable"  # variable, function, typedef, enum_constant
    value: int | None = None
    storage: tuple[str, ...] = ()


class Checker:
    def __init__(self, program: Program, filename: str = "<input>"):
        self.program = program
        self.filename = filename
        self.scopes: list[dict[str, Symbol]] = [{}]
        self.typedefs: list[dict[str, Type]] = [{}]
        self.tags: list[dict[str, Type]] = [{}]
        self.function_stack: list[Type] = []
        self._resolving_types: set = set()
        self._resolved_types: dict[tuple, tuple[Type, Type | None]] = {}
        self._definition_tags: set[tuple] = set()
        self._registered_enums: set[tuple] = set()
        self._normalized_initializers: set[int] = set()
        self._array_length_walk: set[tuple] = set()
        self.loop_depth = 0
        self.switch_depth = 0
        self._install_builtins()

    def error(self, message: str, node=None):
        line = getattr(node, "line", 1)
        column = getattr(node, "column", 1)
        raise CompileError(message, SourceLocation(self.filename, line, column))

    def _install_builtins(self) -> None:
        # Standard typedefs which are commonly used without parsing their header.
        integer_types = {
            "size_t": Type("long", signed=False), "ssize_t": Type("long", signed=True),
            "ptrdiff_t": Type("long", signed=True), "intptr_t": Type("long", signed=True),
            "uintptr_t": Type("long", signed=False), "intmax_t": Type("long_long", signed=True),
            "uintmax_t": Type("long_long", signed=False),
        }
        for bits in (8, 16, 32, 64):
            kind = {8: "char", 16: "short", 32: "int", 64: "long"}[bits]
            integer_types[f"int{bits}_t"] = Type(kind, signed=True)
            integer_types[f"uint{bits}_t"] = Type(kind, signed=False)
        for name, typ in integer_types.items():
            self.typedefs[0][name] = typ
        self.typedefs[0]["char16_t"] = Type("short", signed=False)
        self.typedefs[0]["char32_t"] = Type("int", signed=False)
        self.typedefs[0]["bool"] = Type("bool")
        for name in ("wchar_t", "wint_t", "sigset_t"):
            self.typedefs[0][name] = Type("int", signed=True)
        for name in ("mbstate_t", "fpos_t", "div_t", "ldiv_t", "lldiv_t", "siginfo_t",
                     "ucontext_t", "regmatch_t", "regex_t", "DIR", "glob_t", "wordexp_t",
                     "pthread_attr_t", "sem_t", "aio_addr", "aio_cb",
                     "stat", "timespec", "timeval", "timezone", "jmp_buf", "sigjmp_buf"):
            self.typedefs[0][name] = Type("struct", name=name)
        for name in ("FILE", "tm"):
            self.typedefs[0][name] = Type("struct", name=name)
        self.typedefs[0]["fd_set"] = Type("struct", name="fd_set")
        tm_fields = [Field(name, Type("int", signed=True)) for name in (
            "tm_sec", "tm_min", "tm_hour", "tm_mday", "tm_mon", "tm_year",
            "tm_wday", "tm_yday", "tm_isdst")]
        tm_fields.extend([
            Field("tm_gmtoff", Type("long", signed=True)),
            Field("tm_zone", pointer_to(Type("char"))),
        ])
        self.typedefs[0]["tm"] = Type("struct", name="tm", fields=tm_fields, definition=True)
        self.typedefs[0]["timeval"] = Type("struct", name="timeval", fields=[
            Field("tv_sec", Type("long", signed=True)),
            Field("tv_usec", Type("int", signed=True)),
        ], definition=True)
        install_timeval = self.typedefs[0]["timeval"]
        self.tags[0]["timeval"] = install_timeval
        itimerval_type = Type("struct", name="itimerval", fields=[
            Field("it_interval", install_timeval),
            Field("it_value", install_timeval),
        ], definition=True)
        self.typedefs[0]["itimerval"] = itimerval_type
        self.tags[0]["itimerval"] = itimerval_type
        sigset_type = Type("int", signed=False)
        self.typedefs[0]["sigset_t"] = sigset_type
        sigaction_handler_type = function_type(Type("void"), [Type("int", signed=True)], False)
        sigaction_sigaction_type = function_type(Type("void"), [
            Type("int", signed=True), pointer_to(self.typedefs[0]["siginfo_t"]),
            pointer_to(Type("void")),
        ], False)
        sigaction_union = Type("union", name="__sigaction_u", fields=[
            Field("__sa_handler", pointer_to(sigaction_handler_type)),
            Field("__sa_sigaction", pointer_to(sigaction_sigaction_type)),
        ], definition=True)
        sigaction_type = Type("struct", name="sigaction", fields=[
            Field("__sigaction_u", sigaction_union),
            Field("sa_mask", sigset_type),
            Field("sa_flags", Type("int", signed=True)),
        ], definition=True)
        self.tags[0]["sigaction"] = sigaction_type

        for name in ("va_list", "__builtin_va_list"):
            self.typedefs[0][name] = pointer_to(Type("void"))
        self.typedefs[0]["jmp_buf"] = Type("array", element=Type("int", signed=True),
                                           length=Expr("constant", "48"))
        self.typedefs[0]["sigjmp_buf"] = Type("array", element=Type("int", signed=True),
                                              length=Expr("constant", "49"))
        for name in ("time_t", "clock_t", "off_t", "ino_t"):
            self.typedefs[0][name] = Type("long", signed=True)
        self.typedefs[0].update({
            "pid_t": Type("int", signed=True),
            "key_t": Type("int", signed=True),
            "clockid_t": Type("int", signed=True),
            "locale_t": pointer_to(Type("struct", name="_xlocale")),
            "nl_item": Type("int", signed=True),
            "wint_t": Type("int", signed=True),
            "wctype_t": Type("long", signed=False),
            "wctrans_t": Type("long", signed=False),
            "mode_t": Type("short", signed=False),
            "dev_t": Type("int", signed=True),
            "nlink_t": Type("short", signed=False),
            "uid_t": Type("int", signed=False),
            "gid_t": Type("int", signed=False),
            "socklen_t": Type("int", signed=False),
            "sa_family_t": Type("char", signed=False),
            "sig_atomic_t": Type("int", signed=True),
            "in_addr_t": Type("int", signed=False),
            "in_port_t": Type("short", signed=False),
            "rlim_t": Type("long", signed=False),
            "u_char": Type("char", signed=False),
            "u_short": Type("short", signed=False),
            "u_int": Type("int", signed=False),
            "u_long": Type("long", signed=False),
            "caddr_t": pointer_to(Type("char")),
        })
        for name in ("int_least8_t", "int_fast8_t"):
            self.typedefs[0][name] = Type("char", signed=True)
        for name in ("uint_least8_t", "uint_fast8_t"):
            self.typedefs[0][name] = Type("char", signed=False)
        for name in ("int_least16_t", "int_fast16_t", "int_least32_t", "int_fast32_t", "int_least64_t", "int_fast64_t"):
            self.typedefs[0][name] = Type("long", signed=True)
        for name in ("uint_least16_t", "uint_fast16_t", "uint_least32_t", "uint_fast32_t", "uint_least64_t", "uint_fast64_t"):
            self.typedefs[0][name] = Type("long", signed=False)

        def install_struct(name: str, fields: list[Field], kind: str = "struct") -> Type:
            typ = Type(kind, name=name, fields=fields, definition=True)
            self.typedefs[0][name] = typ
            self.tags[0][name] = typ
            return typ

        def opaque_array(size: int) -> Type:
            return Type("array", element=Type("char"), length=Expr("constant", str(size)))

        install_struct("option", [
            Field("name", pointer_to(Type("char"))),
            Field("has_arg", Type("int", signed=True)),
            Field("flag", pointer_to(Type("int", signed=True))),
            Field("val", Type("int", signed=True)),
        ])
        install_struct("lconv", [
            Field("decimal_point", pointer_to(Type("char"))),
            Field("thousands_sep", pointer_to(Type("char"))),
            Field("grouping", pointer_to(Type("char"))),
            Field("int_curr_symbol", pointer_to(Type("char"))),
            Field("currency_symbol", pointer_to(Type("char"))),
            Field("mon_decimal_point", pointer_to(Type("char"))),
            Field("mon_thousands_sep", pointer_to(Type("char"))),
            Field("mon_grouping", pointer_to(Type("char"))),
            Field("positive_sign", pointer_to(Type("char"))),
            Field("negative_sign", pointer_to(Type("char"))),
            Field("int_frac_digits", Type("char", signed=True)),
            Field("frac_digits", Type("char", signed=True)),
            Field("p_cs_precedes", Type("char", signed=True)),
            Field("p_sep_by_space", Type("char", signed=True)),
            Field("n_cs_precedes", Type("char", signed=True)),
            Field("n_sep_by_space", Type("char", signed=True)),
            Field("p_sign_posn", Type("char", signed=True)),
            Field("n_sign_posn", Type("char", signed=True)),
            Field("int_p_cs_precedes", Type("char", signed=True)),
            Field("int_n_cs_precedes", Type("char", signed=True)),
            Field("int_p_sep_by_space", Type("char", signed=True)),
            Field("int_n_sep_by_space", Type("char", signed=True)),
            Field("int_p_sign_posn", Type("char", signed=True)),
            Field("int_n_sign_posn", Type("char", signed=True)),
        ])
        install_struct("termios", [
            Field("c_iflag", Type("long", signed=False)),
            Field("c_oflag", Type("long", signed=False)),
            Field("c_cflag", Type("long", signed=False)),
            Field("c_lflag", Type("long", signed=False)),
            Field("c_cc", Type("array", element=Type("char", signed=False),
                               length=Expr("constant", "20"))),
            Field("c_ispeed", Type("long", signed=False)),
            Field("c_ospeed", Type("long", signed=False)),
        ])
        install_struct("siginfo_t", [
            Field("si_signo", Type("int", signed=True)),
            Field("si_errno", Type("int", signed=True)),
            Field("si_code", Type("int", signed=True)),
            Field("si_pid", self.typedefs[0]["pid_t"]),
            Field("si_uid", self.typedefs[0]["uid_t"]),
            Field("si_status", Type("int", signed=True)),
            Field("si_addr", pointer_to(Type("void"))),
            Field("si_value", Type("long", signed=False)),
            Field("si_band", Type("long", signed=True)),
            Field("__pad", Type("array", element=Type("long", signed=False),
                                length=Expr("constant", "7"))),
        ])
        pthread_attr_type = install_struct("_opaque_pthread_attr_t", [
            Field("__sig", Type("long", signed=True)),
            Field("__opaque", opaque_array(56)),
        ])
        pthread_mutexattr_type = install_struct("_opaque_pthread_mutexattr_t", [
            Field("__sig", Type("long", signed=True)),
            Field("__opaque", opaque_array(8)),
        ])
        pthread_mutex_type = install_struct("_opaque_pthread_mutex_t", [
            Field("__sig", Type("long", signed=True)),
            Field("__opaque", opaque_array(56)),
        ])
        pthread_cond_type = install_struct("_opaque_pthread_cond_t", [
            Field("__sig", Type("long", signed=True)),
            Field("__opaque", opaque_array(40)),
        ])
        pthread_condattr_type = install_struct("_opaque_pthread_condattr_t", [
            Field("__sig", Type("long", signed=True)),
            Field("__opaque", opaque_array(8)),
        ])
        pthread_once_type = install_struct("_opaque_pthread_once_t", [
            Field("__sig", Type("long", signed=True)),
            Field("__opaque", opaque_array(8)),
        ])
        pthread_rwlock_type = install_struct("_opaque_pthread_rwlock_t", [
            Field("__sig", Type("long", signed=True)),
            Field("__opaque", opaque_array(192)),
        ])
        pthread_rwlockattr_type = install_struct("_opaque_pthread_rwlockattr_t", [
            Field("__sig", Type("long", signed=True)),
            Field("__opaque", opaque_array(16)),
        ])
        pthread_thread_type = install_struct("_opaque_pthread_t", [
            Field("__sig", Type("long", signed=True)),
            Field("__cleanup_stack", pointer_to(Type("void"))),
            Field("__opaque", opaque_array(8176)),
        ])
        self.typedefs[0]["pthread_attr_t"] = pthread_attr_type
        self.typedefs[0]["pthread_mutexattr_t"] = pthread_mutexattr_type
        self.typedefs[0]["pthread_mutex_t"] = pthread_mutex_type
        self.typedefs[0]["pthread_cond_t"] = pthread_cond_type
        self.typedefs[0]["pthread_condattr_t"] = pthread_condattr_type
        self.typedefs[0]["pthread_once_t"] = pthread_once_type
        self.typedefs[0]["pthread_rwlock_t"] = pthread_rwlock_type
        self.typedefs[0]["pthread_rwlockattr_t"] = pthread_rwlockattr_type
        self.typedefs[0]["pthread_t"] = pointer_to(pthread_thread_type)
        self.typedefs[0]["pthread_key_t"] = Type("long", signed=False)

        self.tags[0]["timeval"] = self.typedefs[0]["timeval"]
        self.tags[0]["tm"] = self.typedefs[0]["tm"]
        timespec_type = install_struct("timespec", [
            Field("tv_sec", Type("long", signed=True)),
            Field("tv_nsec", Type("long", signed=True)),
        ])
        install_struct("utimbuf", [
            Field("actime", self.typedefs[0]["time_t"]),
            Field("modtime", self.typedefs[0]["time_t"]),
        ])
        install_struct("stat", [
            Field("st_dev", self.typedefs[0]["dev_t"]),
            Field("st_mode", self.typedefs[0]["mode_t"]),
            Field("st_nlink", self.typedefs[0]["nlink_t"]),
            Field("st_ino", Type("long", signed=False)),
            Field("st_uid", self.typedefs[0]["uid_t"]),
            Field("st_gid", self.typedefs[0]["gid_t"]),
            Field("st_rdev", self.typedefs[0]["dev_t"]),
            Field("st_atimespec", timespec_type),
            Field("st_mtimespec", timespec_type),
            Field("st_ctimespec", timespec_type),
            Field("st_birthtimespec", timespec_type),
            Field("st_size", self.typedefs[0]["off_t"]),
            Field("st_blocks", Type("long", signed=True)),
            Field("st_blksize", Type("int", signed=True)),
            Field("st_flags", Type("int", signed=False)),
            Field("st_gen", Type("int", signed=False)),
            Field("st_lspare", Type("int", signed=True)),
            Field("st_qspare", Type("array", element=Type("long", signed=True),
                                      length=Expr("constant", "2"))),
        ])
        install_struct("kevent", [
            Field("ident", Type("long", signed=False)),
            Field("filter", Type("short", signed=True)),
            Field("flags", Type("short", signed=False)),
            Field("fflags", Type("int", signed=False)),
            Field("data", Type("long", signed=True)),
            Field("udata", pointer_to(Type("void"))),
        ])
        install_struct("rlimit", [
            Field("rlim_cur", self.typedefs[0]["rlim_t"]),
            Field("rlim_max", self.typedefs[0]["rlim_t"]),
        ])
        install_struct("dirent", [
            Field("d_ino", Type("long", signed=False)),
            Field("d_seekoff", Type("long", signed=False)),
            Field("d_reclen", Type("short", signed=False)),
            Field("d_namlen", Type("short", signed=False)),
            Field("d_type", Type("char", signed=False)),
            Field("d_name", Type("array", element=Type("char"),
                                 length=Expr("constant", "1024"))),
        ])
        install_struct("glob_t", [
            Field("gl_pathc", Type("long", signed=False)),
            Field("gl_matchc", Type("int", signed=True)),
            Field("gl_offs", Type("long", signed=False)),
            Field("gl_flags", Type("int", signed=True)),
            Field("gl_pathv", pointer_to(pointer_to(Type("char")))),
            Field("gl_errfunc", pointer_to(Type("void"))),
            Field("gl_closedir", pointer_to(Type("void"))),
            Field("gl_readdir", pointer_to(Type("void"))),
            Field("gl_opendir", pointer_to(Type("void"))),
            Field("gl_lstat", pointer_to(Type("void"))),
            Field("gl_stat", pointer_to(Type("void"))),
        ])
        install_struct("flock", [
            Field("l_start", self.typedefs[0]["off_t"]),
            Field("l_len", self.typedefs[0]["off_t"]),
            Field("l_pid", self.typedefs[0]["pid_t"]),
            Field("l_type", Type("short", signed=True)),
            Field("l_whence", Type("short", signed=True)),
        ])
        fsid_type = install_struct("fsid", [
            Field("val", Type("array", element=Type("int", signed=True),
                              length=Expr("constant", "2"))),
        ])
        statfs_type = install_struct("statfs", [
            Field("f_bsize", Type("int", signed=False)),
            Field("f_iosize", Type("int", signed=True)),
            Field("f_blocks", Type("long", signed=False)),
            Field("f_bfree", Type("long", signed=False)),
            Field("f_bavail", Type("long", signed=False)),
            Field("f_files", Type("long", signed=False)),
            Field("f_ffree", Type("long", signed=False)),
            Field("f_fsid", fsid_type),
            Field("f_owner", self.typedefs[0]["uid_t"]),
            Field("f_type", Type("int", signed=False)),
            Field("f_flags", Type("int", signed=False)),
            Field("f_fssubtype", Type("int", signed=False)),
            Field("f_fstypename", Type("array", element=Type("char"),
                                        length=Expr("constant", "16"))),
            Field("f_mntonname", Type("array", element=Type("char"),
                                       length=Expr("constant", "1024"))),
            Field("f_mntfromname", Type("array", element=Type("char"),
                                         length=Expr("constant", "1024"))),
            Field("f_flags_ext", Type("int", signed=False)),
            Field("f_reserved", Type("array", element=Type("int", signed=False),
                                      length=Expr("constant", "7"))),
        ])
        self.tags[0]["statfs64"] = statfs_type
        self.typedefs[0]["statfs64"] = statfs_type
        sockaddr_type = install_struct("sockaddr", [
            Field("sa_len", Type("char", signed=False)),
            Field("sa_family", self.typedefs[0]["sa_family_t"]),
            Field("sa_data", Type("array", element=Type("char"),
                                   length=Expr("constant", "14"))),
        ])
        in_addr_type = install_struct("in_addr", [
            Field("s_addr", Type("int", signed=False)),
        ])
        self.typedefs[0]["in_addr_t"] = Type("int", signed=False)
        self.typedefs[0]["in_port_t"] = Type("short", signed=False)
        install_struct("sockaddr_in", [
            Field("sin_len", Type("char", signed=False)),
            Field("sin_family", self.typedefs[0]["sa_family_t"]),
            Field("sin_port", self.typedefs[0]["in_port_t"]),
            Field("sin_addr", in_addr_type),
            Field("sin_zero", Type("array", element=Type("char"),
                                    length=Expr("constant", "8"))),
        ])
        install_struct("hostent", [
            Field("h_name", pointer_to(Type("char"))),
            Field("h_aliases", pointer_to(pointer_to(Type("char")))),
            Field("h_addrtype", Type("int", signed=True)),
            Field("h_length", Type("int", signed=True)),
            Field("h_addr_list", pointer_to(pointer_to(Type("char")))),
        ])
        install_struct("passwd", [
            Field("pw_name", pointer_to(Type("char"))),
            Field("pw_passwd", pointer_to(Type("char"))),
            Field("pw_uid", self.typedefs[0]["uid_t"]),
            Field("pw_gid", self.typedefs[0]["gid_t"]),
            Field("pw_change", self.typedefs[0]["time_t"]),
            Field("pw_class", pointer_to(Type("char"))),
            Field("pw_gecos", pointer_to(Type("char"))),
            Field("pw_dir", pointer_to(Type("char"))),
            Field("pw_shell", pointer_to(Type("char"))),
            Field("pw_expire", self.typedefs[0]["time_t"]),
        ])
        install_struct("group", [
            Field("gr_name", pointer_to(Type("char"))),
            Field("gr_passwd", pointer_to(Type("char"))),
            Field("gr_gid", self.typedefs[0]["gid_t"]),
            Field("gr_mem", pointer_to(pointer_to(Type("char")))),
        ])
        install_struct("linger", [
            Field("l_onoff", Type("int", signed=True)),
            Field("l_linger", Type("int", signed=True)),
        ])
        install_struct("sockaddr_storage", [
            Field("ss_len", Type("char", signed=False)),
            Field("ss_family", self.typedefs[0]["sa_family_t"]),
            Field("__ss_pad1", Type("array", element=Type("char"),
                                    length=Expr("constant", "6"))),
            Field("__ss_align", Type("long", signed=True)),
            Field("__ss_pad2", Type("array", element=Type("char"),
                                    length=Expr("constant", "112"))),
        ])
        install_struct("sockaddr_un", [
            Field("sun_len", Type("char", signed=False)),
            Field("sun_family", self.typedefs[0]["sa_family_t"]),
            Field("sun_path", Type("array", element=Type("char"),
                                   length=Expr("constant", "104"))),
        ])
        in6_addr_type = install_struct("in6_addr", [
            Field("s6_addr", Type("array", element=Type("char", signed=False),
                                  length=Expr("constant", "16"))),
        ])
        self.scopes[0]["in6addr_any"] = Symbol("in6addr_any", in6_addr_type, "variable")
        self.scopes[0]["in6addr_loopback"] = Symbol("in6addr_loopback", in6_addr_type, "variable")
        install_struct("sockaddr_in6", [
            Field("sin6_len", Type("char", signed=False)),
            Field("sin6_family", self.typedefs[0]["sa_family_t"]),
            Field("sin6_port", self.typedefs[0]["in_port_t"]),
            Field("sin6_flowinfo", Type("int", signed=False)),
            Field("sin6_addr", in6_addr_type),
            Field("sin6_scope_id", Type("int", signed=False)),
        ])
        install_struct("ifaddrs", [
            Field("ifa_next", pointer_to(Type("struct", name="ifaddrs"))),
            Field("ifa_name", pointer_to(Type("char"))),
            Field("ifa_flags", Type("int", signed=False)),
            Field("ifa_addr", pointer_to(self.tags[0]["sockaddr"])),
            Field("ifa_netmask", pointer_to(self.tags[0]["sockaddr"])),
            Field("ifa_dstaddr", pointer_to(self.tags[0]["sockaddr"])),
            Field("ifa_data", pointer_to(Type("void"))),
        ])
        install_struct("ifmaddrs", [
            Field("ifma_next", pointer_to(Type("struct", name="ifmaddrs"))),
            Field("ifma_name", pointer_to(self.tags[0]["sockaddr"])),
            Field("ifma_addr", pointer_to(self.tags[0]["sockaddr"])),
            Field("ifma_lladdr", pointer_to(self.tags[0]["sockaddr"])),
        ])
        install_struct("ipc_perm", [
            Field("uid", self.typedefs[0]["uid_t"]),
            Field("gid", self.typedefs[0]["gid_t"]),
            Field("cuid", self.typedefs[0]["uid_t"]),
            Field("cgid", self.typedefs[0]["gid_t"]),
            Field("mode", self.typedefs[0]["mode_t"]),
            Field("_seq", Type("short", signed=False)),
            Field("_key", self.typedefs[0]["key_t"]),
        ])
        install_struct("semid_ds", [
            Field("sem_perm", self.tags[0]["ipc_perm"]),
            Field("sem_base", Type("int", signed=True)),
            Field("sem_nsems", Type("short", signed=False)),
            Field("sem_otime", self.typedefs[0]["time_t"]),
            Field("sem_pad1", Type("int", signed=True)),
            Field("sem_ctime", self.typedefs[0]["time_t"]),
            Field("sem_pad2", Type("int", signed=True)),
            Field("sem_pad3", Type("array", element=Type("int", signed=True), length=Expr("constant", "4"))),
        ])
        install_struct("sembuf", [
            Field("sem_num", Type("short", signed=False)),
            Field("sem_op", Type("short", signed=True)),
            Field("sem_flg", Type("short", signed=True)),
        ])
        install_struct("semun", [
            Field("val", Type("int", signed=True)),
            Field("buf", pointer_to(self.tags[0]["semid_ds"])),
            Field("array", pointer_to(Type("short", signed=False))),
        ], kind="union")
        install_struct("shmid_ds", [
            Field("shm_perm", self.tags[0]["ipc_perm"]),
            Field("shm_segsz", self.typedefs[0]["size_t"]),
            Field("shm_lpid", self.typedefs[0]["pid_t"]),
            Field("shm_cpid", self.typedefs[0]["pid_t"]),
            Field("shm_nattch", Type("short", signed=False)),
            Field("shm_atime", self.typedefs[0]["time_t"]),
            Field("shm_dtime", self.typedefs[0]["time_t"]),
            Field("shm_ctime", self.typedefs[0]["time_t"]),
            Field("shm_internal", pointer_to(Type("void"))),
        ])
        install_struct("rusage", [
            Field("ru_utime", self.typedefs[0]["timeval"]),
            Field("ru_stime", self.typedefs[0]["timeval"]),
            Field("ru_maxrss", Type("long", signed=True)),
            Field("ru_ixrss", Type("long", signed=True)),
            Field("ru_idrss", Type("long", signed=True)),
            Field("ru_isrss", Type("long", signed=True)),
            Field("ru_minflt", Type("long", signed=True)),
            Field("ru_majflt", Type("long", signed=True)),
            Field("ru_nswap", Type("long", signed=True)),
            Field("ru_inblock", Type("long", signed=True)),
            Field("ru_oublock", Type("long", signed=True)),
            Field("ru_msgsnd", Type("long", signed=True)),
            Field("ru_msgrcv", Type("long", signed=True)),
            Field("ru_nsignals", Type("long", signed=True)),
            Field("ru_nvcsw", Type("long", signed=True)),
            Field("ru_nivcsw", Type("long", signed=True)),
        ])
        install_struct("fd_set", [
            Field("fds_bits", Type("array", element=Type("int", signed=True),
                                    length=Expr("constant", "32"))),
        ])
        install_struct("iovec", [
            Field("iov_base", pointer_to(Type("void"))),
            Field("iov_len", Type("long", signed=False)),
        ])
        install_struct("cmsghdr", [
            Field("cmsg_len", self.typedefs[0]["socklen_t"]),
            Field("cmsg_level", Type("int", signed=True)),
            Field("cmsg_type", Type("int", signed=True)),
        ])
        iovec_type = self.tags[0]["iovec"]
        install_struct("msghdr", [
            Field("msg_name", pointer_to(Type("void"))),
            Field("msg_namelen", self.typedefs[0]["socklen_t"]),
            Field("msg_iov", pointer_to(iovec_type)),
            Field("msg_iovlen", Type("int", signed=True)),
            Field("msg_control", pointer_to(Type("void"))),
            Field("msg_controllen", self.typedefs[0]["socklen_t"]),
            Field("msg_flags", Type("int", signed=True)),
        ])
        install_struct("pollfd", [
            Field("fd", Type("int", signed=True)),
            Field("events", Type("short", signed=True)),
            Field("revents", Type("short", signed=True)),
        ])
        addrinfo_type = Type("struct", name="addrinfo", fields=None, definition=True)
        self.typedefs[0]["addrinfo"] = addrinfo_type
        self.tags[0]["addrinfo"] = addrinfo_type
        addrinfo_type.fields = [
            Field("ai_flags", Type("int", signed=True)),
            Field("ai_family", Type("int", signed=True)),
            Field("ai_socktype", Type("int", signed=True)),
            Field("ai_protocol", Type("int", signed=True)),
            Field("ai_addrlen", self.typedefs[0]["socklen_t"]),
            Field("ai_canonname", pointer_to(Type("char"))),
            Field("ai_addr", pointer_to(sockaddr_type)),
            Field("ai_next", pointer_to(addrinfo_type)),
        ]
        void = Type("void")
        char_ptr = pointer_to(Type("char"))
        void_ptr = pointer_to(void)
        int_type = Type("int", signed=True)
        long_type = Type("long", signed=True)
        ulong_type = Type("long", signed=False)
        double_type = Type("double")
        for name in ("HUGE_VAL", "HUGE_VALF", "HUGE_VALL", "INFINITY", "NAN"):
            self.scopes[0][name] = Symbol(name, double_type, "variable")
        # name: (return type, parameter types, variadic)
        signatures: dict[str, tuple[Type, list[Type] | None, bool]] = {
            "printf": (int_type, [char_ptr], True), "fprintf": (int_type, [void_ptr, char_ptr], True),
            "sprintf": (int_type, [char_ptr, char_ptr], True), "snprintf": (int_type, [char_ptr, ulong_type, char_ptr], True),
            "vsprintf": (int_type, [char_ptr, char_ptr, void_ptr], False),
            "vsnprintf": (int_type, [char_ptr, ulong_type, char_ptr, void_ptr], False),
            "vprintf": (int_type, [char_ptr, void_ptr], False),
            "vfprintf": (int_type, [void_ptr, char_ptr, void_ptr], False),
            "puts": (int_type, [char_ptr], False), "putchar": (int_type, [int_type], False),
            "fputs": (int_type, [char_ptr, void_ptr], False), "fputc": (int_type, [int_type, void_ptr], False),
            "fgetc": (int_type, [void_ptr], False),
            "scanf": (int_type, [char_ptr], True), "fscanf": (int_type, [void_ptr, char_ptr], True),
            "sscanf": (int_type, [char_ptr, char_ptr], True), "perror": (void, [char_ptr], False),
            "malloc": (void_ptr, [ulong_type], False), "calloc": (void_ptr, [ulong_type, ulong_type], False),
            "realloc": (void_ptr, [void_ptr, ulong_type], False), "free": (void, [void_ptr], False),
            "abort": (void, [], False), "exit": (void, [int_type], False), "_Exit": (void, [int_type], False),
            "atexit": (int_type, [pointer_to(function_type(void, [], False))], False),
            "_exit": (void, [int_type], False),
            "alarm": (Type("int", signed=False), [Type("int", signed=False)], False),
            "ualarm": (Type("int", signed=False), [Type("int", signed=False), Type("int", signed=False)], False),
            "mkdtemp": (char_ptr, [char_ptr], False),
            "mktemp": (char_ptr, [char_ptr], False),
            "mkstemp": (int_type, [char_ptr], False),
            "atoi": (int_type, [char_ptr], False), "atol": (long_type, [char_ptr], False),
            "atoll": (Type("long_long", signed=True), [char_ptr], False),
            "strtol": (long_type, [char_ptr, pointer_to(pointer_to(Type("char"))), int_type], False),
            "strtoll": (Type("long_long", signed=True), [char_ptr, pointer_to(pointer_to(Type("char"))), int_type], False),
            "strtoull": (Type("long_long", signed=False), [char_ptr, pointer_to(pointer_to(Type("char"))), int_type], False),
            "strtoimax": (Type("long_long", signed=True), [char_ptr, pointer_to(pointer_to(Type("char"))), int_type], False),
            "strtoumax": (Type("long_long", signed=False), [char_ptr, pointer_to(pointer_to(Type("char"))), int_type], False),
            "strtoul": (ulong_type, [char_ptr, pointer_to(pointer_to(Type("char"))), int_type], False),
            "strtod": (double_type, [char_ptr, pointer_to(pointer_to(Type("char")))], False),
            "strtof": (Type("float"), [char_ptr, pointer_to(pointer_to(Type("char")))], False),
            "strtold": (Type("long_double"), [char_ptr, pointer_to(pointer_to(Type("char")))], False),
            "atof": (double_type, [char_ptr], False),
            "frexp": (double_type, [double_type, pointer_to(int_type)], False),
            "modf": (double_type, [double_type, pointer_to(double_type)], False),
            "getenv": (char_ptr, [char_ptr], False),
            "setlocale": (char_ptr, [int_type, char_ptr], False),
            "newlocale": (self.typedefs[0]["locale_t"], [int_type, char_ptr, self.typedefs[0]["locale_t"]], False),
            "freelocale": (void, [self.typedefs[0]["locale_t"]], False),
            "duplocale": (self.typedefs[0]["locale_t"], [self.typedefs[0]["locale_t"]], False),
            "uselocale": (self.typedefs[0]["locale_t"], [self.typedefs[0]["locale_t"]], False),
            "localeconv_l": (pointer_to(self.tags[0]["lconv"]), [self.typedefs[0]["locale_t"]], False),
            "localeconv": (pointer_to(self.tags[0]["lconv"]), [], False),
            "nl_langinfo": (char_ptr, [int_type], False),
            "nl_langinfo_l": (char_ptr, [int_type, self.typedefs[0]["locale_t"]], False),
            "mbstowcs_l": (ulong_type, [pointer_to(self.typedefs[0]["wchar_t"]), char_ptr, ulong_type, self.typedefs[0]["locale_t"]], False),
            "mbstowcs": (ulong_type, [pointer_to(self.typedefs[0]["wchar_t"]), char_ptr, ulong_type], False),
            "mbtowc": (int_type, [pointer_to(self.typedefs[0]["wchar_t"]), char_ptr, ulong_type], False),
            "wcstombs": (ulong_type, [char_ptr, pointer_to(self.typedefs[0]["wchar_t"]), ulong_type], False),
            "wctomb": (int_type, [char_ptr, self.typedefs[0]["wchar_t"]], False),
            "wcstombs_l": (ulong_type, [char_ptr, pointer_to(self.typedefs[0]["wchar_t"]), ulong_type, self.typedefs[0]["locale_t"]], False),
            "setenv": (int_type, [char_ptr, char_ptr, int_type], False),
            "unsetenv": (int_type, [char_ptr], False),
            "putenv": (int_type, [char_ptr], False),
            "clearenv": (int_type, [], False), "system": (int_type, [char_ptr], False),
            "strerror": (char_ptr, [int_type], False),
            "strsignal": (char_ptr, [int_type], False),
            "strerror_r": (int_type, [int_type, char_ptr, ulong_type], False),
            "strsignal_r": (int_type, [int_type, char_ptr, ulong_type], False),
            "strlen": (ulong_type, [char_ptr], False), "strcmp": (int_type, [char_ptr, char_ptr], False),
            "strncmp": (int_type, [char_ptr, char_ptr, ulong_type], False),
            "strcpy": (char_ptr, [char_ptr, char_ptr], False), "strncpy": (char_ptr, [char_ptr, char_ptr, ulong_type], False),
            "strcat": (char_ptr, [char_ptr, char_ptr], False), "strncat": (char_ptr, [char_ptr, char_ptr, ulong_type], False),
            "strchr": (char_ptr, [char_ptr, int_type], False), "strrchr": (char_ptr, [char_ptr, int_type], False),
            "strstr": (char_ptr, [char_ptr, char_ptr], False), "strdup": (char_ptr, [char_ptr], False),
            "memcpy": (void_ptr, [void_ptr, void_ptr, ulong_type], False),
            "memchr": (void_ptr, [void_ptr, int_type, ulong_type], False),
            "memmove": (void_ptr, [void_ptr, void_ptr, ulong_type], False),
            "memset": (void_ptr, [void_ptr, int_type, ulong_type], False),
            "memcmp": (int_type, [void_ptr, void_ptr, ulong_type], False),
            "fopen": (void_ptr, [char_ptr, char_ptr], False),
            "tmpfile": (void_ptr, [], False),
            "popen": (void_ptr, [char_ptr, char_ptr], False),
            "pclose": (int_type, [void_ptr], False), "fclose": (int_type, [void_ptr], False),
            "freopen": (void_ptr, [char_ptr, char_ptr, void_ptr], False),
            "getc": (int_type, [void_ptr], False),
            "putc": (int_type, [int_type, void_ptr], False),
            "fileno": (int_type, [void_ptr], False), "fdopen": (void_ptr, [int_type, char_ptr], False),
            "open": (int_type, [char_ptr, int_type], True), "close": (int_type, [int_type], False),
            "dup": (int_type, [int_type], False), "dup2": (int_type, [int_type, int_type], False),
            "pipe": (int_type, [pointer_to(int_type)], False),
            "read": (long_type, [int_type, void_ptr, ulong_type], False),
            "write": (long_type, [int_type, void_ptr, ulong_type], False),
            "access": (int_type, [char_ptr, int_type], False),
            "getcwd": (char_ptr, [char_ptr, ulong_type], False),
            "pread": (long_type, [int_type, void_ptr, ulong_type, long_type], False),
            "pread64": (long_type, [int_type, void_ptr, ulong_type, long_type], False),
            "pwrite": (long_type, [int_type, void_ptr, ulong_type, long_type], False),
            "pwrite64": (long_type, [int_type, void_ptr, ulong_type, long_type], False),
            "fchmod": (int_type, [int_type, self.typedefs[0]["mode_t"]], False),
            "chmod": (int_type, [char_ptr, self.typedefs[0]["mode_t"]], False),
            "utime": (int_type, [char_ptr, pointer_to(self.tags[0]["utimbuf"])], False),
            "chown": (int_type, [char_ptr, self.typedefs[0]["uid_t"], self.typedefs[0]["gid_t"]], False),
            "lchown": (int_type, [char_ptr, self.typedefs[0]["uid_t"], self.typedefs[0]["gid_t"]], False),
            "posix_fallocate": (int_type, [int_type, long_type, long_type], False),
            "rmdir": (int_type, [char_ptr], False),
            "symlink": (int_type, [char_ptr, char_ptr], False),
            "link": (int_type, [char_ptr, char_ptr], False),
            "truncate": (int_type, [char_ptr, long_type], False),
            "fchown": (int_type, [int_type, self.typedefs[0]["uid_t"], self.typedefs[0]["gid_t"]], False),
            "geteuid": (self.typedefs[0]["uid_t"], [], False),
            "umask": (self.typedefs[0]["mode_t"], [self.typedefs[0]["mode_t"]], False),
            "chdir": (int_type, [char_ptr], False),
            "getpid": (self.typedefs[0]["pid_t"], [], False),
            "setpriority": (int_type, [int_type, int_type, int_type], False),
            "getpriority": (int_type, [int_type, int_type], False),
            "getppid": (self.typedefs[0]["pid_t"], [], False),
            "getuid": (self.typedefs[0]["uid_t"], [], False),
            "getpwnam": (pointer_to(self.tags[0]["passwd"]), [char_ptr], False),
            "getpwuid": (pointer_to(self.tags[0]["passwd"]), [self.typedefs[0]["uid_t"]], False),
            "getpwuid_r": (int_type, [self.typedefs[0]["uid_t"], pointer_to(self.tags[0]["passwd"]), char_ptr, ulong_type, pointer_to(pointer_to(self.tags[0]["passwd"]))], False),
            "getpwnam_r": (int_type, [char_ptr, pointer_to(self.tags[0]["passwd"]), char_ptr, ulong_type, pointer_to(pointer_to(self.tags[0]["passwd"]))], False),
            "getgrnam": (pointer_to(self.tags[0]["group"]), [char_ptr], False),
            "getgrgid": (pointer_to(self.tags[0]["group"]), [self.typedefs[0]["gid_t"]], False),
            "getgrgid_r": (int_type, [self.typedefs[0]["gid_t"], pointer_to(self.tags[0]["group"]), char_ptr, ulong_type, pointer_to(pointer_to(self.tags[0]["group"]))], False),
            "getgrnam_r": (int_type, [char_ptr, pointer_to(self.tags[0]["group"]), char_ptr, ulong_type, pointer_to(pointer_to(self.tags[0]["group"]))], False),
            "getgid": (self.typedefs[0]["gid_t"], [], False),
            "getegid": (self.typedefs[0]["gid_t"], [], False),
            "setgid": (int_type, [self.typedefs[0]["gid_t"]], False),
            "setuid": (int_type, [self.typedefs[0]["uid_t"]], False),
            "setegid": (int_type, [self.typedefs[0]["gid_t"]], False),
            "seteuid": (int_type, [self.typedefs[0]["uid_t"]], False),
            "getgroups": (int_type, [int_type, pointer_to(self.typedefs[0]["gid_t"])], False),
            "setgroups": (int_type, [int_type, pointer_to(self.typedefs[0]["gid_t"])], False),
            "initgroups": (int_type, [char_ptr, self.typedefs[0]["gid_t"]], False),
            "mmap": (void_ptr, [void_ptr, ulong_type, int_type, int_type, int_type, long_type], False),
            "shm_open": (int_type, [char_ptr, int_type], True),
            "shm_unlink": (int_type, [char_ptr], False),
            "munmap": (int_type, [void_ptr, ulong_type], False),
            "readlink": (long_type, [char_ptr, char_ptr, ulong_type], False),
            "realpath": (char_ptr, [char_ptr, char_ptr], False),
            "lseek": (long_type, [int_type, long_type, int_type], False),
            "ftruncate": (int_type, [int_type, long_type], False),
            "fsync": (int_type, [int_type], False),
            "fdatasync": (int_type, [int_type], False),
            "utimes": (int_type, [char_ptr, pointer_to(self.tags[0]["timeval"])], False),
            "futimes": (int_type, [int_type, pointer_to(self.tags[0]["timeval"])], False),
            "__error": (pointer_to(int_type), [], False),
            "fread": (ulong_type, [void_ptr, ulong_type, ulong_type, void_ptr], False),
            "fwrite": (ulong_type, [void_ptr, ulong_type, ulong_type, void_ptr], False),
            "fgets": (char_ptr, [char_ptr, int_type, void_ptr], False),
            "fputs": (int_type, [char_ptr, void_ptr], False),
            "remove": (int_type, [char_ptr], False), "rename": (int_type, [char_ptr, char_ptr], False),
            "fseek": (int_type, [void_ptr, long_type, int_type], False),
            "ftell": (long_type, [void_ptr], False), "rewind": (void, [void_ptr], False),
            "fseeko": (int_type, [void_ptr, self.typedefs[0]["off_t"], int_type], False),
            "ftello": (self.typedefs[0]["off_t"], [void_ptr], False),
            "iswalnum_l": (int_type, [self.typedefs[0]["wint_t"], self.typedefs[0]["locale_t"]], False),
            "iswalnum": (int_type, [self.typedefs[0]["wint_t"]], False),
            "iswalpha": (int_type, [self.typedefs[0]["wint_t"]], False),
            "iswcntrl": (int_type, [self.typedefs[0]["wint_t"]], False),
            "iswctype": (int_type, [self.typedefs[0]["wint_t"], self.typedefs[0]["wctype_t"]], False),
            "iswdigit": (int_type, [self.typedefs[0]["wint_t"]], False),
            "iswgraph": (int_type, [self.typedefs[0]["wint_t"]], False),
            "iswlower": (int_type, [self.typedefs[0]["wint_t"]], False),
            "iswprint": (int_type, [self.typedefs[0]["wint_t"]], False),
            "iswpunct": (int_type, [self.typedefs[0]["wint_t"]], False),
            "iswspace": (int_type, [self.typedefs[0]["wint_t"]], False),
            "iswupper": (int_type, [self.typedefs[0]["wint_t"]], False),
            "iswxdigit": (int_type, [self.typedefs[0]["wint_t"]], False),
            "towlower": (self.typedefs[0]["wint_t"], [self.typedefs[0]["wint_t"]], False),
            "towupper": (self.typedefs[0]["wint_t"], [self.typedefs[0]["wint_t"]], False),
            "wctype": (self.typedefs[0]["wctype_t"], [char_ptr], False),
            "iswalpha_l": (int_type, [self.typedefs[0]["wint_t"], self.typedefs[0]["locale_t"]], False),
            "iswcntrl_l": (int_type, [self.typedefs[0]["wint_t"], self.typedefs[0]["locale_t"]], False),
            "iswctype_l": (int_type, [self.typedefs[0]["wint_t"], self.typedefs[0]["wctype_t"], self.typedefs[0]["locale_t"]], False),
            "iswdigit_l": (int_type, [self.typedefs[0]["wint_t"], self.typedefs[0]["locale_t"]], False),
            "iswgraph_l": (int_type, [self.typedefs[0]["wint_t"], self.typedefs[0]["locale_t"]], False),
            "iswlower_l": (int_type, [self.typedefs[0]["wint_t"], self.typedefs[0]["locale_t"]], False),
            "iswprint_l": (int_type, [self.typedefs[0]["wint_t"], self.typedefs[0]["locale_t"]], False),
            "iswpunct_l": (int_type, [self.typedefs[0]["wint_t"], self.typedefs[0]["locale_t"]], False),
            "iswspace_l": (int_type, [self.typedefs[0]["wint_t"], self.typedefs[0]["locale_t"]], False),
            "iswupper_l": (int_type, [self.typedefs[0]["wint_t"], self.typedefs[0]["locale_t"]], False),
            "iswxdigit_l": (int_type, [self.typedefs[0]["wint_t"], self.typedefs[0]["locale_t"]], False),
            "towlower_l": (self.typedefs[0]["wint_t"], [self.typedefs[0]["wint_t"], self.typedefs[0]["locale_t"]], False),
            "towupper_l": (self.typedefs[0]["wint_t"], [self.typedefs[0]["wint_t"], self.typedefs[0]["locale_t"]], False),
            "wctype_l": (self.typedefs[0]["wctype_t"], [char_ptr, self.typedefs[0]["locale_t"]], False),
            "fflush": (int_type, [void_ptr], False),
            "setvbuf": (int_type, [void_ptr, char_ptr, int_type, ulong_type], False),
            "setbuf": (void, [void_ptr, char_ptr], False), "feof": (int_type, [void_ptr], False),
            "ferror": (int_type, [void_ptr], False), "clearerr": (void, [void_ptr], False),
            "sqrt": (double_type, [double_type], False), "fabs": (double_type, [double_type], False),
            "sqrtf": (Type("float"), [Type("float")], False),
            "sqrtl": (Type("long_double"), [Type("long_double")], False),
            "fabsf": (Type("float"), [Type("float")], False),
            "fabsl": (Type("long_double"), [Type("long_double")], False),
            "ldexp": (double_type, [double_type, int_type], False),
            "scalbn": (double_type, [double_type, int_type], False),
            "scalbln": (double_type, [double_type, long_type], False),
            "log2": (double_type, [double_type], False),
            "log1p": (double_type, [double_type], False),
            "expm1": (double_type, [double_type], False),
            "hypot": (double_type, [double_type, double_type], False),
            "hypotf": (Type("float"), [Type("float"), Type("float")], False),
            "hypotl": (Type("long_double"), [Type("long_double"), Type("long_double")], False),
            "copysign": (double_type, [double_type, double_type], False),
            "copysignf": (Type("float"), [Type("float"), Type("float")], False),
            "copysignl": (Type("long_double"), [Type("long_double"), Type("long_double")], False),
            "fdim": (double_type, [double_type, double_type], False),
            "fmod": (double_type, [double_type, double_type], False),
            "fmodf": (Type("float"), [Type("float"), Type("float")], False),
            "fmodl": (Type("long_double"), [Type("long_double"), Type("long_double")], False),
            "remainder": (double_type, [double_type, double_type], False),
            "remainderf": (Type("float"), [Type("float"), Type("float")], False),
            "remainderl": (Type("long_double"), [Type("long_double"), Type("long_double")], False),
            "fma": (double_type, [double_type, double_type, double_type], False),
            "fmaf": (Type("float"), [Type("float"), Type("float"), Type("float")], False),
            "fmal": (Type("long_double"), [Type("long_double"), Type("long_double"), Type("long_double")], False),
            "fdimf": (Type("float"), [Type("float"), Type("float")], False),
            "fdiml": (Type("long_double"), [Type("long_double"), Type("long_double")], False),
            "fmax": (double_type, [double_type, double_type], False),
            "fmaxf": (Type("float"), [Type("float"), Type("float")], False),
            "fmaxl": (Type("long_double"), [Type("long_double"), Type("long_double")], False),
            "fmin": (double_type, [double_type, double_type], False),
            "fminf": (Type("float"), [Type("float"), Type("float")], False),
            "fminl": (Type("long_double"), [Type("long_double"), Type("long_double")], False),
            "nearbyint": (double_type, [double_type], False),
            "rint": (double_type, [double_type], False),
            "lrint": (long_type, [double_type], False),
            "llrint": (Type("long_long", signed=True), [double_type], False),
            "pow": (double_type, [double_type, double_type], False),
            "powf": (Type("float"), [Type("float"), Type("float")], False),
            "powl": (Type("long_double"), [Type("long_double"), Type("long_double")], False),
            "isnan": (int_type, [double_type], False),
            "isinf": (int_type, [double_type], False),
            "isfinite": (int_type, [double_type], False),
            "isnormal": (int_type, [double_type], False),
            "fpclassify": (int_type, [double_type], False),
            "sin": (double_type, [double_type], False), "cos": (double_type, [double_type], False),
            "sinf": (Type("float"), [Type("float")], False), "sinl": (Type("long_double"), [Type("long_double")], False),
            "cosf": (Type("float"), [Type("float")], False), "cosl": (Type("long_double"), [Type("long_double")], False),
            "asin": (double_type, [double_type], False),
            "asinf": (Type("float"), [Type("float")], False), "asinl": (Type("long_double"), [Type("long_double")], False),
            "atan": (double_type, [double_type], False),
            "acos": (double_type, [double_type], False),
            "atan2": (double_type, [double_type, double_type], False),
            "atan2f": (Type("float"), [Type("float"), Type("float")], False),
            "atan2l": (Type("long_double"), [Type("long_double"), Type("long_double")], False),
            "acosf": (Type("float"), [Type("float")], False), "acosl": (Type("long_double"), [Type("long_double")], False),
            "atanf": (Type("float"), [Type("float")], False), "atanl": (Type("long_double"), [Type("long_double")], False),
            "sinh": (double_type, [double_type], False), "cosh": (double_type, [double_type], False),
            "asinh": (double_type, [double_type], False),
            "acosh": (double_type, [double_type], False),
            "atanh": (double_type, [double_type], False),
            "asinhf": (Type("float"), [Type("float")], False), "asinhl": (Type("long_double"), [Type("long_double")], False),
            "acoshf": (Type("float"), [Type("float")], False), "acoshl": (Type("long_double"), [Type("long_double")], False),
            "atanhf": (Type("float"), [Type("float")], False), "atanhl": (Type("long_double"), [Type("long_double")], False),
            "sinhf": (Type("float"), [Type("float")], False), "sinhl": (Type("long_double"), [Type("long_double")], False),
            "coshf": (Type("float"), [Type("float")], False), "coshl": (Type("long_double"), [Type("long_double")], False),
            "tanh": (double_type, [double_type], False), "fabs": (double_type, [double_type], False),
            "tanhf": (Type("float"), [Type("float")], False), "tanhl": (Type("long_double"), [Type("long_double")], False),
            "sqrt": (double_type, [double_type], False), "round": (double_type, [double_type], False),
            "cbrt": (double_type, [double_type], False),
            "cbrtf": (Type("float"), [Type("float")], False), "cbrtl": (Type("long_double"), [Type("long_double")], False),
            "roundf": (Type("float"), [Type("float")], False), "roundl": (Type("long_double"), [Type("long_double")], False),
            "tan": (double_type, [double_type], False), "exp": (double_type, [double_type], False),
            "log": (double_type, [double_type], False), "log10": (double_type, [double_type], False),
            "erf": (double_type, [double_type], False), "erff": (Type("float"), [Type("float")], False),
            "erfl": (Type("long_double"), [Type("long_double")], False),
            "erfc": (double_type, [double_type], False), "erfcf": (Type("float"), [Type("float")], False),
            "erfcl": (Type("long_double"), [Type("long_double")], False),
            "lgamma": (double_type, [double_type], False), "lgammaf": (Type("float"), [Type("float")], False),
            "lgammal": (Type("long_double"), [Type("long_double")], False),
            "tgamma": (double_type, [double_type], False), "tgammaf": (Type("float"), [Type("float")], False),
            "tgammal": (Type("long_double"), [Type("long_double")], False),
            "floor": (double_type, [double_type], False), "ceil": (double_type, [double_type], False),
            "floorf": (Type("float"), [Type("float")], False), "floorl": (Type("long_double"), [Type("long_double")], False),
            "ceilf": (Type("float"), [Type("float")], False), "ceill": (Type("long_double"), [Type("long_double")], False),
            "time": (long_type, [pointer_to(long_type)], False),
            "ctime": (char_ptr, [pointer_to(long_type)], False),
            "asctime": (char_ptr, [pointer_to(self.typedefs[0]["tm"])], False),
            "mktime": (long_type, [pointer_to(self.typedefs[0]["tm"])], False),
            "tzset": (void, [], False),
            "localtime_r": (pointer_to(self.typedefs[0]["tm"]), [pointer_to(long_type), pointer_to(self.typedefs[0]["tm"])], False),
            "gmtime_r": (pointer_to(self.typedefs[0]["tm"]), [pointer_to(long_type), pointer_to(self.typedefs[0]["tm"])], False),
            "clock_gettime": (int_type, [int_type, pointer_to(self.tags[0]["timespec"])], False),
            "clock_getres": (int_type, [int_type, pointer_to(self.tags[0]["timespec"])], False),
            "clock_gettime_nsec_np": (ulong_type, [int_type], False),
            "localtime": (pointer_to(self.typedefs[0]["tm"]), [pointer_to(long_type)], False),
            "gmtime": (pointer_to(self.typedefs[0]["tm"]), [pointer_to(long_type)], False),
            "setjmp": (int_type, [void_ptr], False), "_setjmp": (int_type, [void_ptr], False),
            "longjmp": (void, [void_ptr, int_type], False),
            "sigsetjmp": (int_type, [void_ptr, int_type], False),
            "siglongjmp": (void, [void_ptr, int_type], False),
            "sigemptyset": (int_type, [pointer_to(sigset_type)], False),
            "sigaction": (int_type, [int_type, pointer_to(sigaction_type), pointer_to(sigaction_type)], False),
            "setitimer": (int_type, [int_type, pointer_to(itimerval_type), pointer_to(itimerval_type)], False),
            "getitimer": (int_type, [int_type, pointer_to(itimerval_type)], False),
            "sigaddset": (int_type, [pointer_to(sigset_type), int_type], False),
            "sigdelset": (int_type, [pointer_to(sigset_type), int_type], False),
            "sigismember": (int_type, [pointer_to(sigset_type), int_type], False),
            "sigfillset": (int_type, [pointer_to(sigset_type)], False),
            "sigprocmask": (int_type, [int_type, pointer_to(sigset_type), pointer_to(sigset_type)], False),
            "kill": (int_type, [self.typedefs[0]["pid_t"], int_type], False),
            "raise": (int_type, [int_type], False),
            "siginterrupt": (int_type, [int_type, int_type], False),
            "sigpending": (int_type, [pointer_to(sigset_type)], False),
            "sigsuspend": (int_type, [pointer_to(sigset_type)], False),
            "killpg": (int_type, [self.typedefs[0]["pid_t"], int_type], False),
            "waitpid": (self.typedefs[0]["pid_t"], [self.typedefs[0]["pid_t"], pointer_to(int_type), int_type], False),
            "wait": (self.typedefs[0]["pid_t"], [pointer_to(int_type)], False),
            "wait4": (self.typedefs[0]["pid_t"], [self.typedefs[0]["pid_t"], pointer_to(int_type), int_type, void_ptr], False),
            "fork": (self.typedefs[0]["pid_t"], [], False),
            "execve": (int_type, [char_ptr, pointer_to(pointer_to(Type("char"))), pointer_to(pointer_to(Type("char")))], False),
            "execv": (int_type, [char_ptr, pointer_to(pointer_to(Type("char")))], False),
            "execl": (int_type, [char_ptr, char_ptr], True),
            "execle": (int_type, [char_ptr, char_ptr], True),
            "execlp": (int_type, [char_ptr, char_ptr], True),
            "execvp": (int_type, [char_ptr, pointer_to(pointer_to(Type("char")))], False),
            "vfork": (self.typedefs[0]["pid_t"], [], False),
            "setpgid": (int_type, [self.typedefs[0]["pid_t"], self.typedefs[0]["pid_t"]], False),
            "setsid": (self.typedefs[0]["pid_t"], [], False),
            "getpgid": (self.typedefs[0]["pid_t"], [self.typedefs[0]["pid_t"]], False),
            "getpgrp": (self.typedefs[0]["pid_t"], [], False),
            "signal": (void_ptr, [int_type, void_ptr], False),
            "clock": (long_type, [], False), "difftime": (double_type, [long_type, long_type], False),
            "qsort": (void, [void_ptr, ulong_type, ulong_type, pointer_to(function_type(int_type, [void_ptr, void_ptr], False))], False),
            "bsearch": (void_ptr, [void_ptr, void_ptr, ulong_type, ulong_type, pointer_to(function_type(int_type, [void_ptr, void_ptr], False))], False),
            "rand": (int_type, [], False), "srand": (void, [Type("int", signed=False)], False),
            "random": (long_type, [], False), "srandom": (void, [Type("int", signed=False)], False),
            "abs": (int_type, [int_type], False), "labs": (long_type, [long_type], False),
            "tolower": (int_type, [int_type], False), "toupper": (int_type, [int_type], False),
            "isspace": (int_type, [int_type], False), "isdigit": (int_type, [int_type], False),
            "isalpha": (int_type, [int_type], False), "isalnum": (int_type, [int_type], False),
            "isupper": (int_type, [int_type], False), "islower": (int_type, [int_type], False),
            "isxdigit": (int_type, [int_type], False), "isprint": (int_type, [int_type], False),
            "iscntrl": (int_type, [int_type], False), "ispunct": (int_type, [int_type], False),
            "isgraph": (int_type, [int_type], False),
            "isascii": (int_type, [int_type], False),
            "isblank": (int_type, [int_type], False),
            "isalnum_l": (int_type, [int_type, self.typedefs[0]["locale_t"]], False),
            "isalpha_l": (int_type, [int_type, self.typedefs[0]["locale_t"]], False),
            "isblank_l": (int_type, [int_type, self.typedefs[0]["locale_t"]], False),
            "iscntrl_l": (int_type, [int_type, self.typedefs[0]["locale_t"]], False),
            "isdigit_l": (int_type, [int_type, self.typedefs[0]["locale_t"]], False),
            "isgraph_l": (int_type, [int_type, self.typedefs[0]["locale_t"]], False),
            "islower_l": (int_type, [int_type, self.typedefs[0]["locale_t"]], False),
            "isprint_l": (int_type, [int_type, self.typedefs[0]["locale_t"]], False),
            "ispunct_l": (int_type, [int_type, self.typedefs[0]["locale_t"]], False),
            "isspace_l": (int_type, [int_type, self.typedefs[0]["locale_t"]], False),
            "isupper_l": (int_type, [int_type, self.typedefs[0]["locale_t"]], False),
            "isxdigit_l": (int_type, [int_type, self.typedefs[0]["locale_t"]], False),
            "tolower_l": (int_type, [int_type, self.typedefs[0]["locale_t"]], False),
            "toupper_l": (int_type, [int_type, self.typedefs[0]["locale_t"]], False),
            "pthread_create": (int_type, [pointer_to(self.typedefs[0]["pthread_t"]),
                                           pointer_to(self.typedefs[0]["pthread_attr_t"]),
                                           pointer_to(function_type(void_ptr, [void_ptr], False)), void_ptr], False),
            "pthread_join": (int_type, [self.typedefs[0]["pthread_t"], pointer_to(void_ptr)], False),
            "pthread_mutex_init": (int_type, [pointer_to(self.typedefs[0]["pthread_mutex_t"]),
                                               pointer_to(self.typedefs[0]["pthread_mutexattr_t"])], False),
            "pthread_mutex_destroy": (int_type, [pointer_to(self.typedefs[0]["pthread_mutex_t"])], False),
            "pthread_mutex_lock": (int_type, [pointer_to(self.typedefs[0]["pthread_mutex_t"])], False),
            "pthread_mutex_trylock": (int_type, [pointer_to(self.typedefs[0]["pthread_mutex_t"])], False),
            "pthread_mutex_unlock": (int_type, [pointer_to(self.typedefs[0]["pthread_mutex_t"])], False),
            "pthread_mutexattr_init": (int_type, [pointer_to(self.typedefs[0]["pthread_mutexattr_t"])], False),
            "pthread_mutexattr_settype": (int_type, [pointer_to(self.typedefs[0]["pthread_mutexattr_t"]), int_type], False),
            "pthread_mutexattr_destroy": (int_type, [pointer_to(self.typedefs[0]["pthread_mutexattr_t"])], False),
            "pthread_cond_init": (int_type, [pointer_to(self.typedefs[0]["pthread_cond_t"]), pointer_to(self.typedefs[0]["pthread_condattr_t"])], False),
            "pthread_cond_destroy": (int_type, [pointer_to(self.typedefs[0]["pthread_cond_t"])], False),
            "pthread_cond_wait": (int_type, [pointer_to(self.typedefs[0]["pthread_cond_t"]), pointer_to(self.typedefs[0]["pthread_mutex_t"])], False),
            "pthread_cond_timedwait": (int_type, [pointer_to(self.typedefs[0]["pthread_cond_t"]), pointer_to(self.typedefs[0]["pthread_mutex_t"]), pointer_to(self.tags[0]["timespec"])], False),
            "pthread_cond_signal": (int_type, [pointer_to(self.typedefs[0]["pthread_cond_t"])], False),
            "pthread_cond_broadcast": (int_type, [pointer_to(self.typedefs[0]["pthread_cond_t"])], False),
            "pthread_condattr_init": (int_type, [pointer_to(self.typedefs[0]["pthread_condattr_t"])], False),
            "pthread_condattr_destroy": (int_type, [pointer_to(self.typedefs[0]["pthread_condattr_t"])], False),
            "pthread_condattr_setclock": (int_type, [pointer_to(self.typedefs[0]["pthread_condattr_t"]), int_type], False),
            "pthread_condattr_getclock": (int_type, [pointer_to(self.typedefs[0]["pthread_condattr_t"]), pointer_to(int_type)], False),
            "pthread_rwlock_init": (int_type, [pointer_to(self.typedefs[0]["pthread_rwlock_t"]), pointer_to(self.typedefs[0]["pthread_rwlockattr_t"])], False),
            "pthread_rwlock_destroy": (int_type, [pointer_to(self.typedefs[0]["pthread_rwlock_t"])], False),
            "pthread_rwlock_rdlock": (int_type, [pointer_to(self.typedefs[0]["pthread_rwlock_t"])], False),
            "pthread_rwlock_wrlock": (int_type, [pointer_to(self.typedefs[0]["pthread_rwlock_t"])], False),
            "pthread_rwlock_unlock": (int_type, [pointer_to(self.typedefs[0]["pthread_rwlock_t"])], False),
            "pthread_rwlock_tryrdlock": (int_type, [pointer_to(self.typedefs[0]["pthread_rwlock_t"])], False),
            "pthread_rwlock_trywrlock": (int_type, [pointer_to(self.typedefs[0]["pthread_rwlock_t"])], False),
            "pthread_rwlockattr_init": (int_type, [pointer_to(self.typedefs[0]["pthread_rwlockattr_t"])], False),
            "pthread_rwlockattr_destroy": (int_type, [pointer_to(self.typedefs[0]["pthread_rwlockattr_t"])], False),
            "pthread_key_create": (int_type, [pointer_to(self.typedefs[0]["pthread_key_t"]), void_ptr], False),
            "pthread_key_delete": (int_type, [self.typedefs[0]["pthread_key_t"]], False),
            "pthread_setspecific": (int_type, [self.typedefs[0]["pthread_key_t"], void_ptr], False),
            "pthread_getspecific": (void_ptr, [self.typedefs[0]["pthread_key_t"]], False),
            "pthread_once": (void, [pointer_to(self.typedefs[0]["pthread_once_t"]), void_ptr], False),
            "pthread_sigmask": (int_type, [int_type, pointer_to(self.typedefs[0]["sigset_t"]), pointer_to(self.typedefs[0]["sigset_t"])], False),
            "sigwait": (int_type, [pointer_to(self.typedefs[0]["sigset_t"]), pointer_to(int_type)], False),
            "pthread_self": (self.typedefs[0]["pthread_t"], [], False),
            "pthread_is_threaded_np": (int_type, [], False),
            "pthread_equal": (int_type, [self.typedefs[0]["pthread_t"], self.typedefs[0]["pthread_t"]], False),
        }
        signatures.update({
            "gettimeofday": (int_type, [pointer_to(self.typedefs[0]["timeval"]), void_ptr], False),
            "gethostname": (int_type, [char_ptr, ulong_type], False),
            "sysconf": (long_type, [int_type], False),
            "getpagesize": (int_type, [], False),
            "getopt": (int_type, [int_type, pointer_to(pointer_to(Type("char"))), char_ptr], False),
            "getopt_long": (int_type, [int_type, pointer_to(pointer_to(Type("char"))), char_ptr, pointer_to(self.tags[0]["option"]), pointer_to(int_type)], False),
            "getopt_long_only": (int_type, [int_type, pointer_to(pointer_to(Type("char"))), char_ptr, pointer_to(self.tags[0]["option"]), pointer_to(int_type)], False),
            "getrlimit": (int_type, [int_type, pointer_to(self.tags[0]["rlimit"])], False),
            "setrlimit": (int_type, [int_type, pointer_to(self.tags[0]["rlimit"])], False),
            "nanosleep": (int_type, [pointer_to(self.tags[0]["timespec"]), pointer_to(self.tags[0]["timespec"])], False),
            "usleep": (int_type, [Type("int", signed=False)], False),
            "sleep": (Type("int", signed=False), [Type("int", signed=False)], False),
            "strcspn": (ulong_type, [char_ptr, char_ptr], False),
            "strspn": (ulong_type, [char_ptr, char_ptr], False),
            "strtok": (char_ptr, [char_ptr, char_ptr], False),
            "strtok_r": (char_ptr, [char_ptr, char_ptr, pointer_to(char_ptr)], False),
            "strchr": (char_ptr, [char_ptr, int_type], False),
            "strrchr": (char_ptr, [char_ptr, int_type], False),
            "strstr": (char_ptr, [char_ptr, char_ptr], False),
            "strpbrk": (char_ptr, [char_ptr, char_ptr], False),
            "htonl": (Type("int", signed=False), [Type("int", signed=False)], False),
            "ntohl": (Type("int", signed=False), [Type("int", signed=False)], False),
            "htons": (Type("short", signed=False), [Type("short", signed=False)], False),
            "ntohs": (Type("short", signed=False), [Type("short", signed=False)], False),
            "ioctl": (int_type, [int_type, ulong_type], True),
            "tcgetattr": (int_type, [int_type, pointer_to(self.tags[0]["termios"])], False),
            "tcsetattr": (int_type, [int_type, int_type, pointer_to(self.tags[0]["termios"])], False),
            "cfmakeraw": (void, [pointer_to(self.tags[0]["termios"])], False),
            "cfsetispeed": (int_type, [pointer_to(self.tags[0]["termios"]), ulong_type], False),
            "cfsetospeed": (int_type, [pointer_to(self.tags[0]["termios"]), ulong_type], False),
            "cfsetspeed": (int_type, [pointer_to(self.tags[0]["termios"]), ulong_type], False),
            "cfgetispeed": (ulong_type, [pointer_to(self.tags[0]["termios"])], False),
            "cfgetospeed": (ulong_type, [pointer_to(self.tags[0]["termios"])], False),
            "tcdrain": (int_type, [int_type], False),
            "tcflush": (int_type, [int_type, int_type], False),
            "tcflow": (int_type, [int_type, int_type], False),
            "tcsendbreak": (int_type, [int_type, int_type], False),
            "dlopen": (void_ptr, [char_ptr, int_type], False),
            "dlsym": (void_ptr, [void_ptr, char_ptr], False),
            "dlclose": (int_type, [void_ptr], False),
            "dlerror": (char_ptr, [], False),
            "backtrace": (int_type, [pointer_to(pointer_to(Type("void"))), int_type], False),
            "backtrace_symbols": (pointer_to(pointer_to(Type("char"))), [pointer_to(pointer_to(Type("void"))), int_type], False),
            "backtrace_symbols_fd": (void, [pointer_to(pointer_to(Type("void"))), int_type, int_type], False),
            "openlog": (void, [char_ptr, int_type, int_type], False),
            "closelog": (void, [], False),
            "setlogmask": (int_type, [int_type], False),
            "syslog": (void, [int_type, char_ptr], True),
            "_NSGetArgv": (pointer_to(pointer_to(char_ptr)), [], False),
            "_NSGetEnviron": (pointer_to(pointer_to(char_ptr)), [], False),
            "_NSGetProgname": (pointer_to(char_ptr), [], False),
            "sysctlbyname": (int_type, [char_ptr, void_ptr, pointer_to(ulong_type), void_ptr, ulong_type], False),
            "OSAtomicCompareAndSwap32Barrier": (int_type, [int_type, int_type, pointer_to(int_type)], False),
            "OSAtomicCompareAndSwap64Barrier": (int_type, [long_type, long_type, pointer_to(long_type)], False),
            "OSAtomicAdd32": (int_type, [int_type, pointer_to(int_type)], False),
            "OSAtomicAdd64": (long_type, [long_type, pointer_to(long_type)], False),
            "OSMemoryBarrier": (void, [], False),
            "gethostbyname": (pointer_to(self.tags[0]["hostent"]), [char_ptr], False),
            "getifaddrs": (int_type, [pointer_to(pointer_to(self.tags[0]["ifaddrs"]))], False),
            "freeifaddrs": (void, [pointer_to(self.tags[0]["ifaddrs"])], False),
            "getaddrinfo": (int_type, [char_ptr, char_ptr, pointer_to(self.tags[0]["addrinfo"]), pointer_to(pointer_to(self.tags[0]["addrinfo"]))], False),
            "freeaddrinfo": (void, [pointer_to(self.tags[0]["addrinfo"])], False),
            "gai_strerror": (char_ptr, [int_type], False),
            "getnameinfo": (int_type, [pointer_to(self.tags[0]["sockaddr"]), self.typedefs[0]["socklen_t"], char_ptr, self.typedefs[0]["socklen_t"], char_ptr, self.typedefs[0]["socklen_t"], int_type], False),
            "gethostbyaddr": (pointer_to(self.tags[0]["hostent"]), [void_ptr, self.typedefs[0]["socklen_t"], int_type], False),
            "accept": (int_type, [int_type, pointer_to(self.tags[0]["sockaddr"]), pointer_to(self.typedefs[0]["socklen_t"])], False),
            "bind": (int_type, [int_type, pointer_to(self.tags[0]["sockaddr"]), pointer_to(self.typedefs[0]["socklen_t"])], False),
            "connect": (int_type, [int_type, pointer_to(self.tags[0]["sockaddr"]), pointer_to(self.typedefs[0]["socklen_t"])], False),
            "listen": (int_type, [int_type, int_type], False),
            "shutdown": (int_type, [int_type, int_type], False),
            "fcntl": (int_type, [int_type, int_type], True),
            "fstat": (int_type, [int_type, pointer_to(self.tags[0]["stat"])], False),
            "statfs": (int_type, [char_ptr, pointer_to(self.tags[0]["statfs"])], False),
            "fstatfs": (int_type, [int_type, pointer_to(self.tags[0]["statfs"])], False),
            "stat": (int_type, [char_ptr, pointer_to(self.tags[0]["stat"])], False),
            "lstat": (int_type, [char_ptr, pointer_to(self.tags[0]["stat"])], False),
            "getpeername": (int_type, [int_type, pointer_to(self.tags[0]["sockaddr"]), pointer_to(self.typedefs[0]["socklen_t"])], False),
            "getsockname": (int_type, [int_type, pointer_to(self.tags[0]["sockaddr"]), pointer_to(self.typedefs[0]["socklen_t"])], False),
            "recv": (long_type, [int_type, void_ptr, ulong_type, int_type], False),
            "send": (long_type, [int_type, void_ptr, ulong_type, int_type], False),
            "readv": (long_type, [int_type, pointer_to(self.tags[0]["iovec"]), int_type], False),
            "writev": (long_type, [int_type, pointer_to(self.tags[0]["iovec"]), int_type], False),
            "sendmsg": (long_type, [int_type, pointer_to(self.tags[0]["msghdr"]), int_type], False),
            "recvmsg": (long_type, [int_type, pointer_to(self.tags[0]["msghdr"]), int_type], False),
            "recvfrom": (long_type, [int_type, void_ptr, ulong_type, int_type, pointer_to(self.tags[0]["sockaddr"]), pointer_to(self.typedefs[0]["socklen_t"])], False),
            "sendto": (long_type, [int_type, void_ptr, ulong_type, int_type, pointer_to(self.tags[0]["sockaddr"]), pointer_to(self.typedefs[0]["socklen_t"])], False),
            "setsockopt": (int_type, [int_type, int_type, int_type, void_ptr, self.typedefs[0]["socklen_t"]], False),
            "getsockopt": (int_type, [int_type, int_type, int_type, void_ptr, pointer_to(self.typedefs[0]["socklen_t"])], False),
            "socket": (int_type, [int_type, int_type, int_type], False),
            "select": (int_type, [int_type, pointer_to(self.tags[0]["fd_set"]), pointer_to(self.tags[0]["fd_set"]), pointer_to(self.tags[0]["fd_set"]), pointer_to(self.typedefs[0]["timeval"])], False),
            "strftime": (ulong_type, [char_ptr, ulong_type, char_ptr, pointer_to(self.typedefs[0]["tm"])], False),
            "strftime_l": (ulong_type, [char_ptr, ulong_type, char_ptr, pointer_to(self.typedefs[0]["tm"]), self.typedefs[0]["locale_t"]], False),
            "strcoll_l": (int_type, [char_ptr, char_ptr, self.typedefs[0]["locale_t"]], False),
            "strxfrm_l": (ulong_type, [char_ptr, char_ptr, ulong_type, self.typedefs[0]["locale_t"]], False),
            "strptime_l": (char_ptr, [char_ptr, char_ptr, pointer_to(self.typedefs[0]["tm"]), self.typedefs[0]["locale_t"]], False),
            "unlink": (int_type, [char_ptr], False),
            "opendir": (pointer_to(self.typedefs[0]["DIR"]), [char_ptr], False),
            "fdopendir": (pointer_to(self.typedefs[0]["DIR"]), [int_type], False),
            "readdir": (pointer_to(self.tags[0]["dirent"]), [pointer_to(self.typedefs[0]["DIR"])], False),
            "closedir": (int_type, [pointer_to(self.typedefs[0]["DIR"])], False),
            "rewinddir": (void, [pointer_to(self.typedefs[0]["DIR"])], False),
            "mkdir": (int_type, [char_ptr, self.typedefs[0]["mode_t"]], False),
            "glob": (int_type, [char_ptr, int_type, void_ptr, pointer_to(self.typedefs[0]["glob_t"])], False),
            "globfree": (void, [pointer_to(self.typedefs[0]["glob_t"])], False),
            "isatty": (int_type, [int_type], False),
            "socketpair": (int_type, [int_type, int_type, int_type, pointer_to(int_type)], False),
            "semctl": (int_type, [int_type, int_type, int_type], True),
            "semget": (int_type, [self.typedefs[0]["key_t"], int_type, int_type], False),
            "semop": (int_type, [int_type, pointer_to(self.tags[0]["sembuf"]), self.typedefs[0]["size_t"]], False),
            "shmat": (void_ptr, [int_type, pointer_to(Type("void")), int_type], False),
            "shmctl": (int_type, [int_type, int_type, pointer_to(self.tags[0]["shmid_ds"])], False),
            "shmdt": (int_type, [pointer_to(Type("void"))], False),
            "shmget": (int_type, [self.typedefs[0]["key_t"], self.typedefs[0]["size_t"], int_type], False),
            "getrusage": (int_type, [int_type, pointer_to(self.tags[0]["rusage"])], False),
            "getpeereid": (int_type, [int_type, pointer_to(self.typedefs[0]["uid_t"]), pointer_to(self.typedefs[0]["gid_t"])], False),
            "poll": (int_type, [pointer_to(self.tags[0]["pollfd"]), ulong_type, int_type], False),
            "kqueue": (int_type, [], False),
            "kevent": (int_type, [int_type, pointer_to(self.tags[0]["kevent"]), int_type,
                                  pointer_to(self.tags[0]["kevent"]), int_type,
                                  pointer_to(self.tags[0]["timespec"])], False),
        })
        for name, (result, params, variadic) in signatures.items():
            self.scopes[0][name] = Symbol(name, function_type(result, params, variadic,
                                                               unspecified=params is None), "function")
        self.typedefs[0]["memory_order"] = int_type
        atomic_types = {
            "atomic_bool": self.typedefs[0]["bool"], "atomic_char": Type("char", signed=True),
            "atomic_schar": Type("char", signed=True), "atomic_uchar": Type("char", signed=False),
            "atomic_short": Type("short", signed=True), "atomic_ushort": Type("short", signed=False),
            "atomic_int": int_type, "atomic_uint": Type("int", signed=False),
            "atomic_long": long_type, "atomic_ulong": ulong_type,
            "atomic_llong": Type("long_long", signed=True),
            "atomic_ullong": Type("long_long", signed=False), "atomic_size_t": ulong_type,
        }
        for name, base in atomic_types.items():
            atomic = base.copy()
            atomic.qualifiers = tuple(base.qualifiers + ("_Atomic",))
            self.typedefs[0][name] = atomic
        for name, value in {
            "memory_order_relaxed": 0, "memory_order_consume": 1, "memory_order_acquire": 2,
            "memory_order_release": 3, "memory_order_acq_rel": 4, "memory_order_seq_cst": 5,
        }.items():
            self.scopes[0][name] = Symbol(name, int_type, "enum_constant", value)
        for name in ("atomic_thread_fence", "atomic_signal_fence",
                     "__atomic_thread_fence", "__atomic_signal_fence"):
            self.scopes[0][name] = Symbol(name, function_type(void, [int_type], False), "function")
        for name in ("__builtin_va_start", "__builtin_va_end", "__builtin_va_copy"):
            self.scopes[0][name] = Symbol(name, function_type(void, None, unspecified=True), "function")
        self.scopes[0]["__assert_fail"] = Symbol(
            "__assert_fail", function_type(void, [char_ptr, char_ptr, Type("int", signed=False), char_ptr], variadic=True), "function")
        self.scopes[0]["__assert_rtn"] = Symbol(
            "__assert_rtn", function_type(void, [char_ptr, char_ptr, Type("int", signed=True), char_ptr], variadic=False), "function")
        self.scopes[0]["__func__"] = Symbol("__func__", char_ptr, "variable")
        for name in ("stdin", "stdout", "stderr"):
            self.scopes[0][name] = Symbol(name, void_ptr, "variable")
        self.scopes[0]["errno"] = Symbol("errno", int_type, "variable")
        for name in ("optind", "opterr", "optopt", "daylight"):
            self.scopes[0][name] = Symbol(name, int_type, "variable")
        self.scopes[0]["optarg"] = Symbol("optarg", char_ptr, "variable")
        for name in ("tzname", "environ"):
            self.scopes[0][name] = Symbol(name, pointer_to(char_ptr), "variable")
        self.scopes[0]["timezone"] = Symbol("timezone", long_type, "variable")
        for name, value in {"EXIT_SUCCESS": 0, "EXIT_FAILURE": 1, "EOF": -1,
                            "SEEK_SET": 0, "SEEK_CUR": 1, "SEEK_END": 2,
                            "RAND_MAX": 2147483647}.items():
            self.scopes[0][name] = Symbol(name, int_type, "enum_constant", value)
        for name, value in POSIX_CONSTANTS.items():
            self.scopes[0][name] = Symbol(name, int_type, "enum_constant", value)
        for name, value in STDINT_CONSTANTS.items():
            self.scopes[0][name] = Symbol(name, int_type, "enum_constant", value)

    # ---- scopes and types ---------------------------------------------
    def lookup(self, name: str) -> Symbol | None:
        for scope in reversed(self.scopes):
            if name in scope:
                return scope[name]
        return None

    def lookup_typedef(self, name: str) -> Type | None:
        for scope in reversed(self.typedefs):
            if name in scope:
                return scope[name]
        return None

    def lookup_tag(self, name: str) -> Type | None:
        for scope in reversed(self.tags):
            if name in scope:
                return scope[name]
        return None

    def resolve_type(self, typ: Type | None) -> Type | None:
        if typ is None:
            return None
        # Signed and unsigned __int128 are distinct builtin integer types,
        # not two definitions of one struct tag.
        if self.is_int128(typ):
            return typ
        if typ.kind == "typedef":
            key = ("typedef", typ.typedef_name or typ.name or "")
        elif typ.kind in {"struct", "union", "enum"} and typ.name:
            key = (typ.kind, typ.name)
        else:
            key = ("id", id(typ))
        if key in self._resolving_types:
            return typ
        cached = self._resolved_types.get(key)
        is_definition = ((typ.kind in {"struct", "union"} and typ.fields is not None) or
                         (typ.kind == "enum" and typ.values is not None))
        new_definition = (is_definition and key[0] in {"struct", "union", "enum"} and
                          key not in self._definition_tags)
        if new_definition:
            self._definition_tags.add(key)
            self._resolved_types.clear()
        if not new_definition and cached is not None and (key[0] != "id" or cached[0] is typ):
            return cached[1]
        self._resolving_types.add(key)
        try:
            result = self._resolve_type_uncached(typ)
            self._resolved_types[key] = (typ, result)
            return result
        finally:
            self._resolving_types.remove(key)

    def _resolve_type_uncached(self, typ: Type | None) -> Type | None:
        if typ is None:
            return None
        if typ.kind == "typeof":
            if typ.element is not None:
                result = self.resolve_type(typ.element)
            else:
                result = self.check_expr(typ.expression)
            if typ.typeof_unqual:
                result = self.unqualify_type(result)
            return result
        if typ.kind == "typedef":
            name = typ.typedef_name or typ.name or ""
            resolved = self.lookup_typedef(name)
            if resolved is None:
                self.error(f"unknown typedef name '{name}'", typ)
            return self.resolve_type(resolved)
        if typ.kind == "pointer":
            result = typ.copy()
            result.element = self.resolve_type(typ.element)
            return result
        if typ.kind == "array":
            result = typ.copy()
            result.element = self.resolve_type(typ.element)
            return result
        if typ.kind == "function":
            result = typ.copy()
            result.return_type = self.resolve_type(typ.return_type)
            result.params = [self.resolve_type(p) for p in (typ.params or [])] if typ.params is not None else None
            return result
        if typ.kind in {"struct", "union"} and typ.fields is None and typ.name:
            tag = self.lookup_tag(typ.name)
            if tag is not None:
                return tag
            typedef = self.lookup_typedef(typ.name)
            if typedef is not None and typedef is not typ:
                return self.resolve_type(typedef)
        if typ.kind in {"struct", "union"} and typ.fields is not None:
            result = typ.copy()
            result.fields = []
            for field in typ.fields or []:
                field_type = self.resolve_type(field.type)
                if field_type.kind == "enum" and field_type.values is not None:
                    self.register_enum(field_type, field.declarator)
                result.fields.append(Field(field.name, field_type, field.declarator,
                                           field.line, field.column))
            if typ.name:
                existing = self.lookup_tag(typ.name)
                if existing is not None and existing is not typ and existing.fields is None:
                    self.tags[-1][typ.name] = result
                elif typ.name:
                    self.tags[-1][typ.name] = result
            return result
        if typ.kind == "enum" and typ.values is not None:
            result = typ.copy()
            if typ.name:
                self.tags[-1][typ.name] = result
            return result
        return typ

    def declare(self, symbol: Symbol, node=None, global_scope: bool = False) -> None:
        scope = self.scopes[-1]
        if symbol.name in scope and symbol.kind != "function":
            old = scope[symbol.name]
            compatible_redeclaration = (
                old.kind == "variable" and symbol.kind == "variable" and
                self.compatible(old.type, symbol.type) and
                (global_scope or "extern" in old.storage or "extern" in symbol.storage)
            )
            if not compatible_redeclaration:
                self.error(f"redeclaration of '{symbol.name}'", node)
            if old.kind == "variable":
                # A previous extern declaration supplies the array bound and
                # symbol identity for a later definition.  Do not replace that
                # bound with the smaller initializer-list count.
                if old.type.kind == "array" and old.type.length is not None:
                    symbol.type = old.type
                    if node is not None and hasattr(node, "resolved_type"):
                        node.resolved_type = old.type
                if "extern" in old.storage and "extern" not in symbol.storage:
                    old.storage = symbol.storage
            return
        if symbol.kind == "function" and symbol.name in scope:
            old = scope[symbol.name]
            if old.kind != "function" or not self.compatible(old.type, symbol.type):
                self.error(f"conflicting declaration of '{symbol.name}'", node)
            return
        scope[symbol.name] = symbol

    def declare_typedef(self, name: str, typ: Type, node=None) -> None:
        if name in self.typedefs[-1]:
            if self.compatible(self.typedefs[-1][name], typ):
                return
            self.error(f"redeclaration of typedef '{name}'", node)
        self.typedefs[-1][name] = typ
        self._resolved_types.clear()

    def unqualify_type(self, typ: Type | None) -> Type | None:
        typ = self.resolve_type(typ)
        if typ is None:
            return None
        result = typ.copy()
        result.qualifiers = tuple(q for q in typ.qualifiers if q not in {"const", "volatile", "restrict", "_Atomic"})
        if result.kind == "array":
            result.element = self.unqualify_array_element(result.element)
        return result

    def unqualify_array_element(self, typ: Type | None) -> Type | None:
        typ = self.resolve_type(typ)
        if typ is None:
            return None
        result = typ.copy()
        result.qualifiers = tuple(q for q in typ.qualifiers if q not in {"const", "volatile", "restrict", "_Atomic"})
        if result.kind == "array":
            result.element = self.unqualify_array_element(result.element)
        return result

    def same_type(self, left: Type | None, right: Type | None, seen=None) -> bool:
        left = self.resolve_type(left)
        right = self.resolve_type(right)
        if left is None or right is None:
            return left is right
        if seen is None:
            seen = set()
        pair = (id(left), id(right))
        if pair in seen:
            return True
        seen.add(pair)
        if left.kind != right.kind or set(left.qualifiers) != set(right.qualifiers):
            return False
        if self.is_int128(left) or self.is_int128(right):
            return self.is_int128(left) and self.is_int128(right) and left.signed == right.signed
        if left.kind in ARITHMETIC_KINDS:
            if left.kind in {"float", "double", "long_double"}:
                return True
            return left.signed == right.signed
        if left.kind == "pointer":
            return self.same_type(left.element, right.element, seen)
        if left.kind == "array":
            # Array bounds do not affect compatibility for this builtin; in
            # particular, a VLA bound and a fixed bound can be compatible.
            return self.same_type(left.element, right.element, seen)
        if left.kind == "function":
            if left.variadic != right.variadic or left.unspecified != right.unspecified:
                return False
            if not self.same_type(left.return_type, right.return_type, seen):
                return False
            left_params = left.params or []
            right_params = right.params or []
            return len(left_params) == len(right_params) and all(
                self.same_type(a, b, seen) for a, b in zip(left_params, right_params))
        if left.kind in {"struct", "union"}:
            if left.name or right.name:
                return left.name == right.name
            left_fields = left.fields or []
            right_fields = right.fields or []
            return len(left_fields) == len(right_fields) and all(
                a.name == b.name and self.same_type(a.type, b.type, seen)
                for a, b in zip(left_fields, right_fields))
        if left.kind == "enum":
            return left.name == right.name
        return True

    def compatible(self, left: Type | None, right: Type | None) -> bool:
        left = self.resolve_type(left)
        right = self.resolve_type(right)
        if left is None or right is None:
            return True
        if self.is_int128(left) or self.is_int128(right):
            return self.is_int128(left) and self.is_int128(right) and left.signed == right.signed
        if self.is_integer(left) and self.is_integer(right):
            return True
        if left.kind == right.kind:
            if left.kind in {"void", "bool", "char", "short", "int", "long", "long_long",
                             "float", "double", "long_double"}:
                return left.signed == right.signed or left.kind in {"void", "bool", "float", "double", "long_double"}
            if left.kind in {"pointer"}:
                return self.compatible(left.element, right.element)
            if left.kind == "array":
                return self.compatible(left.element, right.element)
            if left.kind == "function":
                return self.compatible(left.return_type, right.return_type)
            if left.kind in {"struct", "union", "enum"}:
                return left.name == right.name or left is right
            return True
        if left.kind == "array" and right.kind == "pointer":
            return self.compatible(left.element, right.element)
        if right.kind == "array" and left.kind == "pointer":
            return self.compatible(left.element, right.element)
        if left.kind == "pointer" and right.kind == "pointer":
            return True
        if left.kind == "pointer" and right.kind == "void":
            return True
        if right.kind == "pointer" and left.kind == "void":
            return True
        if left.kind in ARITHMETIC_KINDS and right.kind in ARITHMETIC_KINDS:
            return True
        return False

    # ---- program and declarations -------------------------------------
    def check(self) -> Program:
        for external in self.program.externals:
            if isinstance(external, FunctionDef):
                self.check_function(external)
            elif isinstance(external, Declaration):
                self.check_declaration(external, global_scope=True)
            elif isinstance(external, Stmt):
                self.check_statement(external)
            else:
                self.error("unsupported top-level declaration", external)
        return self.program

    def constant_integer(self, expression: Expr) -> int:
        from .optimizer import number_value
        kind = expression.kind
        if kind == "types_compatible":
            if "constant" in expression.extra:
                return expression.extra["constant"]
            left, right = expression.extra["types"]
            return int(self.same_type(left, right))
        if kind == "generic" and expression.extra.get("selected") is not None:
            return self.constant_integer(expression.extra["selected"])
        if kind == "constant":
            value = number_value(expression.value)
            if isinstance(value, int):
                return value
        elif kind == "name":
            symbol = self.lookup(expression.value)
            if symbol is not None and symbol.value is not None:
                return symbol.value
        elif kind == "unary":
            value = self.constant_integer(expression.children[0])
            op = expression.value
            if op == "+": return value
            if op == "-": return -value
            if op == "~": return ~value
            if op == "!": return int(not value)
        elif kind == "binary":
            left = self.constant_integer(expression.children[0])
            right = self.constant_integer(expression.children[1])
            op = expression.value
            if op == "+": return left + right
            if op == "-": return left - right
            if op == "*": return left * right
            if op == "/" and right: return int(left / right)
            if op == "%" and right: return left - int(left / right) * right
            if op == "<<": return left << right
            if op == ">>": return left >> right
            if op == "&": return left & right
            if op == "|": return left | right
            if op == "^": return left ^ right
            if op == "==": return int(left == right)
            if op == "!=": return int(left != right)
            if op == "<": return int(left < right)
            if op == "<=": return int(left <= right)
            if op == ">": return int(left > right)
            if op == ">=": return int(left >= right)
            if op == "&&": return int(bool(left) and bool(right))
            if op == "||": return int(bool(left) or bool(right))
        elif kind == "cast":
            return self.constant_integer(expression.children[0])
        elif kind == "conditional":
            condition = self.constant_integer(expression.children[0])
            return self.constant_integer(expression.children[1] if condition else expression.children[2])
        try:
            from .native_scalar import ScalarCompiler
            compiler = ScalarCompiler(self.program, self.filename)
            compiler.checker = self
            value = compiler.native_integer(expression)
            if value is not None:
                return value
        except (CompileError, ImportError):
            pass
        self.error("expression is not an integer constant", expression)
        raise AssertionError

    def register_enum(self, base: Type, node) -> None:
        current = 0
        has_negative = False
        for name, expression in base.values or []:
            if expression is not None:
                self.check_expr(expression)
                current = self.constant_integer(expression)
            if current < 0:
                has_negative = True
            enum_key = (id(self.scopes[-1]), name)
            if enum_key in self._registered_enums:
                existing = self.lookup(name)
                if existing is not None and existing.kind == "enum_constant" and existing.value == current:
                    current += 1
                    continue
            self._registered_enums.add(enum_key)
            self.declare(Symbol(name, base, "enum_constant", current), node)
            current += 1
        if has_negative:
            base.signed = True

    def array_initializer_length(self, initializer: Init) -> int | None:
        def string_length(token: str) -> int | None:
            import ast
            quote = token.find('"')
            prefix = token[:quote] if quote >= 0 else ""
            if quote >= 0:
                token = token[quote:]
            try:
                value = ast.literal_eval(token)
                if isinstance(value, bytes):
                    if prefix in {"L", "U", "u"}:
                        value = value.decode("utf-8")
                    else:
                        return len(value) + 1
                if prefix in {"L", "U"}:
                    return len(value) + 1
                if prefix == "u":
                    return len(value.encode("utf-16-le")) // 2 + 1
                return len(value.encode("utf-8")) + 1
            except (ValueError, SyntaxError):
                pass
            return None

        if initializer.value is not None and initializer.value.kind == "string":
            return string_length(initializer.value.value)
        if len(initializer.children) == 1 and initializer.children[0].value is not None and \
                initializer.children[0].value.kind == "string":
            return string_length(initializer.children[0].value.value)
        if initializer.children:
            length = 0
            for child in initializer.children:
                if child.designators and child.designators[0][0] == "index":
                    try:
                        length = max(length, self.constant_integer(child.designators[0][1]) + 1)
                    except CompileError:
                        return None
                else:
                    length += 1
            return length
        return None

    def check_array_length_expressions(self, typ: Type | None, seen=None) -> None:
        if typ is None:
            return
        if seen is None:
            seen = set()
        if typ.kind in {"struct", "union", "enum"} and typ.name:
            key = (typ.kind, typ.name)
        elif typ.kind == "typedef" and (typ.typedef_name or typ.name):
            key = ("typedef", typ.typedef_name or typ.name)
        else:
            key = ("id", id(typ))
        if key in self._array_length_walk:
            return
        self._array_length_walk.add(key)
        try:
            if id(typ) in seen:
                return
            original_id = id(typ)
            seen.add(original_id)
            typ = self.resolve_type(typ)
            if typ is None:
                return
            # resolve_type may return the very object passed in when it is
            # already resolved.  That is not a cycle: continue to the fields or
            # element instead of mistaking the ID just added for recursion.
            if id(typ) != original_id:
                if id(typ) in seen:
                    return
                seen.add(id(typ))
            if typ.kind == "array":
                if typ.length is not None:
                    self.check_expr(typ.length)
                self.check_array_length_expressions(typ.element, seen)
            elif typ.kind == "pointer":
                self.check_array_length_expressions(typ.element, seen)
            elif typ.kind in {"struct", "union"}:
                for field in typ.fields or []:
                    if field.declarator is not None and field.declarator.bitfield_width is not None:
                        self.check_expr(field.declarator.bitfield_width)
                    self.check_array_length_expressions(field.type, seen)
        finally:
            self._array_length_walk.remove(key)

    def check_declaration(self, declaration: Declaration, global_scope: bool = False) -> None:
        base = self.resolve_type(declaration.spec.base)
        self.check_array_length_expressions(base)
        enum_definition = declaration.spec.base.kind == "enum" and declaration.spec.base.values is not None
        if not declaration.declarators:
            if base and base.kind in {"struct", "union", "enum"} and base.name:
                if base.fields is not None or base.values is not None:
                    self._definition_tags.add((base.kind, base.name))
                    self._resolved_types.clear()
                self.tags[-1][base.name] = base
            if enum_definition:
                self.register_enum(declaration.spec.base, declaration)
            return
        if enum_definition:
            self.register_enum(declaration.spec.base, declaration)
        for declarator, initializer in zip(declaration.declarators, declaration.initializers):
            name = decl_name(declarator)
            typ = self.resolve_type(declarator.resolved_type)
            if typ is None:
                typ = self.resolve_type(base)
            self.check_array_length_expressions(typ)
            if typ.kind == "array" and typ.length is None and initializer is not None and \
                    not self.initializer_needs_cursor(initializer, typ):
                if typ.element is not None and typ.element.kind in {"struct", "union", "array"} and \
                        any(child.value is not None and not child.children for child in initializer.children):
                    normalized = self.normalize_initializer(initializer, typ)
                    initializer.children = normalized.children
                    initializer.value = normalized.value
                    self._normalized_initializers.add(id(initializer))
                    inferred_length = len(initializer.children)
                else:
                    inferred_length = self.array_initializer_length(initializer)
                if inferred_length is not None:
                    typ.length = Expr("constant", str(inferred_length))
            declarator.resolved_type = typ
            if "typedef" in declaration.spec.storage:
                if not name:
                    self.error("typedef requires a name", declaration)
                self.declare_typedef(name, typ, declaration)
                continue
            if not name:
                # Anonymous struct/union fields and abstract declarations are
                # accepted by the parser; there is no symbol to install.
                continue
            kind = "function" if typ.kind == "function" else "variable"
            symbol = Symbol(name, typ, kind, storage=tuple(declaration.spec.storage))
            self.declare(symbol, declarator, global_scope=global_scope)
            declarator.symbol = self.lookup(name) or symbol
            if initializer is not None and kind != "function":
                self.check_initializer(initializer, typ)
                if initializer.extra.get("flat_initializer") is not None:
                    resolved = self.resolve_type(typ)
                    existing_type = declarator.symbol.type if declarator.symbol is not None else None
                    if existing_type is not None and existing_type.kind == "array" and existing_type.length is not None:
                        resolved = existing_type
                    if resolved is not None:
                        declarator.resolved_type = resolved
                        if declarator.symbol is not None:
                            declarator.symbol.type = resolved

    def check_function(self, function: FunctionDef) -> None:
        function_type = self.resolve_type(function.declarator.resolved_type)
        if function_type is None or function_type.kind != "function":
            self.error(f"'{function.name}' is not a function definition", function)
        self.declare(Symbol(function.name, function_type, "function",
                            storage=tuple(function.spec.storage)), function)
        self.function_stack.append(function_type)
        self.scopes.append({})
        self.typedefs.append({})
        self.tags.append({})
        for param_index, param in enumerate(function.params):
            param.type = self.resolve_type(param.type)
            if param.type.kind == "array":
                param.type = pointer_to(param.type.element, param.type.qualifiers)
            if param.type.kind == "function":
                param.type = pointer_to(param.type)
            if function.old_style:
                param.type = self.default_argument_promote(param.type)
            if param.declarator is not None:
                param.declarator.resolved_type = param.type
            if function_type.params is not None and param_index < len(function_type.params):
                function_type.params[param_index] = param.type
            function.declarator.resolved_type = function_type
            if param.name:
                symbol = Symbol(param.name, param.type, "variable")
                self.declare(symbol, param)
                param.symbol = self.lookup(param.name) or symbol
        self.check_statement(function.body)
        self.tags.pop()
        self.typedefs.pop()
        self.scopes.pop()
        self.function_stack.pop()

    def check_statement(self, statement: Stmt) -> None:
        kind = statement.kind
        if kind == "empty":
            return
        if kind == "expr":
            self.check_expr(statement.children[0])
            return
        if kind == "block":
            self.scopes.append({})
            self.typedefs.append({})
            self.tags.append({})
            for child in statement.children:
                if isinstance(child, Declaration):
                    self.check_declaration(child)
                else:
                    self.check_statement(child)
            self.tags.pop()
            self.typedefs.pop()
            self.scopes.pop()
            return
        if kind == "if":
            self.check_scalar(statement.children[0], "if condition")
            self.check_statement(statement.children[1])
            if len(statement.children) > 2:
                self.check_statement(statement.children[2])
            return
        if kind in {"while", "do"}:
            if kind == "while":
                condition, body = statement.children
            else:
                body, condition = statement.children
            self.check_scalar(condition, "loop condition")
            self.loop_depth += 1
            self.check_statement(body)
            self.loop_depth -= 1
            return
        if kind == "for":
            self.scopes.append({})
            self.typedefs.append({})
            self.tags.append({})
            init, condition, increment, body = statement.children
            if isinstance(init, Declaration):
                self.check_declaration(init)
            elif init is not None:
                self.check_expr(init)
            if condition is not None:
                self.check_scalar(condition, "for condition")
            if increment is not None:
                self.check_expr(increment)
            self.loop_depth += 1
            self.check_statement(body)
            self.loop_depth -= 1
            self.tags.pop()
            self.typedefs.pop()
            self.scopes.pop()
            return
        if kind == "switch":
            self.check_scalar(statement.children[0], "switch condition")
            self.switch_depth += 1
            self.check_statement(statement.children[1])
            self.switch_depth -= 1
            return
        if kind in {"case", "default", "label"}:
            if kind == "case":
                self.check_expr(statement.children[0])
            if statement.children and (kind != "case" or len(statement.children) > 1):
                self.check_statement(statement.children[-1])
            return
        if kind == "goto":
            return
        if kind == "return":
            if not self.function_stack:
                self.error("return outside a function", statement)
            return_type = self.function_stack[-1].return_type
            if statement.children:
                value_type = self.check_expr(statement.children[0])
                if return_type.kind == "void":
                    self.error("return with a value in a void function", statement)
                elif not self.assignment_compatible(return_type, value_type):
                    self.error(f"incompatible return type: expected {return_type}, got {value_type}", statement)
            elif return_type.kind != "void":
                self.error("non-void function must return a value", statement)
            return
        if kind == "break":
            if self.loop_depth == 0 and self.switch_depth == 0:
                self.error("break outside a loop or switch", statement)
            return
        if kind == "continue":
            if self.loop_depth == 0:
                self.error("continue outside a loop", statement)
            return
        if kind == "static_assert":
            value = self.check_expr(statement.children[0])
            if not value:
                self.error("invalid static assertion", statement)
            try:
                constant = self.constant_integer(statement.children[0])
            except CompileError:
                self.error("static assertion is not an integer constant expression", statement.children[0])
            if not constant:
                self.error("static assertion failed", statement)
            return
        self.error(f"unsupported statement '{kind}'", statement)

    # ---- expressions ---------------------------------------------------
    def find_field(self, base: Type, name: str) -> Field | None:
        if base.fields is None and base.name:
            base = self.resolve_type(base)
        for field in base.fields or []:
            if field.name == name:
                return field
            if field.name == "<anonymous>":
                nested = self.find_field(field.type, name)
                if nested is not None:
                    return nested
        return None

    def check_scalar(self, expression: Expr, description: str) -> Type:
        typ = self.check_expr(expression)
        if not self.is_scalar(typ):
            self.error(f"{description} must have scalar type", expression)
        return typ

    @staticmethod
    def is_int128(typ: Type | None) -> bool:
        return typ is not None and typ.kind == "struct" and typ.name == "__int128"

    @staticmethod
    def is_scalar(typ: Type | None) -> bool:
        return typ is not None and (typ.kind in ARITHMETIC_KINDS or typ.kind in {"pointer", "function", "array"} or
                                    Checker.is_int128(typ))

    @staticmethod
    def is_integer(typ: Type | None) -> bool:
        return typ is not None and (typ.kind in INTEGER_KINDS or Checker.is_int128(typ))

    def is_lvalue(self, expression: Expr) -> bool:
        if expression.kind == "name":
            symbol = self.lookup(expression.value)
            return symbol is not None and symbol.kind == "variable"
        return expression.kind in {"unary", "subscript", "member", "compound_literal"} and \
            (expression.kind != "unary" or expression.value == "*")

    def promote_bitfield(self, field: Field) -> Type | None:
        typ = self.resolve_type(field.type)
        if typ is None or not self.is_integer(typ) or self.is_int128(typ):
            return typ
        declarator = field.declarator
        if declarator is None or declarator.bitfield_width is None:
            return typ
        width = self.constant_integer(declarator.bitfield_width)
        if width is None or width <= 0:
            return typ
        # Integer promotions are based on the values representable by the
        # bit-field, not just its declared storage type.  In particular, a
        # 31-bit unsigned long field still promotes to signed int, while a
        # 32-bit unsigned field needs unsigned int.
        if width < 32:
            return Type("int", signed=True)
        if width == 32:
            return Type("int", signed=typ.signed is not False)
        return typ

    def is_char_array_string(self, typ: Type | None, child: Init) -> bool:
        typ = self.resolve_type(typ)
        return bool(typ is not None and typ.kind == "array" and typ.element is not None and
                    typ.element.kind in {"char", "bool"} and child.value is not None and
                    child.value.kind == "string")

    def normalize_initializer(self, initializer: Init, typ: Type | None) -> Init:
        typ = self.resolve_type(typ)
        if typ is None or not initializer.children or any(child.designators for child in initializer.children):
            return initializer
        if typ.kind == "array":
            element = typ.element
            try:
                length = self.constant_integer(typ.length) if typ.length is not None else None
            except CompileError:
                length = None
            children: list[Init] = []
            index = 0
            while index < len(initializer.children) and (length is None or len(children) < length):
                child = initializer.children[index]
                if element is not None and element.kind in {"struct", "union", "array"} and \
                        child.value is not None and not child.children and not self.is_char_array_string(element, child):
                    nested, index = self.consume_initializer(element, initializer.children, index)
                    children.append(nested)
                else:
                    children.append(self.normalize_initializer(child, element))
                    index += 1
            return Init(children=children, line=initializer.line, column=initializer.column)
        if typ.kind in {"struct", "union"}:
            fields = typ.fields or []
            children: list[Init] = []
            index = 0
            field_index = 0
            while index < len(initializer.children) and field_index < len(fields):
                child = initializer.children[index]
                field = fields[field_index] if typ.kind == "struct" else fields[0]
                if field.type is not None and field.type.kind in {"struct", "union", "array"} and \
                        child.value is not None and not child.children and not self.is_char_array_string(field.type, child):
                    nested, index = self.consume_initializer(field.type, initializer.children, index)
                    children.append(nested)
                else:
                    children.append(self.normalize_initializer(child, field.type))
                    index += 1
                field_index += 1
            return Init(children=children, line=initializer.line, column=initializer.column)
        return initializer

    def consume_initializer(self, typ: Type | None, children: list[Init], index: int):
        typ = self.resolve_type(typ)
        if typ is None or typ.kind not in {"struct", "union", "array"}:
            return children[index], index + 1
        if typ.kind == "array":
            element = typ.element
            try:
                length = self.constant_integer(typ.length) if typ.length is not None else None
            except CompileError:
                length = None
            result: list[Init] = []
            while index < len(children) and (length is None or len(result) < length):
                child = children[index]
                if element is not None and element.kind in {"struct", "union", "array"} and \
                        child.value is not None and not child.children and not self.is_char_array_string(element, child):
                    nested, index = self.consume_initializer(element, children, index)
                    result.append(nested)
                else:
                    result.append(self.normalize_initializer(child, element))
                    index += 1
            return Init(children=result), index
        fields = typ.fields or []
        result: list[Init] = []
        for field in fields:
            if index >= len(children):
                break
            child = children[index]
            if field.type is not None and field.type.kind in {"struct", "union", "array"} and \
                    child.value is not None and not child.children and not self.is_char_array_string(field.type, child):
                nested, index = self.consume_initializer(field.type, children, index)
                result.append(nested)
            else:
                result.append(self.normalize_initializer(child, field.type))
                index += 1
        return Init(children=result), index

    def check_designated_initializer(self, typ: Type | None, designators, initializer: Init) -> None:
        if not designators:
            if initializer.designators:
                initializer = Init(value=initializer.value, designators=[],
                                   children=initializer.children, line=initializer.line,
                                   column=initializer.column)
            self.check_initializer(initializer, typ)
            return
        typ = self.resolve_type(typ)
        kind, value = designators[0]
        if kind == "index":
            if typ is None or typ.kind != "array":
                self.error("array designator requires an array type", initializer)
            self.constant_integer(value)
            self.check_designated_initializer(typ.element, designators[1:], initializer)
            return
        if kind == "field":
            if typ is None or typ.kind not in {"struct", "union"}:
                self.error("field designator requires a struct or union", initializer)
            field = self.find_field(typ, value)
            if field is None:
                self.error(f"no field named '{value}' in {typ}", initializer)
            self.check_designated_initializer(field.type, designators[1:], initializer)
            return
        self.error("unsupported initializer designator", initializer)

    def is_string_array(self, typ: Type | None, value: Expr) -> bool:
        typ = self.resolve_type(typ)
        expression = value if isinstance(value, Expr) else value.value
        if typ is None or typ.kind != "array" or typ.element is None or expression is None or expression.kind != "string":
            return False
        text = expression.value.lstrip()
        if text.startswith(("L\"", "u\"", "U\"")):
            return self.is_integer(typ.element)
        return typ.element.kind in {"char", "bool"}

    def make_initializer_flattener(self) -> InitializerFlattener:
        return InitializerFlattener(self.resolve_type, self.constant_integer,
                                    value_type=self.check_expr,
                                    compatible=self.assignment_compatible,
                                    error=self.error)

    def initializer_needs_cursor(self, initializer: Init, typ: Type | None) -> bool:
        if initializer.designators:
            return True
        typ = self.resolve_type(typ)
        if typ is not None and typ.kind == "array" and typ.element is not None and \
                typ.element.kind in {"struct", "union", "array"}:
            if any(child.value is not None and not child.children for child in initializer.children):
                return True
            element = typ.element
            for child in initializer.children:
                if self.initializer_needs_cursor(child, element):
                    return True
        elif typ is not None and typ.kind in {"struct", "union"}:
            fields = typ.fields or []
            for index, child in enumerate(initializer.children):
                field = fields[index] if index < len(fields) else None
                if child.designators or (field is not None and self.initializer_needs_cursor(child, field.type)):
                    return True
        return False

    def apply_initializer_lengths(self, typ: Type, path, length: int) -> None:
        if not path:
            if typ.kind == "array" and typ.length is None:
                typ.length = Expr("constant", str(length))
            return
        (kind, value), rest = path[0], path[1:]
        if kind == "index" and typ.kind == "array":
            self.apply_initializer_lengths(typ.element, rest, length)
        elif kind == "field" and typ.kind in {"struct", "union"} and typ.fields and value < len(typ.fields):
            field_type = typ.fields[value].type
            if not rest and value == len(typ.fields) - 1 and field_type.kind == "array" and field_type.length is None:
                return
            self.apply_initializer_lengths(field_type, rest, length)

    def prepare_initializer(self, initializer: Init, typ: Type | None) -> dict[str, Any] | None:
        existing = initializer.extra.get("flat_initializer")
        if existing is not None:
            return existing
        original_typ = typ
        typ = self.resolve_type(typ)
        if self.is_int128(typ):
            return None
        if typ is None or typ.kind not in {"struct", "union", "array"}:
            return None
        string_expression = initializer.value
        if string_expression is None and len(initializer.children) == 1:
            string_expression = initializer.children[0].value
        if string_expression is not None and self.is_string_array(typ, string_expression):
            return None
        flattener = self.make_initializer_flattener()
        plan = flattener.flatten(typ, initializer)
        initializer.extra["flat_initializer"] = plan
        for path, length in plan["requirements"].items():
            self.apply_initializer_lengths(original_typ, path, length)
        if original_typ is not None and original_typ.kind == "array" and original_typ.length is None:
            inferred = self.array_initializer_length(initializer)
            if inferred is not None:
                original_typ.length = Expr("constant", str(inferred))
        return plan

    def check_flat_initializer(self, initializer: Init, typ: Type, plan: dict[str, Any]) -> None:
        flattener = self.make_initializer_flattener()
        for path, child in plan["ops"]:
            target = flattener.type_at_path(typ, path)
            if child.value is not None:
                value_type = self.check_expr(child.value)
                if self.is_string_array(target, child.value):
                    continue
                if not self.assignment_compatible(target, value_type):
                    self.error(f"cannot initialize {target} with {value_type}", child.value)
            elif child.children:
                self.error("invalid aggregate initializer leaf", child)

    def check_initializer(self, initializer: Init, typ: Type | None) -> None:
        typ = self.resolve_type(typ)
        if self.is_int128(typ):
            if initializer.designators:
                self.error("designator in a scalar __int128 initializer", initializer)
            if initializer.children:
                self.check_initializer(initializer.children[0], typ)
            elif initializer.value is not None:
                value_type = self.check_expr(initializer.value)
                if not self.assignment_compatible(typ, value_type):
                    self.error(f"cannot initialize {typ} with {value_type}", initializer.value)
            return
        if typ is not None and typ.kind in {"struct", "union", "array"} and \
                (initializer.children or initializer.designators):
            plan = self.prepare_initializer(initializer, typ)
            if plan is not None:
                self.check_flat_initializer(initializer, typ, plan)
                return
        if initializer.designators and typ is not None and typ.kind in {"struct", "union", "array"}:
            self.check_designated_initializer(typ, initializer.designators, initializer)
            return
        if typ is not None and typ.kind in {"struct", "union", "array"} and initializer.children and \
                id(initializer) not in self._normalized_initializers:
            normalized = self.normalize_initializer(initializer, typ)
            initializer.children = normalized.children
            initializer.value = normalized.value
            self._normalized_initializers.add(id(initializer))
        if initializer.value is not None:
            value_type = self.check_expr(initializer.value)
            if initializer.value.kind == "string" and typ and typ.kind == "array":
                return
            if typ and not self.assignment_compatible(typ, value_type):
                self.error(f"cannot initialize {typ} with {value_type}", initializer.value)
            return
        if typ is None:
            for child in initializer.children:
                self.check_initializer(child, None)
            return
        if typ.kind == "array":
            if len(initializer.children) == 1 and self.is_string_array(typ, initializer.children[0]):
                self.check_expr(initializer.children[0].value)
                return
            for index, child in enumerate(initializer.children):
                if child.designators:
                    self.check_designated_initializer(typ, child.designators, child)
                    continue
                child_index = index
                if child.designators and child.designators[0][0] == "index":
                    try:
                        child_index = self.constant_integer(child.designators[0][1])
                    except CompileError:
                        pass
                # Keep checking the element type even for out-of-range
                # designators; the backend reports the final layout error.
                self.check_initializer(child, typ.element)
            return
        if typ.kind in {"struct", "union"}:
            fields = typ.fields or []
            for index, child in enumerate(initializer.children):
                if child.designators:
                    self.check_designated_initializer(typ, child.designators, child)
                    continue
                field = None
                if child.designators and child.designators[0][0] == "field":
                    name = child.designators[0][1]
                    field = self.find_field(typ, name)
                    if field is None:
                        self.error(f"no field named '{name}' in {typ}", child)
                elif fields:
                    field = fields[0] if typ.kind == "union" else fields[index] if index < len(fields) else None
                self.check_initializer(child, field.type if field is not None else None)
            return
        # Scalar brace initializer: check the first supplied value.
        if initializer.children:
            self.check_initializer(initializer.children[0], typ)

    def assignment_compatible(self, target: Type, value: Type) -> bool:
        target = self.resolve_type(target)
        value = self.resolve_type(value)
        if target is None or value is None:
            return True
        if self.is_integer(target) and self.is_integer(value):
            return True
        if target.kind == "array" and value.kind == "pointer":
            if value.element and value.element.kind == "void":
                return True
            return self.compatible(target.element, value.element)
        if target.kind == "pointer" and value.kind == "function":
            # PostgreSQL stores some function designators in a void * private
            # state and casts them back to the precise function type later.
            # This is the usual compiler function-to-object-pointer extension.
            if target.element and target.element.kind == "void":
                return True
            return bool(target.element and target.element.kind == "function" and
                        self.compatible(target.element.return_type, value.return_type))
        if target.kind == "function" and value.kind == "pointer":
            return bool(value.element and value.element.kind == "function" and
                        self.compatible(target.return_type, value.element.return_type))
        if target.kind == "pointer" and value.kind == "array":
            if value.element and value.element.kind == "void":
                return True
            if target.element and target.element.kind == "void":
                return True
            return self.compatible(target.element, value.element)
        if target.kind == "pointer" and value.kind == "pointer":
            if target.element and target.element.kind == "void" or value.element and value.element.kind == "void":
                return True
            return self.compatible(target, value)
        if target.kind == "pointer" and value.kind in INTEGER_KINDS:
            # Null pointer constant; non-zero integer pointers are accepted as a
            # C extension and diagnosed by the backend when appropriate.
            return True
        if target.kind in ARITHMETIC_KINDS and value.kind in ARITHMETIC_KINDS:
            return True
        return self.compatible(target, value)

    def check_atomic_builtin(self, expression: Expr) -> Type:
        name = expression.children[0].value
        args = [self.check_expr(arg) for arg in expression.children[1:]]
        if name in ATOMIC_VOID_BUILTINS:
            result = Type("void")
        elif name in ATOMIC_INT_BUILTINS:
            result = Type("int", signed=True)
        else:
            pointer = args[0] if args else None
            result = pointer.element if pointer is not None and pointer.kind == "pointer" else Type("int", signed=True)
            result = self.unqualify_type(result)
        expression.extra["type"] = result
        return result

    def check_expr(self, expression: Expr) -> Type:
        kind = expression.kind
        if kind == "stmt_expr":
            self.scopes.append({})
            self.typedefs.append({})
            self.tags.append({})
            result = Type("void")
            for index, child in enumerate(expression.children):
                if isinstance(child, Declaration):
                    self.check_declaration(child)
                elif index == len(expression.children) - 1 and child.kind == "expr":
                    result = self.check_expr(child.children[0])
                else:
                    self.check_statement(child)
            self.tags.pop()
            self.typedefs.pop()
            self.scopes.pop()
            expression.extra["type"] = result
            return result
        result: Type | None = None
        if kind == "constant":
            text = expression.value
            is_char = text.startswith("'") or (len(text) > 1 and text[0] in "uUL" and "'" in text)
            numeric = re.sub(r"[uUlLfF]+$", "", text)
            is_hex = numeric.lower().startswith("0x")
            is_float = not is_char and (
                (not is_hex and re.search(r"[.eE]", numeric)) or
                (is_hex and re.search(r"[pP]", numeric)) or
                (not is_hex and re.search(r"[fF]$", text)) or
                (is_hex and re.search(r"[pP]", text) and re.search(r"[fF]$", text)) or
                (not is_hex and re.search(r"[lL]$", text) and re.search(r"[.eE]", numeric)) or
                (is_hex and re.search(r"[pP]", text) and re.search(r"[lL]$", text))
            )
            if is_char:
                result = Type("int", signed=True)
            elif is_float:
                result = Type("float" if re.search(r"[fF]$", text) else
                              "long_double" if re.search(r"[lL]$", text) else "double")
            else:
                from .optimizer import number_value
                numeric_value = number_value(text)
                unsigned = bool(re.search(r"[uU]", text))
                long_long = bool(re.search(r"[lL]{2}", text, re.I))
                is_long = bool(re.search(r"[lL]", text, re.I))
                if isinstance(numeric_value, int):
                    value = numeric_value
                    if long_long:
                        result = Type("long_long", signed=not unsigned and value <= 0x7fffffffffffffff)
                    elif is_long:
                        result = Type("long", signed=not unsigned and value <= 0x7fffffffffffffff)
                    elif unsigned:
                        result = Type("int" if value <= 0xffffffff else "long", signed=False)
                    elif is_hex and 0x7fffffff < value <= 0xffffffff:
                        result = Type("int", signed=False)
                    elif value <= 0x7fffffff:
                        result = Type("int", signed=True)
                    elif value <= 0x7fffffffffffffff:
                        result = Type("long", signed=True)
                    else:
                        result = Type("long", signed=False)
                else:
                    result = Type("long_long" if long_long else "long" if is_long else "int",
                                  signed=not unsigned)
        elif kind == "string":
            text = expression.value.lstrip()
            if text.startswith('L"'):
                result = pointer_to(self.typedefs[0]["wchar_t"])
            elif text.startswith('u"'):
                result = pointer_to(Type("short", signed=False))
            elif text.startswith('U"'):
                result = pointer_to(Type("int", signed=False))
            else:
                result = pointer_to(Type("char"))
        elif kind == "name":
            symbol = self.lookup(expression.value)
            if symbol is None:
                if self.program.includes and expression.value.isupper():
                    # Macros such as INT_MAX and O_RDONLY are defined by the
                    # system header retained in the generated translation unit.
                    # Floating constants must keep their floating type: the
                    # native backend also recognizes them when a header was
                    # retained without macro expansion.
                    if expression.value in {"FLT_MAX", "FLT_MIN", "FLT_EPSILON", "HUGE_VALF"}:
                        result = Type("float")
                    elif expression.value in {"DBL_MAX", "DBL_MIN", "DBL_EPSILON",
                                               "NAN", "INFINITY", "HUGE_VAL", "HUGE_VALL"}:
                        result = Type("double")
                    else:
                        result = Type("int", signed=True)
                    expression.extra["type"] = result
                    return result
                self.error(f"use of undeclared identifier '{expression.value}'", expression)
            result = symbol.type
            expression.extra["symbol"] = symbol
            if symbol.kind == "function":
                # Function names decay to pointers in most expression contexts;
                # retaining function type makes calls and &function convenient.
                result = symbol.type
        elif kind == "unary":
            op = expression.value
            operand = self.check_expr(expression.children[0])
            if op == "&":
                address_symbol = self.lookup(expression.children[0].value) if expression.children[0].kind == "name" else None
                function_address = address_symbol is not None and address_symbol.kind == "function"
                if not self.is_lvalue(expression.children[0]) and not function_address:
                    self.error("address of a non-lvalue", expression)
                result = pointer_to(operand)
            elif op == "*":
                external_call = (expression.children[0].kind == "call" and
                                 expression.children[0].children[0].kind == "name" and
                                 self.lookup(expression.children[0].children[0].value) is None and
                                 self.program.includes)
                if operand.kind not in {"pointer", "array"} and not external_call:
                    self.error("indirection requires pointer operand", expression)
                result = operand.element if operand.kind in {"pointer", "array"} else pointer_to(Type("void"))
            elif op in {"+", "-", "~"}:
                if not self.is_scalar(operand) or op == "~" and not self.is_integer(operand):
                    self.error(f"invalid operand to unary '{op}'", expression)
                result = self.integer_promote(operand) if self.is_integer(operand) else operand
            elif op == "!":
                if not self.is_scalar(operand):
                    self.error("logical negation requires scalar operand", expression)
                result = Type("int", signed=True)
            elif op in {"++", "--"}:
                if not self.is_lvalue(expression.children[0]) or not self.is_scalar(operand):
                    self.error("increment/decrement requires a scalar lvalue", expression)
                result = operand
        elif kind == "postfix":
            operand = self.check_expr(expression.children[0])
            if not self.is_lvalue(expression.children[0]) or not self.is_scalar(operand):
                self.error("postfix increment/decrement requires a scalar lvalue", expression)
            result = operand
        elif kind == "binary":
            op = expression.value
            left = self.check_expr(expression.children[0])
            right = self.check_expr(expression.children[1])
            if op == ",":
                result = right
            elif op in {"&&", "||"}:
                if not self.is_scalar(left) or not self.is_scalar(right):
                    self.error("logical operands must have scalar type", expression)
                result = Type("int", signed=True)
            elif op in {"==", "!=", "<", "<=", ">", ">="}:
                if not self.is_scalar(left) or not self.is_scalar(right):
                    self.error(f"invalid operands to '{op}'", expression)
                if self.is_integer(left) and self.is_integer(right):
                    expression.extra["comparison_type"] = self.usual_arithmetic(left, right)
                result = Type("int", signed=True)
            elif op in {"+", "-"} and (left.kind in {"pointer", "array"} or right.kind in {"pointer", "array"}):
                left_pointer = left.kind in {"pointer", "array"}
                right_pointer = right.kind in {"pointer", "array"}
                if op == "+" and left_pointer and self.is_integer(right):
                    result = pointer_to(left.element) if left.kind == "array" else left
                elif op == "+" and right_pointer and self.is_integer(left):
                    result = pointer_to(right.element) if right.kind == "array" else right
                elif op == "-" and left_pointer and self.is_integer(right):
                    result = pointer_to(left.element) if left.kind == "array" else left
                elif op == "-" and left_pointer and right_pointer:
                    result = Type("long", signed=True)
                else:
                    self.error(f"invalid pointer arithmetic for '{op}'", expression)
            elif op in {"*", "/", "%", "&", "|", "^", "<<", ">>"}:
                if not self.is_scalar(left) or not self.is_scalar(right):
                    self.error(f"invalid operands to '{op}'", expression)
                if op in {"%", "&", "|", "^", "<<", ">>"} and (not self.is_integer(left) or not self.is_integer(right)):
                    self.error(f"integer operands required for '{op}'", expression)
                if op in {"<<", ">>"}:
                    result = self.integer_promote(left)
                else:
                    result = self.usual_arithmetic(left, right)
            else:
                if not self.is_scalar(left) or not self.is_scalar(right):
                    self.error(f"invalid operands to '{op}'", expression)
                result = self.usual_arithmetic(left, right)
        elif kind == "assign":
            left = self.check_expr(expression.children[0])
            right = self.check_expr(expression.children[1])
            if not self.is_lvalue(expression.children[0]):
                self.error("left side of assignment is not a lvalue", expression)
            if expression.value != "=" and not self.is_scalar(left):
                self.error("compound assignment requires scalar type", expression)
            if not self.assignment_compatible(left, right):
                self.error(f"incompatible assignment: {left} = {right}", expression)
            result = left
        elif kind == "conditional":
            self.check_scalar(expression.children[0], "conditional expression")
            yes = self.check_expr(expression.children[1])
            no = self.check_expr(expression.children[2])
            if self.is_scalar(yes) and self.is_scalar(no) and \
                    (yes.kind in {"pointer", "array", "function"} or no.kind in {"pointer", "array", "function"}):
                result = self.merge_conditional_types(yes, no)
            else:
                result = self.usual_arithmetic(yes, no) if self.is_scalar(yes) and self.is_scalar(no) else yes
        elif kind == "call":
            callee_node = expression.children[0]
            if callee_node.kind == "name" and callee_node.value == "__builtin_expect":
                if len(expression.children) != 3:
                    self.error("__builtin_expect expects two arguments", expression)
                result = self.check_expr(expression.children[1])
                self.check_expr(expression.children[2])
                expression.extra["type"] = result
                return result
            if callee_node.kind == "name" and callee_node.value in \
                    ATOMIC_VALUE_BUILTINS | ATOMIC_VOID_BUILTINS | ATOMIC_INT_BUILTINS:
                return self.check_atomic_builtin(expression)
            external_callee = (
                callee_node.kind == "name" and self.lookup(callee_node.value) is None and
                self.program.includes and not callee_node.value.isupper()
            )
            if external_callee:
                # The real declaration is supplied by a retained system header.
                # Use int as a conservative fallback for semantic context; the
                # backend validates the actual prototype and call.
                for arg in expression.children[1:]:
                    self.check_expr(arg)
                result = Type("int", signed=True)
                expression.extra["type"] = result
                return result
            callee = self.check_expr(callee_node)
            args = [self.check_expr(arg) for arg in expression.children[1:]]
            function = callee
            if function.kind == "pointer" and function.element and function.element.kind == "function":
                function = function.element
            if function.kind != "function":
                self.error("called object is not a function", expression)
                result = Type("int", signed=True)
            else:
                result = self.unqualify_type(function.return_type)
                params = function.params
                if params is not None and not function.unspecified and not function.variadic and len(args) != len(params):
                    self.error(f"function expects {len(params)} argument(s), got {len(args)}", expression)
                if params is not None and not function.unspecified:
                    for arg, param in zip(args, params):
                        if not self.assignment_compatible(param, arg):
                            self.error(f"incompatible function argument: expected {param}, got {arg}", expression)
        elif kind == "subscript":
            base = self.check_expr(expression.children[0])
            index = self.check_expr(expression.children[1])
            if base.kind == "array" and self.is_integer(index):
                result = base.element
            elif base.kind == "pointer" and self.is_integer(index):
                result = base.element
            elif index.kind == "pointer" and self.is_integer(base):
                result = index.element
            else:
                self.error("subscript requires pointer/array and integer", expression)
        elif kind == "member":
            base = self.check_expr(expression.children[0])
            external_member = (expression.children[0].kind == "call" and
                               expression.children[0].children[0].kind == "name" and
                               self.lookup(expression.children[0].children[0].value) is None and
                               self.program.includes)
            if external_member:
                result = Type("int", signed=True)
                expression.extra["type"] = result
                return result
            if expression.extra.get("arrow"):
                if base.kind == "array":
                    base = pointer_to(base.element)
                if base.kind != "pointer" or base.element is None or base.element.kind not in {"struct", "union"}:
                    self.error("-> requires pointer to struct or union", expression)
                base = base.element
            if base.kind not in {"struct", "union"}:
                self.error("member access requires struct or union", expression)
            if base.fields is None and base.name:
                base = self.resolve_type(base)
            field = self.find_field(base, expression.value)
            if field is None:
                self.error(f"no member named '{expression.value}' in {base}", expression)
            result = self.promote_bitfield(field) if field.declarator is not None and field.declarator.bitfield_width is not None else field.type
        elif kind == "cast":
            result = self.resolve_type(expression.value)
            expression.extra["resolved_type"] = result
            self.check_expr(expression.children[0])
        elif kind in {"sizeof", "sizeof_type", "alignof", "alignof_type"}:
            if kind.endswith("_type"):
                resolved = self.resolve_type(expression.value)
                expression.extra["resolved_type"] = resolved
                self.check_array_length_expressions(resolved)
            else:
                self.check_expr(expression.children[0])
            result = Type("long", signed=False)
        elif kind == "compound_literal":
            result = self.resolve_type(expression.value)
            expression.extra["resolved_type"] = result
            initializer = expression.extra.get("initializer")
            if initializer:
                self.check_initializer(initializer, result)
                # Type resolution returns copies of array types.  The
                # initializer flattener may infer the bound on another copy,
                # so retain it on the type used by sizeof and the backend.
                if result is not None and result.kind == "array" and result.length is None:
                    inferred = self.array_initializer_length(initializer)
                    if inferred is not None:
                        result.length = Expr("constant", str(inferred))
                        if expression.value.kind == "array" and expression.value.length is None:
                            expression.value.length = result.length
        elif kind == "offsetof":
            expression.extra["resolved_type_name"] = self.resolve_type(expression.extra["type_name"])
            result = Type("long", signed=False)
        elif kind == "va_arg":
            self.check_expr(expression.children[0])
            result = self.resolve_type(expression.extra["type_name"])
            expression.extra["resolved_type_name"] = result
        elif kind == "types_compatible":
            left, right = expression.extra["types"]
            result = Type("int", signed=True)
            expression.extra["constant"] = int(self.same_type(left, right))
        elif kind == "generic":
            controlling = self.check_expr(expression.children[0])
            if controlling.kind == "array":
                controlling = pointer_to(controlling.element, controlling.qualifiers)
            elif controlling.kind == "function":
                controlling = pointer_to(controlling)
            associations = expression.extra.get("associations", [])
            selected = None
            default = None
            for index, (assoc_type, value_expr) in enumerate(associations):
                value_type = self.check_expr(expression.children[index + 1])
                if assoc_type is None:
                    default = (value_type, value_expr)
                elif self.same_type(self.resolve_type(assoc_type), controlling):
                    selected = (value_type, value_expr)
            if selected is None:
                selected = default
            result = selected[0] if selected else controlling
            if selected is not None:
                expression.extra["selected"] = selected[1]
        else:
            self.error(f"unsupported expression '{kind}'", expression)
        expression.extra["type"] = result
        return result

    def integer_promote(self, typ: Type | None) -> Type | None:
        typ = self.resolve_type(typ)
        if typ is None:
            return typ
        if typ.kind in {"bool", "char", "short", "enum"}:
            return Type("int", signed=True)
        return typ

    def default_argument_promote(self, typ: Type | None) -> Type | None:
        typ = self.resolve_type(typ)
        promoted = self.integer_promote(typ)
        if promoted is not None and promoted.kind == "float":
            return Type("double")
        return promoted

    def merge_conditional_types(self, left: Type, right: Type) -> Type | None:
        left = self.resolve_type(left)
        right = self.resolve_type(right)
        if left is None:
            return right
        if right is None:
            return left
        if left.kind == "array":
            left = pointer_to(left.element, left.qualifiers)
        if right.kind == "array":
            right = pointer_to(right.element, right.qualifiers)
        if left.kind == "function":
            left = pointer_to(left)
        if right.kind == "function":
            right = pointer_to(right)
        return self.merge_conditional_type(left, right)

    def merge_conditional_type(self, left: Type, right: Type) -> Type | None:
        left = self.resolve_type(left)
        right = self.resolve_type(right)
        if left is None:
            return right
        if right is None:
            return left
        if left.kind in ARITHMETIC_KINDS and right.kind in ARITHMETIC_KINDS:
            result = self.usual_arithmetic(left, right)
            if result is not None:
                result = result.copy()
                result.qualifiers = tuple(dict.fromkeys(left.qualifiers + right.qualifiers))
            return result
        if left.kind != right.kind:
            if left.kind == "pointer" and right.kind == "pointer" and \
                    (left.element is None or left.element.kind == "void"):
                return right
            if right.kind == "pointer" and left.kind == "pointer" and \
                    (right.element is None or right.element.kind == "void"):
                return left
            return left
        result = left.copy()
        result.qualifiers = tuple(dict.fromkeys(left.qualifiers + right.qualifiers))
        if left.kind == "pointer":
            if self.same_type(left.element, right.element):
                if left.element.kind == right.element.kind and \
                        left.element.kind not in {"array", "pointer", "function"}:
                    result.element = left.element
                else:
                    result.element = self.merge_conditional_type(left.element, right.element)
            elif left.element is not None and left.element.kind == "void":
                result.element = right.element
            elif right.element is not None and right.element.kind == "void":
                result.element = left.element
            else:
                # Pointer element types are not arithmetic operands.  In
                # particular, conditional char arrays must remain char *,
                # not become int * through integer promotion.
                result.element = left.element
        elif left.kind == "array":
            left_length = None
            right_length = None
            try:
                if left.length is not None:
                    left_length = self.constant_integer(left.length)
            except CompileError:
                pass
            try:
                if right.length is not None:
                    right_length = self.constant_integer(right.length)
            except CompileError:
                pass
            if left_length is not None:
                result.length = left.length
            elif right_length is not None:
                result.length = right.length
            elif left.length is not None:
                result.length = left.length
            elif right.length is not None:
                result.length = right.length
            else:
                result.length = None
            if left.element.kind == right.element.kind and \
                    left.element.kind not in {"array", "pointer", "function"}:
                # Array decay preserves the element type; do not apply the
                # arithmetic integer promotions to, for example, char data.
                result.element = left.element
            else:
                result.element = self.merge_conditional_type(left.element, right.element)
        elif left.kind == "function":
            result.return_type = self.merge_conditional_type(left.return_type, right.return_type)
        return result

    def usual_arithmetic(self, left: Type, right: Type) -> Type:
        left = self.resolve_type(left)
        right = self.resolve_type(right)
        if left is None or right is None:
            return left or right
        if left.kind == "pointer" or right.kind == "pointer":
            return left if left.kind == "pointer" else right
        if self.is_integer(left):
            left = self.integer_promote(left)
        if self.is_integer(right):
            right = self.integer_promote(right)
        float_rank = {"float": 1, "double": 2, "long_double": 3}
        left_float = left.kind in float_rank
        right_float = right.kind in float_rank
        if left_float or right_float:
            if left_float and right_float:
                return left if float_rank[left.kind] >= float_rank[right.kind] else right
            return left if left_float else right
        if self.is_integer(left) and self.is_integer(right):
            if self.is_int128(left) or self.is_int128(right):
                if self.is_int128(left) and self.is_int128(right):
                    result = left.copy()
                    result.signed = left.signed is not False and right.signed is not False
                    return result
                return left if self.is_int128(left) else right
            rank = {"int": 3, "long": 4, "long_long": 5}
            bits = {"int": 32, "long": 64, "long_long": 64}
            left_rank = rank.get(left.kind, 3)
            right_rank = rank.get(right.kind, 3)
            if left_rank == right_rank:
                signed = left.signed is not False and right.signed is not False
                return Type(left.kind, signed=signed)
            high, low = (left, right) if left_rank > right_rank else (right, left)
            if high.signed is not False and low.signed is False and bits.get(high.kind, 32) > bits.get(low.kind, 32):
                return high
            if high.signed is False or low.signed is False:
                return Type(high.kind, signed=False)
            return high
        rank = {"bool": 0, "char": 1, "short": 2, "int": 3, "long": 4,
                "long_long": 5, "enum": 3, "float": 3, "double": 4, "long_double": 5,
                "float_complex": 3, "double_complex": 4, "long_double_complex": 5,
                "float_imaginary": 3, "double_imaginary": 4, "long_double_imaginary": 5}
        if rank.get(left.kind, 3) >= rank.get(right.kind, 3):
            return left
        return right
