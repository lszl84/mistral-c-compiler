struct S { int a; int b; };

int main(void) {
    struct S s;
    struct S *p = &s;
    int values[2];
    p->a = 5;
    p->b = 6;
    values[0] = p->a;
    values[1] = p->b;
    return values[0] + values[1];
}
