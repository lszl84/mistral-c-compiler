#include <stdint.h>

int main(void) {
    if (UINT64_C(0xffffffff) != 4294967295UL) return 1;
    if (INT64_C(-2) != -2L) return 2;
    if (UINT32_C(0xffffffff) != 4294967295U) return 3;
    if (INTMAX_C(123) != 123L || UINTMAX_C(123) != 123UL) return 4;
    return 0;
}
