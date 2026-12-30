#include <stdarg.h>

struct Big {
    char bytes[40];
    int value;
};

static struct Big make_big(int n) {
    struct Big value = {0};
    int a[n];
    for (int i = 0; i < n; ++i) a[i] = i + 1;
    value.value = a[n - 1];
    return value;
}

static int call_make(int n) {
    int a[n];
    a[0] = 7;
    struct Big value = make_big(n);
    return value.value + a[0];
}

static int sum_vla(int count, ...) {
    int a[count];
    int i;
    for (i = 0; i < count; ++i) a[i] = i + 1;
    va_list ap;
    va_start(ap, count);
    int total = 0;
    for (i = 0; i < count; ++i) {
        total += a[i];
        total += va_arg(ap, int);
    }
    va_end(ap);
    return total;
}

static int fixed_args(int a, int b, int c, int d, int e,
                      int f, int g, int h, int i, int j) {
    int n = 3;
    int values[n];
    values[0] = a;
    values[1] = j;
    values[2] = i;
    return values[0] + values[1] + values[2] + b + c + d + e + f + g + h;
}

int main(void) {
    struct Big value = make_big(4);
    if (value.value != 4) return 2;
    if (call_make(4) != 11) return 3;
    if (sum_vla(10, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10) != 110) return 4;
    if (fixed_args(1, 2, 3, 4, 5, 6, 7, 8, 9, 10) != 55) return 5;
    return 0;
}
