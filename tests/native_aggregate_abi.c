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

struct Triple {
    int a;
    int b;
    int c;
};

struct Byte {
    unsigned char value;
};

static struct Triple make_triple(int a, int b, int c) {
    struct Triple p = {a, b, c};
    return p;
}

static int sum_triple(struct Triple p, int extra) {
    return p.a + p.b + p.c + extra;
}

static struct Triple identity_triple(struct Triple p, int extra) {
    p.a += extra;
    return p;
}

static int sum_byte(struct Byte b, int extra) {
    return b.value + extra;
}

static struct Byte identity_byte(struct Byte b, int extra) {
    b.value += extra;
    return b;
}

int main(void) {
    struct Pair p = make(20, 22);
    if (sum(p) != 42) return 1;
    p = identity(p);
    if (p.a != 20 || p.b != 22) return 2;
    p = make(1, 2);
    if (p.a != 1 || p.b != 2) return 3;
    {
        struct Triple t = make_triple(10, 20, 12);
        if (sum_triple(t, 5) != 47) return 4;
        t = identity_triple(t, 2);
        if (t.a != 12 || t.b != 20 || t.c != 12) return 5;
        {
            struct Byte b = {7};
            if (sum_byte(b, 5) != 12) return 6;
            b = identity_byte(b, 3);
            if (b.value != 10) return 7;
        }
    }
    return 0;
}
