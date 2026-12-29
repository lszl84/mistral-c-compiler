#include <stdarg.h>
#include <stdio.h>

struct big {
    char padding[5000];
    int value;
};

static int add(int a, int b) { return a + b; }
static int (*operations[2])(int, int) = {add, add};

static int sum(int count, ...) {
    va_list ap;
    int total = 0;
    int i;
    va_start(ap, count);
    for (i = 0; i < count; i++) total += va_arg(ap, int);
    va_end(ap);
    return total;
}

static int set_big(struct big *p) {
    p->value = 42;
    return p->value;
}

static int sum10(int a, int b, int c, int d, int e, int f, int g, int h, int i, int j) {
    return a + b + c + d + e + f + g + h + i + j;
}

static double sum9double(double a, double b, double c, double d, double e,
                         double f, double g, double h, double i) {
    return a + b + c + d + e + f + g + h + i;
}

int main(void) {
    struct big value;
    char buffer[64];
    unsigned max = ((unsigned)-1 >> 2) + 1;
    int numbers[3] = {4, 5, 9};
    int *p = numbers;

    if (max != 0x40000000U) return 1;
    if (*(p + 2) != 9) return 2;
    if (p + 3 - p != 3) return 3;
    if (operations[1](20, 22) != 42) return 4;
    if (set_big(&value) != 42) return 5;
    if (sum(4, 1, 2, 3, 4) != 10) return 6;
    if (sum10(1, 2, 3, 4, 5, 6, 7, 8, 9, 10) != 55) return 9;
    if (sum9double(1, 2, 3, 4, 5, 6, 7, 8, 9) != 45.0) return 10;
    if (sprintf(buffer, "%s %d %.1f", "ok", 42, 1.5) < 0) return 7;
    if (buffer[0] != 'o' || buffer[1] != 'k') return 8;
    return 0;
}
