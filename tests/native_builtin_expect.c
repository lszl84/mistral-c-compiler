int main(void) {
    int value = 0;
    if (__builtin_expect(!!value, 0)) return 1;
    if (!__builtin_expect(1, 1)) return 2;
    return 0;
}
