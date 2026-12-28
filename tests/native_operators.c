int main(void) {
    int a = 17;
    int b = 5;
    int x = a / b;
    int y = a % b;
    int z = (a << 2) + (a >> 1);
    a += 3;
    a *= 2;
    return x + y + z + a;
}
