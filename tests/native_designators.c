struct Inner {
    int a;
    int b;
};

struct S {
    struct Inner x[3];
};

struct S global[] = { [1].x[0].b = 5, 6, 7 };

int main(void) {
    struct S local[] = { [0].x[2].b = 10, 11 };
    struct S other[] = { [1].x[0].b = 5, 6, [0].x[1].a = 1, 2, 3 };
    int matrix[2][2][2] = { [1][0][1] = 1, 2, 3 };
    struct {
        int a;
        struct { int b, c; } s;
        int d;
    } value = { .s.c = 4, 5 };

    if (sizeof(global) / sizeof(*global) != 2) return 1;
    if (global[0].x[0].a != 0 || global[1].x[0].b != 5) return 2;
    if (global[1].x[1].a != 6 || global[1].x[1].b != 7) return 3;
    if (sizeof(local) / sizeof(*local) != 2) return 4;
    if (local[0].x[2].b != 10 || local[1].x[0].a != 11) return 5;
    if (other[0].x[1].a != 1 || other[0].x[1].b != 2 || other[0].x[2].a != 3) return 6;
    if (other[1].x[0].b != 5 || other[1].x[1].a != 6) return 7;
    if (matrix[1][0][1] != 1 || matrix[1][1][0] != 2 || matrix[1][1][1] != 3) return 8;
    if (value.a != 0 || value.s.b != 0 || value.s.c != 4 || value.d != 5) return 9;
    return 0;
}
