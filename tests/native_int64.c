int main(void) {
    long value = 0x7fffffffffffffffL / 1000;
    if (value != 9223372036854775L) return 1;
    return 0;
}
