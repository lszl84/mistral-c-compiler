#include <stdio.h>
#include <stddef.h>
struct Pair { int a; int b; };
int main(void) {
    unsigned int u = 3;
    const char *s = "xy";
    int x = (int)3.7;
    size_t n = sizeof(struct Pair);
    struct Pair *p = &(struct Pair){ .a = 8, .b = 9 };
    int z = _Generic(x, int: 1, default: 0);
    printf("%u %s %d %zu %d %d %d\n", u, s, x, n, p->a, p->b, z);
    return 0;
}
