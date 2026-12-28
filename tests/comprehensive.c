#include <stdio.h>
#include <stdlib.h>

#define ADD3(a,b,c) ((a)+(b)+(c))
#define LOG(...) printf(__VA_ARGS__)

typedef int (*binary_fn)(int, int);
static int sub(int a, int b) { return a - b; }
static int add(int a, int b) { return a + b; }

static int factorial(int n) {
    if (n <= 1) return 1;
    return n * factorial(n - 1);
}

int main(void) {
    int i = 0;
    int total = 0;
    begin:
    i++;
    if (i < 3) goto begin;
    while (i < 6) { total += i; i++; }
    do { total++; } while (total < 20);
    for (i = 0; i < 3; i++) {
        for (int j = 0; j < 2; j++) total += i * j;
    }
    binary_fn fn = add;
    int x = fn(8, 2) + sub(8, 2) + factorial(5) + ADD3(1, 2, 3);
    _Static_assert(sizeof(int) >= 2, "int too small");
    LOG("%d %d %d %c %x %.1f\n", total, x, (int)(3.9), 'A', 255, 2.5);
    int *p = malloc(sizeof(int));
    *p = 42;
    LOG("%d\n", *p);
    free(p);
    return 0;
}
