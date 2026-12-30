static const unsigned char table[300] = { [299] = 7 };
static const unsigned char *pointer = &table[299];

struct S {
    int a;
    int values[3];
};

static struct S object = { 1, { 2, 3, 4 } };
static int *member_pointer = &object.values[2];
static int lengths[__builtin_offsetof(struct S, values) + 1];
static int tentative;
static int tentative = 9;

int main(void) {
    if (*pointer != 7) return 1;
    if (*member_pointer != 4) return 2;
    if (sizeof(lengths) != 20) return 3;
    if (tentative != 9) return 4;
    return 0;
}
