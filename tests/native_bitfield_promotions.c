struct Fields {
    unsigned long ul31:31;
    unsigned long ul32:32;
    unsigned long long ull31:31;
    unsigned long long ull33:33;
};

#define IS_INT(x) _Generic((x), int: 1, default: 0)
#define IS_UINT(x) _Generic((x), unsigned int: 1, default: 0)
#define IS_ULL(x) _Generic((x), unsigned long long: 1, default: 0)

int main(void) {
    struct Fields fields = {1, 1, 1, 1};

    if (!IS_INT(fields.ul31)) return 1;
    if (!IS_UINT(fields.ul32)) return 2;
    if (!IS_INT(fields.ull31)) return 3;
    if (!IS_ULL(fields.ull33)) return 4;
    if (!IS_INT(1 ? fields.ul31 : 1)) return 5;
    if (!IS_UINT(1 ? fields.ul32 : 1)) return 6;
    return 0;
}
