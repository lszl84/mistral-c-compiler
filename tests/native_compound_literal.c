typedef enum E { E_A = 1, E_B = 2, E_C = 3 } E;
typedef struct M { unsigned int mask; } M;
#define lengthof(...) (sizeof((__VA_ARGS__)) / sizeof((__VA_ARGS__)[0]))

static M add(M mask, int n, E *t) {
    for (int i = 0; i < n; i++) mask.mask |= 1 << t[i];
    return mask;
}

int main(void) {
    M m = {0};
    if (sizeof((E[]){E_A, E_B, E_C}) != 3 * sizeof(E)) return 1;
    m = add(m, lengthof(((E[]){E_A, E_B, E_C})), (E[]){E_A, E_B, E_C});
    if (m.mask != 14) return 2;
    return 0;
}
