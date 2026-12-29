struct Pair {
    long a;
    long b;
};

static struct Pair make(long a, long b) {
    struct Pair p = {a, b};
    return p;
}

static long sum(struct Pair p) {
    return p.a + p.b;
}

static struct Pair identity(struct Pair p) {
    return p;
}

int main(void) {
    struct Pair p = make(20, 22);
    if (sum(p) != 42) return 1;
    p = identity(p);
    if (p.a != 20 || p.b != 22) return 2;
    p = make(1, 2);
    if (p.a != 1 || p.b != 2) return 3;
    return 0;
}
