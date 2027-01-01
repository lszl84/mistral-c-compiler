struct Big {
    long a;
    long b;
    long c;
    long d;
};

static struct Big make(long value) {
    struct Big result = {value, value + 1, value + 2, value + 3};
    return result;
}

static long sum(struct Big value) {
    return value.a + value.b + value.c + value.d;
}

static void mutate(struct Big value) {
    value.a = 100;
    value.c = 200;
}

int main(void) {
    struct Big value = make(10);
    if (sum(value) != 46) return 1;
    mutate(value);
    if (value.a != 10 || value.c != 12) return 3;
    value = make(20);
    if (value.d != 23) return 2;
    return 0;
}
