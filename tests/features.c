#include <stdio.h>
#include <string.h>

typedef unsigned long ulong;
typedef struct Point { int x; int y; } Point;
struct Node { int value; struct Node *next; };
enum Color { RED = 1, GREEN, BLUE = 4 };
union Value { int i; char bytes[4]; };

static int global = 2;
static int apply(int (*fn)(int, int), int a, int b) { return fn(a, b); }
static int mul(int a, int b) { return a * b; }

int main(void) {
    Point p = { .x = 3, .y = 4 };
    struct Node n = { 7, 0 };
    struct Node *np = &n;
    int a[3][2] = { {1, 2}, {3, 4}, {5, 6} };
    union Value v = { .i = 42 };
    int sum = 0;
    for (int i = 0; i < 3; i++) {
        int j = 0;
        while (j < 2) { sum += a[i][j]; j++; }
    }
    switch (GREEN) {
        case RED: sum = 100; break;
        case GREEN: sum += 10; break;
        default: sum = 0;
    }
    int (*fp)(int, int) = mul;
    int z = apply(fp, 3, 5);
    do { z--; } while (z > 10);
    if (np->value == 7 && p.x + p.y == 7 && v.i == 42 && sizeof(int) == 4) {
        printf("%d %d %d %d %s %lu\n", sum, z, np->value, apply(mul, 2, 8), np->next == 0 ? "null" : "bad", (ulong)sizeof(Point));
    }
    return global - 2;
}
