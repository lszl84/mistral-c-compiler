struct Inner {
    int a[2];
    int b;
};

struct Outer {
    struct Inner in;
    int c;
};

struct Outer values[] = {1, 2, 3, 4, 5, 6, 7, 8};

int main(void) {
    if (values[0].in.a[0] != 1 || values[0].in.a[1] != 2) return 1;
    if (values[0].in.b != 3 || values[0].c != 4) return 2;
    if (values[1].in.a[0] != 5 || values[1].in.a[1] != 6) return 3;
    if (values[1].in.b != 7 || values[1].c != 8) return 4;
    return 0;
}
