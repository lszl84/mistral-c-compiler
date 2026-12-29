struct Bits {
    unsigned small : 3;
    unsigned full : 32;
    unsigned char c;
};

int main(void) {
    struct Bits value = {1, 1, 1};
    if ((value.small) - 100 >= 0) return 1;
    if ((value.full) - 100 < 0) return 2;
    if ((~value.c) >= 0) return 3;
    return 0;
}
