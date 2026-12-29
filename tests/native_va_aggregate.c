#include <stdarg.h>

struct Small {
    long a;
    long b;
    long c;
    long d;
};

static long take(int count, ...) {
    va_list ap;
    va_start(ap, count);
    struct Small value = va_arg(ap, struct Small);
    va_end(ap);
    return value.a + value.b + value.c + value.d;
}

int main(void) {
    struct Small value = {1, 2, 3, 4};
    if (take(1, value) != 10) return 1;
    return 0;
}
