int main(void) {
    _Bool zero = 0;
    _Bool one = 1;
    if (zero != 0 || one != 1) return 1;
    if ((_Bool)2 != 1) return 2;
    if ((_Bool)0 != 0) return 3;
    if ((_Bool)0x100ULL != 1) return 4;
    if ((_Bool)0x8000000000000000ULL != 1) return 5;
    return 0;
}
