struct bits {
    void *handler;
    unsigned a : 12;
    unsigned b : 8;
    unsigned c : 4;
    unsigned d : 4;
    unsigned e : 1;
};

struct bits value = {0, 0xabc, 0x12, 0x3, 0x4, 1};

int main(void) {
    struct bits local = {0, 1, 2, 3, 4, 1};

    if (sizeof(value) != 16) return 1;
    if (value.a != 0xabc || value.b != 0x12 || value.c != 3 ||
        value.d != 4 || value.e != 1) return 2;
    if (local.a != 1 || local.b != 2 || local.c != 3 ||
        local.d != 4 || local.e != 1) return 3;

    value.b = 0xa5;
    if (value.b != 0xa5) return 4;
    value.c += 2;
    if (value.c != 5) return 5;
    if (value.a != 0xabc || value.d != 4 || value.e != 1) return 6;
    return 0;
}
