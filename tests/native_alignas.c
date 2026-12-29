#include <stdarg.h>
#include <stddef.h>

_Alignas(16) int global16;
_Alignas(32) int global32;
int _Alignas(double) aligned_double;
int _Alignas(int) aligned_int;

struct Aligned {
    char c;
    _Alignas(32) int x;
};

static int sum_with_aligned_local(int count, ...) {
    va_list ap;
    va_start(ap, count);
    int total = 0;
    for (int i = 0; i < count; i++) total += va_arg(ap, int);
    va_end(ap);
    _Alignas(32) int extra = 4;
    return total + extra;
}

int main(void) {
    _Alignas(32) int local = 1;
    struct Aligned value = {1, 2};
    if (_Alignof(global16) != 16 || _Alignof(global32) != 32) return 1;
    if (_Alignof(aligned_double) != _Alignof(double)) return 2;
    if (_Alignof(aligned_int) != _Alignof(int)) return 3;
    if ((unsigned long)&global16 & 15) return 4;
    if ((unsigned long)&global32 & 31) return 5;
    if ((unsigned long)&local & 31) return 6;
    if (_Alignof(struct Aligned) != 32 || offsetof(struct Aligned, x) != 32) return 7;
    if ((unsigned long)&value & 31) return 8;
    if (sum_with_aligned_local(3, 1, 2, 3) != 10) return 9;
    return 0;
}
