struct S { int a; int b; };

int main(void) {
    struct S a;
    struct S b;
    a.a = 1;
    a.b = 2;
    b = a;
    return b.a + b.b;
}
