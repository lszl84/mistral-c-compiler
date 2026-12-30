struct Item {
    long a;
    long b;
};

static struct Item items[3] = {{1, 2}, {3, 4}, {5, 6}};
static const char *names[sizeof(items) / sizeof(items[0])] = {"one", "two", "three"};
static long values[sizeof(names) / sizeof(names[0])] = {4, 5, 6};

int main(void) {
    if (sizeof(names) != 3 * sizeof(*names)) return 1;
    if (sizeof(values) != 3 * sizeof(*values)) return 2;
    if (names[0][0] != 'o' || names[2][0] != 't') return 3;
    if (values[0] != 4 || values[2] != 6) return 4;
    return 0;
}
