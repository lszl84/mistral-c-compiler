#ifndef HEADER_CURL_CONFIG_H
#define HEADER_CURL_CONFIG_H

/* Reduced pycc target: arm64-apple-darwin, LP64, synchronous IPv4. */
#define CURL_OS "arm64-apple-darwin"

/* Select curl's LP64 system.h branch without enabling GNU attributes. */
#ifndef __GNUC__
#define __GNUC__ 0
#define __GNUC_MINOR__ 0
#endif

#define SIZEOF_INT 4
#define SIZEOF_LONG 8
#define SIZEOF_VOID_P 8
#define SIZEOF_SIZE_T 8
#define SIZEOF_OFF_T 8
#define SIZEOF_TIME_T 8
#define SIZEOF_CURL_OFF_T 8
#define SIZEOF_CURL_SOCKET_T 4

#define HAVE_UNISTD_H 1
#define HAVE_SYS_TYPES_H 1
#define HAVE_SYS_SOCKET_H 1
#define HAVE_SYS_SELECT_H 1
#define HAVE_SYS_TIME_H 1
#define HAVE_SYS_STAT_H 1
#define HAVE_NETINET_IN_H 1
#define HAVE_ARPA_INET_H 1
#define HAVE_NETDB_H 1
#define HAVE_FCNTL_H 1
#define HAVE_SIGNAL_H 1
#define HAVE_STDINT_H 1
#define HAVE_INTTYPES_H 1
#define HAVE_LIMITS_H 1
#define HAVE_ERRNO_H 1
#define HAVE_STRING_H 1
#define HAVE_STRINGS_H 1
#define HAVE_STDLIB_H 1
#define HAVE_CTYPE_H 1
#define HAVE_MATH_H 1
#define HAVE_TIME_H 1

#define HAVE_STRUCT_TIMEVAL 1
#define HAVE_GETTIMEOFDAY 1
#define HAVE_SOCKET 1
#define HAVE_SELECT 1
#define HAVE_SIGACTION 1
#define HAVE_SIGNAL 1
#define HAVE_FCNTL 1
#define HAVE_IOCTL 1
#define HAVE_IOCTL_FIONBIO 1
#define HAVE_IOCTL_FIONREAD 1
#define HAVE_GETHOSTBYNAME 1
#define HAVE_GETHOSTNAME 1
#define HAVE_GETPEERNAME 1
#define HAVE_GETSOCKNAME 1
#define HAVE_SETSOCKOPT 1
#define HAVE_GETSOCKOPT 1
#define HAVE_SENDTO 1
#define HAVE_RECVFROM 1
#define HAVE_SHUTDOWN 1

#define HAVE_RECV 1
#define RECV_TYPE_ARG1 int
#define RECV_TYPE_ARG2 void *
#define RECV_TYPE_ARG3 size_t
#define RECV_TYPE_ARG4 int
#define RECV_TYPE_RETV ssize_t

#define HAVE_SEND 1
#define SEND_TYPE_ARG1 int
#define SEND_TYPE_ARG2 void *
#define SEND_TYPE_ARG3 size_t
#define SEND_TYPE_ARG4 int
#define SEND_TYPE_RETV ssize_t

#define CURL_DISABLE_IPV6 1
#define CURL_DISABLE_SOCKETPAIR 1
#define CURL_DISABLE_LDAP 1
#define CURL_DISABLE_TYPECHECK 1
#define CURL_NO_FMT_CHECKS 1
#define CURL_DISABLE_DEPRECATION 1

#endif /* HEADER_CURL_CONFIG_H */
