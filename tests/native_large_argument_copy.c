struct Big {
    int values[768];
};

struct Bigger {
    int values[1920];
};

static struct Big global = { .values = { [200] = 1, [767] = 2 } };
static struct Bigger bigger = { .values = { [200] = 3, [1023] = 4, [1919] = 5 } };

static int read_big(struct Big value) {
    return value.values[200] + value.values[767];
}

static int read_bigger(struct Bigger value) {
    return value.values[200] + value.values[1023] + value.values[1919];
}

int main(void) {
    if (read_big(global) != 3) return 1;
    if (read_bigger(bigger) != 12) return 2;
    return 0;
}
