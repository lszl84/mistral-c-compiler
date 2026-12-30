static int nested_return(int n) {
    int a[n];
    for (int i = 0; i < n; ++i) a[i] = i + 1;
    {
        int b[n + 2];
        b[0] = 4;
        b[n + 1] = 5;
        return a[n - 1] + b[0] + b[n + 1];
    }
}

static int sizeof_operand(void) {
    int n = 2;
    int a[2][n];
    if (sizeof(a[--n]) != 8) return 2;
    return n == 1 ? 0 : 3;
}

int main(void) {
    int n = 2, m = 3;
    int a[n][m];
    for (int i = 0; i < 2; ++i)
        for (int j = 0; j < 3; ++j) a[i][j] = i * 3 + j;
    n = 5;
    m = 7;
    if (sizeof(a) != 24 || sizeof(a[0]) != 12) return 2;
    if (a[1][2] != 5) return 3;
    int (*row)[3] = a + 1;
    if ((*row)[2] != 5) return 4;

    int side = 2;
    int single[side++];
    if (side != 3) return 5;
    single[0] = 4;
    single[1] = 5;
    side = 10;
    if (sizeof(single) != 8 || single[1] != 5) return 6;

    int outer = 3;
    int outer_a[outer];
    outer_a[0] = 4;
    outer_a[1] = 5;
    outer_a[2] = 6;
    int sum = 0;
    for (int j = 0; j < 20; ++j) {
        int values[(j % 4) + 1];
        for (int k = 0; k <= j % 4; ++k) values[k] = k + j;
        if (j == 5) continue;
        if (j == 10) break;
        for (int k = 0; k <= j % 4; ++k) sum += values[k];
    }
    if (sum <= 0 || outer_a[2] != 6) return 7;

    {
        int inner_size = 5;
        int inner[inner_size];
        inner[0] = 100;
        goto out;
    }
out:
    if (outer_a[2] != 6) return 8;

    int i = 0;
again:
    ;
    int repeated[2];
    repeated[0] = i + 7;
    if (++i < 3) goto again;
    if (repeated[0] != 9) return 9;

    int count = 3;
    int first[count];
    first[0] = 1;
    _Alignas(64) int aligned[count];
    for (int k = 0; k < count; ++k) aligned[k] = k + 2;
    if (((unsigned long)aligned & 63) != 0) return 10;
    if (first[0] + aligned[2] != 5) return 11;

    if (nested_return(4) != 13) return 12;
    if (sizeof_operand() != 0) return 13;
    return 0;
}
