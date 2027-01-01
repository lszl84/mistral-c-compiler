#include <stdint.h>
#include <stddef.h>

static size_t clamp_limit(double value) {
    return value < (double)SIZE_MAX ? (size_t)value : SIZE_MAX;
}

int main(void) {
    double wide = (double)UINT64_MAX;
    double narrow = (double)UINT32_MAX;
    unsigned long from_double = (unsigned long)4194304.0;
    unsigned int narrow_int = (unsigned int)4294967295.0;

    if (wide != 18446744073709551616.0) return 1;
    if (narrow != 4294967295.0) return 2;
    if (from_double != 4194304UL) return 3;
    if (narrow_int != UINT32_MAX) return 4;
    if (clamp_limit(4194304.0) != 4194304UL) return 5;
    return 0;
}
