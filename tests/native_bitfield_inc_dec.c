struct Bits {
    unsigned int issuffix:1;
    unsigned int nchar:16;
    unsigned int unused:15;
};

struct SignedBits {
    int first:3;
    int value:5;
    int last:4;
};

int main(void) {
    struct Bits bits = {1, 0, 0};
    struct SignedBits signed_bits = {1, -2, 3};
    int old_value;
    int new_value;

    bits.nchar++;
    bits.nchar++;
    if (bits.issuffix != 1 || bits.nchar != 2 || bits.unused != 0) return 1;
    old_value = bits.nchar++;
    if (old_value != 2 || bits.nchar != 3 || bits.issuffix != 1) return 2;
    new_value = ++bits.nchar;
    if (new_value != 4 || bits.nchar != 4 || bits.issuffix != 1) return 3;
    old_value = bits.nchar--;
    if (old_value != 4 || bits.nchar != 3) return 4;
    new_value = --bits.nchar;
    if (new_value != 2 || bits.nchar != 2) return 5;

    signed_bits.value++;
    if (signed_bits.first != 1 || signed_bits.value != -1 || signed_bits.last != 3) return 6;
    old_value = signed_bits.value--;
    if (old_value != -1 || signed_bits.value != -2 || signed_bits.first != 1) return 7;
    return 0;
}
