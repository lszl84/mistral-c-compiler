#include <stddef.h>

struct Inner {
    int x;
};

struct Outer {
    char pad;
    struct Inner inner;
};

struct Command {
    unsigned long len;
    char *data;
};

static struct Command commands[] = {
    { 7, (char *)"include" },
    { 0, 0 }
};

extern double log(double);

int main(void) {
    static int local_values[2] = { 4, 9 };
    static int *local_pointers[] = { local_values, local_values + 1 };
    int log = 7;
    sig_atomic_t sig = 0;
    in_port_t port = 0;

    if (log != 7 || sig != 0 || port != 0) return 1;
    if (local_pointers[0][1] != 9 || local_pointers[1][0] != 9) return 2;
    if (commands[0].len != 7 || commands[0].data[0] != 'i') return 3;
    if (offsetof(struct Outer, inner.x) != 4) return 4;
    return 0;
}
