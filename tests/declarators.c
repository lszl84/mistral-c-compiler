#include <stdio.h>
typedef int T;
struct S { int a; char b; };
int *a[3];
int (*p)[3];
int f(int x) { return x; }
int *g(int x) { return &x; }
int (*fp)(int) = f;
int add(int a, int b);
int add(int a, int b) { return a+b; }
int main(void) {
    int x = 4;
    int *q = &x;
    int (*r)[3] = p;
    T y = 2;
    struct S s = {1, 2};
    printf("%d %d %d %d %d\n", x, *q, y, s.a, add(2,3));
    return 0;
}
